"""The MCP server: one open project, edited in memory and sliced from snapshots."""

from __future__ import annotations

import atexit
import copy
import os
import shutil
import signal
import statistics
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from typing import Any, Literal

import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import __version__, archive, gcode
from .errors import ToolError
from .install import Install
from .jobs import Job, Jobs
from .mesh import write_stl
from .presets import PresetStore
from .project import Project, is_project
from .settings import Settings, same
from .slicer import Slicer, free_space, slice_warnings

MODEL_FILES = {".stl", ".3mf", ".obj", ".step", ".stp"}
WAIT = 20.0
MAX_VARIANTS = 12
TREE_NOTE = (
    "Tree supports are not deterministic in this slicer: the same project gave times and weights about 3% "
    "apart between runs. Treat smaller differences as noise, or use repeats in plate_compare."
)

INSTRUCTIONS = """\
Edits, slices and compares Anycubic Slicer Next projects through the slicer's command line, without its window.
One project is open at a time. The file it came from is never changed: project_export writes a new one.
Workflow: project_open (a .3mf project) or project_import (STL/OBJ/STEP, or a plain 3MF) -> object_list,
settings_get -> settings_set, preset_select, object_* -> plate_slice -> plate_slice_stats -> project_export.
plate_compare slices several setting variants and leaves the project as it is.
Slow calls reply {"status": "running", "job": "j1"}: poll app_wait with that job, never repeat the call.
Objects, instances and plates are 0-based, filament slots 1-based. Paths are absolute. Any edit makes the last
slice stale. Check not_applied in the slice reply: the slicer silently ignores values it does not know.
Nothing here talks to a printer."""


@dataclass
class PlateSlice:
    revision: int
    gcode: Path
    sliced: Path
    result: dict[str, Any]
    breakdown: dict[str, Any] | None = None


@dataclass
class Session:
    install: Install = field(default_factory=Install.locate)

    def __post_init__(self) -> None:
        self.store = PresetStore(self.install)
        self.slicer = Slicer(self.install, self.store, max(1, int(os.environ.get("ANYCUBIC_MCP_JOBS", "2"))))
        self.jobs = Jobs()
        self.lock = threading.RLock()
        self.root = Path(tempfile.mkdtemp(prefix="anycubic-3mf-mcp-"))
        self.project: Project | None = None
        self.saved_revision = 0
        self.slices: dict[int, PlateSlice] = {}
        self.compared: Path | None = None

    def close(self) -> None:
        for job in self.jobs.running():
            job.cancel.set()
        for job in self.jobs.running():
            job.done.wait(5)
        shutil.rmtree(self.root, ignore_errors=True)

    def folder(self, prefix: str) -> Path:
        return Path(tempfile.mkdtemp(prefix=f"{prefix}-", dir=self.root))

    def current(self) -> Project:
        if self.project is None:
            raise ToolError("No project is open. Use project_open or project_import.")
        return self.project

    def adopt(self, project: Project, saved: bool) -> None:
        self.project = project
        self.saved_revision = project.revision if saved else -1
        for old in self.slices.values():
            shutil.rmtree(old.gcode.parent, ignore_errors=True)
        self.slices = {}

    def check_unsaved(self, discard: bool) -> None:
        if self.project and self.project.revision != self.saved_revision and not discard:
            raise ToolError(
                f"'{self.project.name}' has changes that were not exported as 3mf. Export it with "
                "project_export, or pass discard_changes: true."
            )

    def slice_of(self, plate: int) -> PlateSlice:
        project = self.current()
        project.plate_shift(plate)
        done = self.slices.get(plate)
        if not done:
            raise ToolError(f"Plate {plate} is not sliced. Call plate_slice first.")
        if done.revision != project.revision:
            raise ToolError(f"The project changed after plate {plate} was sliced. Call plate_slice again.")
        return done


_session: Session | None = None
_session_lock = threading.Lock()


def session() -> Session:
    global _session
    with _session_lock:
        if _session is None:
            _session = Session()
            atexit.register(_session.close)
        return _session


mcp = MCPServer("anycubic-3mf", version=__version__, instructions=INSTRUCTIONS, log_level="WARNING")


def tool(read_only: bool = False, destructive: bool = False):
    """Register a tool that runs in a worker thread, so a slow one never holds up the connection."""

    def register(fn):
        @wraps(fn)
        async def call(**kwargs):
            return await anyio.to_thread.run_sync(lambda: fn(**kwargs))

        hints = ToolAnnotations(read_only_hint=read_only, destructive_hint=destructive, open_world_hint=False)
        mcp.tool(annotations=hints)(call)
        return fn

    return register


def _input(path: str, allowed: set[str]) -> Path:
    file = Path(path).expanduser()
    if not file.is_absolute():
        raise ToolError(f"Give an absolute path, not '{path}'.")
    if file.suffix.lower() not in allowed:
        raise ToolError(f"{file.name}: expected {', '.join(sorted(allowed))}")
    if not file.is_file():
        raise ToolError(f"File not found: {file}")
    return file


def _output(path: str, overwrite: bool) -> Path:
    file = Path(path).expanduser()
    if not file.is_absolute():
        raise ToolError(f"Give an absolute path, not '{path}'.")
    if not file.parent.is_dir():
        raise ToolError(f"Folder not found: {file.parent}")
    if file.is_dir():
        raise ToolError(f"{file} is a folder.")
    if file.exists() and not overwrite:
        raise ToolError(f"{file} exists. Choose another name or pass overwrite: true.")
    return file


def _scene(project: Project) -> dict[str, Any]:
    s = project.settings
    return {
        "project": project.name,
        "path": project.path,
        "printer": s.preset_name("printer"),
        "process": s.preset_name("process"),
        "filaments": [s.preset_name("filament", n) for n in range(1, s.slots + 1)],
        "modified": {k: m for k in ("process", "filament", "printer") if (m := s.modified(k))},
        "plates": len(project.plates),
        "objects": [o.name for o in project.objects()],
    }


# ---------------------------------------------------------------------- app
@tool(read_only=True)
def app_state() -> dict[str, Any]:
    """Whether the slicer is installed, the open project, its presets and unsaved changes, sliced plates and
    jobs."""
    s = session()
    with s.lock:
        state: dict[str, Any] = {
            "server_version": __version__,
            "slicer": str(s.install.binary),
            "slicer_found": s.install.binary.is_file(),
            "presets": {k: len(v) for k, v in s.store.presets.items()},
            "app_selected_printer": s.install.selection().get("printer") or None,
            "jobs": [j.describe() for j in list(s.jobs.all.values())[-10:]],
            "project": None,
        }
        if s.project:
            state["project"] = _scene(s.project) | {
                "unsaved_changes": s.project.revision != s.saved_revision,
                "sliced_plates": [p for p, d in s.slices.items() if d.revision == s.project.revision],
            }
        return state


@tool(read_only=True)
def app_wait(job: str, timeout_s: float = 30) -> dict[str, Any]:
    """Wait for a job, up to timeout_s seconds (max 50), and return its result. On timeout the reply has
    status "running": call it again."""
    s = session()
    return s.jobs.reply(s.jobs.get(job), timeout_s)


@tool()
def job_cancel(job: str) -> dict[str, Any]:
    """Stop a running job and the slicer processes it started."""
    entry = session().jobs.get(job)
    was_running = entry.status == "running"
    entry.cancel.set()
    entry.done.wait(10)
    return entry.describe() | {"was_running": was_running}


# ---------------------------------------------------------------------- project
@tool()
def project_open(path: str, discard_changes: bool = False) -> dict[str, Any]:
    """Open a .3mf project with the settings it was saved with. The server works on a copy, so the file is
    never changed. A 3MF without slicer settings is refused: project_import takes it. Refused when the open
    project has changes not yet exported, unless discard_changes."""
    s = session()
    source = _input(path, {".3mf"})
    if not is_project(source):
        raise ToolError(
            f"{source.name} is not a project saved by Anycubic Slicer Next or a related slicer. "
            "Add its models with project_import."
        )
    with s.lock:
        s.check_unsaved(discard_changes)
        s.adopt(Project(source, s.folder("project"), s.store, path=str(source)), saved=True)
        reply = _scene(s.project)
        scripts = s.project.settings.config.get("post_process")
        if scripts and any(scripts if isinstance(scripts, list) else [scripts]):
            reply["warning"] = "This project runs a post-processing script, so it will not be sliced here."
        return reply


@tool()
def project_import(
    paths: list[str],
    printer: str | None = None,
    process: str | None = None,
    filament: str | None = None,
    plate: int = 0,
    new_project: bool = False,
    discard_changes: bool = False,
    wait_s: float = WAIT,
) -> dict[str, Any]:
    """Add models (STL, OBJ, STEP, or the objects of a 3MF) to a plate of the open project. With no project
    open, or with new_project, start a project from them: printer is a preset name from preset_list (default:
    the one selected in the app), process and filament default to that printer's. New models land where the
    slicer puts them, possibly over others: object_arrange afterwards."""
    s = session()
    files = [_input(p, MODEL_FILES) for p in paths]
    if not files:
        raise ToolError("paths is empty.")
    with s.lock:
        fresh = new_project or s.project is None
        if fresh:
            s.check_unsaved(discard_changes)
            s.store.reload()
            printer = printer or s.install.selection().get("printer")
            if not printer:
                raise ToolError("Name a printer preset; preset_list lists them.")
        else:
            if printer or process or filament:
                raise ToolError(
                    "Presets apply to a new project. Use preset_select, or pass new_project: true."
                )
            s.project.plate_shift(plate)
            printer = s.project.settings.preset_name("printer")
        default_process, default_filament = s.store.defaults(printer)
        for kind, name in (("process", process), ("filament", filament)):
            if name and not s.store.fits(kind, name, printer):
                raise ToolError(f"{kind} preset '{name}' does not fit printer '{printer}'. See preset_list.")
        base_printer = s.store.system_parent("printer", printer) or printer
        before, revision = s.project, s.project.revision if s.project else 0

    def work(job: Job) -> dict[str, Any]:
        ready, loose = [], []
        for file in files:
            (ready if file.suffix.lower() == ".3mf" and is_project(file) else loose).append(file)
        parts = [Project(f, s.folder("import"), s.store) for f in ready]
        if loose or fresh:
            if fresh and not loose:
                raise ToolError("These files are projects already: use project_open.")
            presets = (base_printer, *s.store.defaults(base_printer))
            made = s.slicer.import_models(loose, *presets, s.folder("import"), job)
            parts.insert(0, Project(made, s.folder("project"), s.store, name=loose[0].stem))
        with s.lock:
            if s.project is not before or (before and before.revision != revision):
                raise ToolError(
                    "The project changed while the models were being imported. Nothing was added."
                )
            if fresh:
                project = parts.pop(0)
                for kind, name in (
                    ("printer", printer),
                    ("process", process or default_process),
                    ("filament", filament or default_filament),
                ):
                    if project.settings.preset_name(kind) != name:
                        project.settings.select(kind, name, changes="discard")
                project.settings.touched.clear()
                s.adopt(project, saved=False)
            added = [i for part in parts for i in s.project.merge(part, plate)]
            return {"added": added or [o.index for o in s.project.objects()], **_scene(s.project)}

    return s.jobs.reply(s.jobs.start("project_import", work), wait_s)


@tool(destructive=True)
def project_export(
    path: str,
    format: Literal["gcode", "sliced_3mf", "3mf", "stl"] | None = None,
    plate: int = 0,
    objects: list[int] | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Write to a new file: gcode or sliced_3mf (.gcode.3mf) of a plate sliced since the last edit, 3mf (the
    project, to open in the app) or stl (the printed parts of all objects, or of those named, as placed).
    Without format the path's extension says which. An existing file is replaced only with overwrite."""
    s = session()
    lower = path.lower()
    by_name = (
        "sliced_3mf" if lower.endswith(".gcode.3mf")
        else next((f for f in ("gcode", "3mf", "stl") if lower.endswith("." + f)), None)
    )  # fmt: skip
    kind = format or by_name
    if kind is None:
        raise ToolError("Give a format, or a path ending in .gcode, .gcode.3mf, .3mf or .stl.")
    if by_name != kind:
        ending = {"sliced_3mf": ".gcode.3mf"}.get(kind, "." + kind)
        raise ToolError(f"A {kind} file name must end in {ending}.")
    target = _output(path, overwrite)
    with s.lock:
        project = s.current()
        reply: dict[str, Any] = {"path": str(target), "format": kind}
        if kind == "3mf":
            project.write(target)
            s.saved_revision = project.revision
        elif kind == "stl":
            chosen = [project.object(i) for i in objects] if objects is not None else project.objects()
            meshes = [m for obj in chosen for m in project.placed_meshes(obj)]
            if not meshes:
                raise ToolError("There is nothing to export.")
            scratch = s.folder("stl") / "out.stl"
            reply["triangles"] = write_stl(scratch, meshes)
            reply["objects"] = [o.index for o in chosen]
            archive.copy_out(scratch, target)
            shutil.rmtree(scratch.parent)
        else:
            done = s.slice_of(plate)
            archive.copy_out(done.gcode if kind == "gcode" else done.sliced, target)
            reply["plate"] = plate
        return reply | {"bytes": target.stat().st_size}


# ---------------------------------------------------------------------- objects
@tool(read_only=True)
def object_list(detail: bool = False) -> dict[str, Any]:
    """Objects with their setting overrides and instances: plate, printable, size in mm, and position, which is
    the centre in X and Y on the plate and the lowest point in Z. outside_bed marks one the slicer would
    silently leave out. With detail, each part's type, triangles and volume. A mesh of millions of triangles
    takes some seconds the first time. Indices shift when objects are deleted."""
    s = session()
    with s.lock:
        return {"objects": s.current().describe(detail)}


@tool()
def object_transform(
    object: int,
    instance: int = 0,
    mode: Literal["relative", "absolute"] = "relative",
    translate: list[float] | None = None,
    position: list[float] | None = None,
    rotate: list[float] | None = None,
    scale: float | list[float] | None = None,
    size: list[float | None] | None = None,
    drop_to_bed: bool = True,
) -> dict[str, Any]:
    """Move, turn or resize one instance. translate [x,y,z] mm; position [x,y] or [x,y,z] on its plate, as
    object_list gives it; rotate [x,y,z] degrees about the bed's X, then Y, then Z axis, around the centre;
    scale a factor or [x,y,z] along the object's own axes; size [x,y,z] mm along them, null to keep an axis (one
    value with two nulls keeps the proportions). mode says whether rotate and scale add to the placement or
    replace it. It is put back on the bed unless drop_to_bed is false."""
    s = session()
    with s.lock:
        p = s.current()
        return p.transform(
            p.object(object), instance, mode, translate, position, rotate, scale, size, drop_to_bed
        )


@tool()
def object_clone(
    objects: list[int], count: int = 1, arrange: bool = True, spacing: float = 6.0
) -> dict[str, Any]:
    """Make count copies of each object as new objects on the same plate, with the original's settings.
    With arrange the plates concerned are then arranged; if the copies do not fit, nothing is added. Without
    it the copies lie exactly on the original until moved."""
    s = session()
    with s.lock:
        p = s.current()
        before = (copy.deepcopy(p.model), copy.deepcopy(p.model_settings), p.revision)
        try:
            added = p.clone(objects, count)
            if arrange:
                plates = {i.plate for n in objects for i in p.object(n).instances if i.plate is not None}
                for plate in sorted(plates):
                    p.arrange(plate, spacing, False)
        except ToolError:
            p.restore_scene(*before)
            raise
        return {"added": added, "object_count": len(p.objects()), "arranged": arrange}


@tool(destructive=True)
def object_delete(objects: list[int]) -> dict[str, Any]:
    """Remove objects from the project. The objects after them move down in index."""
    s = session()
    with s.lock:
        p = s.current()
        return {"deleted": p.delete(objects), "object_count": len(p.objects())}


@tool()
def object_set_printable(objects: list[int], printable: bool) -> dict[str, Any]:
    """Include objects in slicing or leave them out, without removing them."""
    s = session()
    with s.lock:
        s.current().set_printable(objects, printable)
        return {"objects": objects, "printable": printable}


@tool()
def object_arrange(plate: int = 0, spacing: float = 6.0, rotate: bool = False) -> dict[str, Any]:
    """Arrange a plate's printable objects in rows by their bounding boxes, centred on the bed, spacing mm
    apart. rotate allows quarter turns. Simpler than the app's own arrange: it does not nest shapes or keep
    clear of a prime tower. If they do not fit, nothing moves."""
    s = session()
    with s.lock:
        p = s.current()
        count = p.arrange(plate, spacing, rotate)
        return {"arranged": count, "plate": plate, "objects": p.describe()}


@tool()
def object_auto_orient(objects: list[int] | None = None, wait_s: float = WAIT) -> dict[str, Any]:
    """Turn objects (default: all) to the orientation the slicer's own auto-orient picks, and put them on the
    bed. Objects may overlap afterwards: object_arrange."""
    s = session()
    with s.lock:
        p = s.current()
        chosen = (
            [p.object(i).index for i in objects] if objects is not None else [o.index for o in p.objects()]
        )
        folder = s.folder("orient")
        p.write(folder / "input.3mf")
        revision = p.revision

    def work(job: Job) -> dict[str, Any]:
        try:
            made = s.slicer.orient(folder / "input.3mf", folder / "out", job)
            oriented = Project(made, folder, s.store).orientations()
            with s.lock:
                if s.project is not p or p.revision != revision:
                    raise ToolError("The project changed meanwhile, so nothing was turned.")
                if oriented.keys() != p.orientations().keys():
                    raise ToolError("The slicer returned a different set of objects, so nothing was turned.")
                return {"turned": p.apply_orientations(oriented, chosen), "objects": p.describe()}
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    return s.jobs.reply(s.jobs.start("object_auto_orient", work), wait_s)


# ---------------------------------------------------------------------- settings
SettingType = Literal["process", "filament", "printer", "project"]


@tool(read_only=True)
def settings_list(
    type: SettingType, query: str = "", filament_slot: int = 1, modified_only: bool = False
) -> dict[str, Any]:
    """Settings of a type with their values; preset_value shows where one differs from its preset. query keeps
    keys containing it ("support", "speed"), modified_only those that differ. type project holds what belongs to
    no preset (plate type, prime tower, colours)."""
    s = session()
    with s.lock:
        settings = s.current().settings
        keys = [k for k in settings.keys(type) if query.lower() in k]
        items = settings.read(keys, filament_slot)["items"]
        if modified_only:
            items = [i for i in items if "preset_value" in i]
        return {"type": type, "total": len(items), "values": items}


@tool(read_only=True)
def settings_get(keys: list[str], filament_slot: int = 1, object: int | None = None) -> dict[str, Any]:
    """Settings by key, each with its type, value and, where it differs, preset_value. With object, what that
    object overrides (value null: it prints with the global one). Unknown keys come back with similar names."""
    s = session()
    with s.lock:
        p = s.current()
        reply = p.settings.read(keys, filament_slot)
        if object is not None:
            own = p.object_overrides(p.object(object))
            reply["items"] = [
                {"key": i["key"], "type": i["type"], "value": own.get(i["key"]), "global": i["value"]}
                for i in reply["items"]
            ]
        return reply


@tool()
def settings_set(
    values: dict[str, Any],
    type: SettingType | None = None,
    filament_slot: int = 1,
    object: int | None = None,
) -> dict[str, Any]:
    """Change settings: {"layer_height": 0.2, "sparse_infill_pattern": "lightning"}. All are checked first and
    applied together. null takes a key back to its preset. A setting with several entries takes one value for
    all, {"index": i, "value": v} for one, or the whole list. Filament settings go to filament_slot, together
    with their per-nozzle copies (_HS, _BRASS), which the slicer really uses. With object, set process settings
    for that object alone (null removes one). changed lists everything that changed."""
    s = session()
    with s.lock:
        p = s.current()
        if object is not None:
            obj = p.object(object)
            notes = [n for k, v in values.items() if v is not None for n in p.settings.notes(k, str(v))]
            changed = p.set_object_overrides(obj, values)
            return {"object": object, "changed": changed, **({"notes": notes} if notes else {})}
        reply = p.settings.write(values, type, filament_slot)
        if reply["changed"]:
            p.touch()
        shadowed = {
            o.index: keys for o in p.objects() if (keys := sorted(set(values) & p.object_overrides(o).keys()))
        }
        if shadowed:
            reply["overridden_by_objects"] = shadowed
        return reply


@tool(read_only=True)
def preset_list(
    type: Literal["printer", "process", "filament"],
    printer: str | None = None,
    query: str = "",
    source: Literal["system", "user"] | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """Presets installed on this computer. Process and filament presets are those that fit printer (default: the
    open project's, else the one selected in the app)."""
    s = session()
    with s.lock:
        s.store.reload()
        if not printer and type != "printer":
            printer = (
                s.project.settings.preset_name("printer")
                if s.project
                else s.install.selection().get("printer")
            )
            if printer not in s.store.presets["printer"]:
                printer = None
        elif printer:
            s.store.get("printer", printer)
        rows = s.store.list(type, printer, query, source)
        return {
            "type": type,
            "printer": printer if type != "printer" else None,
            "total": len(rows),
            "offset": offset,
            "items": rows[max(0, offset) : max(0, offset) + max(1, min(limit, 500))],
        }


@tool()
def preset_select(
    type: Literal["printer", "process", "filament"],
    name: str,
    filament_slot: int = 1,
    preset_changes: Literal["transfer", "discard"] | None = None,
) -> dict[str, Any]:
    """Switch the project to a preset by its exact name. A printer also brings its default process and filament
    where the current ones do not fit it, and objects keep their place relative to the bed's centre. When
    settings differ from the current preset, preset_changes says whether to keep or drop them."""
    s = session()
    with s.lock:
        p = s.current()
        s.store.reload()
        backup = copy.deepcopy(p.settings.config)
        low, size, _ = p.bed()
        reply = p.settings.select(type, name, filament_slot, preset_changes)
        new_low, new_size, _ = p.bed()
        if (low != new_low).any() or (size != new_size).any():
            if len(p.plates) > 1:
                p.settings.config = backup
                raise ToolError("This project has several plates, and that printer's bed has another size.")
            p.recentre(new_low + new_size / 2 - low - size / 2)
            reply["note"] = "The bed changed size. Check object_list for outside_bed."
        p.touch()
        return reply


# ---------------------------------------------------------------------- plates
@tool(read_only=True)
def plate_list() -> dict[str, Any]:
    """Plates with their name, objects and whether an up-to-date slice exists."""
    s = session()
    with s.lock:
        p = s.current()
        objects = p.objects()
        _low, size, height = p.bed()
        rows = []
        for number, plate in enumerate(p.plates):
            meta = {m.get("key"): m.get("value") for m in plate.findall("metadata")}
            done = s.slices.get(number)
            rows.append(
                {
                    "index": number,
                    "name": meta.get("plater_name", ""),
                    "objects": sorted({o.index for o in objects for i in o.instances if i.plate == number}),
                    "sliced": bool(done and done.revision == p.revision),
                }
            )
        bed = {"width": float(size[0]), "depth": float(size[1]), "height": height}
        return {"bed_mm": bed, "bed_type": p.settings.config.get("curr_bed_type"), "plates": rows}


def _sliceable(project: Project, plates: list[int]) -> dict[int, int]:
    """Check what the slicer would get wrong in silence. Returns the instances expected on each plate."""
    scripts = project.settings.config.get("post_process")
    if scripts and any(scripts if isinstance(scripts, list) else [scripts]):
        raise ToolError(
            "The project has a post-processing script, which would run a program on this computer. "
            "Remove it in the app to slice it here."
        )
    expected = {}
    objects = project.objects()
    for plate in plates:
        project.plate_shift(plate)
        here = [(o, i) for o in objects for i in o.instances if i.plate == plate and i.printable]
        outside = [o.name for o, i in here if project.outside_bed(project.bounds(o, i), plate)]
        if outside:
            raise ToolError(
                f"Outside the printable area of plate {plate}: {', '.join(outside)}. The slicer would leave "
                "them out without saying so. Move or arrange them, or mark them not printable."
            )
        expected[plate] = len(here)
    return expected


def _not_applied(settings: Settings, touched: set[str], used: dict[str, str]) -> list[dict[str, Any]]:
    """Changed settings the G-code reports with another value."""
    wrong = []
    for key in sorted(touched & used.keys()):
        wanted = settings.config[key]
        text = ",".join(map(str, wanted)) if isinstance(wanted, list) else str(wanted)
        if "gcode" in key or "\n" in text:
            continue
        if not same(text, used[key]):
            wrong.append({"key": key, "requested": wanted, "used": used[key]})
    return wrong


def _tree_supports(settings: Settings) -> bool:
    config = settings.config
    return config.get("enable_support") == "1" and str(config.get("support_type", "")).startswith("tree")


def _read_slice(file: Path, settings: Settings, expected: int) -> dict[str, Any]:
    if not file.is_file():
        raise ToolError("The slicer reported success but wrote no G-code.")
    result = gcode.summary(file)
    if wrong := _not_applied(settings, settings.touched, gcode.config(file)):
        result["not_applied"] = wrong
    if result.get("instances", expected) != expected:
        result["missing_objects"] = expected - result["instances"]
    return result


@tool()
def plate_slice(
    plates: int | Literal["all"] = 0, timeout_s: float = 3600, wait_s: float = WAIT
) -> dict[str, Any]:
    """Slice a plate (0-based) or "all" in the background. A large mesh takes minutes: the reply is then a job to
    poll with app_wait. Each plate gives time_s (normal mode), sport and silent times, filament grams and metres,
    layers, the slicer's warnings, not_applied (settings the slicer did not use as asked) and missing_objects. A
    crash of the slicer is retried once."""
    s = session()
    with s.lock:
        p = s.current()
        if plates == "all":
            numbers = [
                n for n in range(len(p.plates))
                if any(i.plate == n and i.printable for o in p.objects() for i in o.instances)
            ]  # fmt: skip
        else:
            numbers = [plates]
        expected = _sliceable(p, numbers)
        if not numbers or not all(expected.values()):
            raise ToolError("There is nothing printable to slice there.")
        free_space(s.root, 1 << 30)
        folder = s.folder("slice")
        p.write(folder / "input.3mf")
        revision = p.revision
        settings = Settings(copy.deepcopy(p.settings.config), s.store)
        settings.touched = set(p.settings.touched)

    def work(job: Job) -> dict[str, Any]:
        results, keep = [], False
        try:
            for done, plate in enumerate(numbers):
                job.progress = f"plate {plate} ({done + 1} of {len(numbers)})"
                out = folder / f"plate{plate}"
                retried = s.slicer.slice(folder / "input.3mf", out, plate, job, True, timeout_s)
                file = out / f"plate_{plate + 1}.gcode"
                result = {"plate": plate} | _read_slice(file, settings, expected[plate])
                if warnings := slice_warnings(out / "sliced.gcode.3mf", plate):
                    result["warnings"] = warnings
                if retried:
                    result["crashes_retried"] = retried
                results.append(result)
            reply: dict[str, Any] = {"plates": results}
            if _tree_supports(settings):
                reply["note"] = TREE_NOTE
            with s.lock:
                if s.project is not p:
                    reply["stale"] = "Another project was opened meanwhile; this slice cannot be exported."
                    return reply
                for result in results:
                    out = folder / f"plate{result['plate']}"
                    old = s.slices.get(result["plate"])
                    s.slices[result["plate"]] = PlateSlice(
                        revision, out / f"plate_{result['plate'] + 1}.gcode", out / "sliced.gcode.3mf", result
                    )
                    if old:
                        shutil.rmtree(old.gcode.parent, ignore_errors=True)
                keep = True
                if p.revision != revision:
                    reply["stale"] = "The project was edited meanwhile; slice again before exporting."
            return reply
        finally:
            (folder / "input.3mf").unlink(missing_ok=True)
            if not keep:
                shutil.rmtree(folder, ignore_errors=True)

    return s.jobs.reply(s.jobs.start("plate_slice", work), wait_s)


@tool(read_only=True)
def plate_slice_stats(
    plate: int = 0,
    include: list[Literal["features", "layers"]] | None = None,
    offset: int = 0,
    limit: int = 100,
) -> dict[str, Any]:
    """Numbers of a plate's up-to-date slice. features (default): seconds, share and length per line type; layers:
    Z and seconds per layer, paged. Both are estimated from the G-code's moves and scaled to the slicer's own
    time, so they add up to time_s; the summary is the slicer's. Some seconds on a large G-code file."""
    s = session()
    with s.lock:
        done = s.slice_of(plate)
        if done.breakdown is None:
            done.breakdown = gcode.breakdown(done.gcode)
        reply = dict(done.result)
        wanted = include if include is not None else ["features"]
        if "features" in wanted:
            reply["features"] = done.breakdown["features"]
        if "layers" in wanted:
            rows = done.breakdown["layers"]
            reply["layer_times"] = {
                "total": len(rows),
                "offset": offset,
                "items": rows[max(0, offset) : max(0, offset) + max(1, min(limit, 1000))],
            }
        if not done.breakdown["scaled_to_slicer_time"]:
            reply["note"] = "The G-code has no progress marks, so these times ignore acceleration."
        return reply


@tool()
def plate_compare(
    variants: dict[str, dict[str, Any]],
    plate: int = 0,
    repeats: int = 1,
    include_current: bool = True,
    timeout_s: float = 3600,
    wait_s: float = WAIT,
) -> dict[str, Any]:
    """Slice a plate with several sets of settings and compare time, filament and layers side by side, leaving
    the project as it is: {"thick": {"layer_height": 0.2}, "light": {"layer_height": 0.2, "wall_loops": 2}}. Each
    set is applied over the current settings, which are sliced too as "current". A variant that fails does not
    stop the others. repeats (1 to 5) slices each several times and reports medians with their range: use it with
    tree supports, where equal runs differ by about 3%. Keep one with settings_set."""
    s = session()
    if not 1 <= len(variants) <= MAX_VARIANTS:
        raise ToolError(f"Give 1 to {MAX_VARIANTS} variants.")
    if not 1 <= repeats <= 5:
        raise ToolError("repeats must be between 1 and 5.")
    if include_current and "current" in variants:
        raise ToolError('"current" names the unchanged project; call the variant something else.')
    with s.lock:
        p = s.current()
        expected = _sliceable(p, [plate])[plate]
        if not expected:
            raise ToolError("There is nothing printable to slice there.")
        free_space(s.root, 1 << 30)
        plans: list[tuple[str, dict[str, Any], Settings]] = []
        original = p.settings
        for name, values in ([("current", {})] if include_current else []) + list(variants.items()):
            trial = Settings(copy.deepcopy(original.config), s.store)
            trial.touched = set(original.touched)
            if values:
                try:
                    trial.write(values, None)
                except ToolError as exc:
                    raise ToolError(f"Variant '{name}': {exc}") from exc
            plans.append((name, values, trial))
        folder = s.folder("compare")
        try:
            for number, (_, _, trial) in enumerate(plans):
                p.settings = trial
                p.write(folder / f"{number}.3mf")
        finally:
            p.settings = original

    def work(job: Job) -> dict[str, Any]:
        finished = 0
        count = threading.Lock()

        def one(number: int, run: int) -> dict[str, Any] | ToolError:
            nonlocal finished
            out = folder / f"{number}-{run}"
            try:
                retried = s.slicer.slice(folder / f"{number}.3mf", out, plate, job, False, timeout_s)
                result = _read_slice(out / f"plate_{plate + 1}.gcode", plans[number][2], expected)
                return result | ({"crashes_retried": retried} if retried else {})
            except ToolError as exc:
                return exc
            finally:
                shutil.rmtree(out, ignore_errors=True)
                with count:
                    finished += 1
                    job.progress = f"{finished} of {len(plans) * repeats} slices done"

        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [[pool.submit(one, n, r) for r in range(repeats)] for n in range(len(plans))]
                outcomes = [[f.result() for f in row] for row in futures]
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        rows = [_row(name, values, runs) for (name, values, _), runs in zip(plans, outcomes, strict=True)]
        base = rows[0] if include_current and "error" not in rows[0] else None
        for row in rows[1:] if base else []:
            if "error" not in row:
                row["vs_current"] = {
                    "time_s": row["time_s"] - base["time_s"],
                    "time_pct": round(100 * (row["time_s"] / base["time_s"] - 1), 1),
                    "filament_g": round(row["filament_g"] - base["filament_g"], 2),
                }
        reply: dict[str, Any] = {"plate": plate, "variants": rows}
        if any(_tree_supports(trial) for _, _, trial in plans):
            reply["note"] = TREE_NOTE
        return reply

    return s.jobs.reply(s.jobs.start("plate_compare", work), wait_s)


def _row(name: str, values: dict[str, Any], runs: list[Any]) -> dict[str, Any]:
    good = [r for r in runs if not isinstance(r, ToolError)]
    row: dict[str, Any] = {"name": name, "values": values}
    if not good:
        return row | {"error": str(runs[0])}
    middle = sorted(good, key=lambda r: r["time_s"])[(len(good) - 1) // 2]
    row |= middle
    if len(runs) > 1:
        row["runs"] = len(good)
        row["filament_g"] = round(statistics.median(r["filament_g"] for r in good), 2)
        row["time_s_range"] = [min(r["time_s"] for r in good), max(r["time_s"] for r in good)]
        row["filament_g_range"] = [min(r["filament_g"] for r in good), max(r["filament_g"] for r in good)]
    if len(good) < len(runs):
        row["failed_runs"] = len(runs) - len(good)
    return row


def main() -> None:
    # A client may end the server with SIGTERM, which would skip atexit and leave slicers and files behind.
    signal.signal(signal.SIGTERM, lambda *_: _stop())
    mcp.run("stdio")


def _stop() -> None:
    if _session:
        _session.close()
    os._exit(0)


if __name__ == "__main__":
    main()
