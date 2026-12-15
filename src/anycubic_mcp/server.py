"""The tools for projects, settings, slicing and comparing. Those that edit the model are in model_tools."""

from __future__ import annotations

import copy
import shutil
import signal
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Any, Literal, NotRequired

from mcp.server.mcpserver import Image
from pydantic import Field
from typing_extensions import TypedDict

from . import __version__, archive, gcode, render
from .app import (
    AbsolutePath,
    Discard,
    InstanceIndex,
    Limit,
    ObjectIndex,
    ObjectIndexes,
    Offset,
    Overwrite,
    PartIndex,
    PlateIndex,
    PlateSlice,
    Seconds,
    Slot,
    close,
    input_file,
    mcp,
    output_file,
    page,
    scene,
    session,
    stop,
    tool,
)
from .editing import plate_settings
from .errors import ToolError
from .jobs import Job
from .mesh import section_width, write_stl
from .project import Project, is_project
from .settings import Settings, same
from .slicer import NoReason, free_space, slice_warnings

MODEL_FILES = {".stl", ".3mf", ".obj"}
WAIT = 20.0
MAX_VARIANTS = 12
TREE_NOTE = (
    "Tree supports are not deterministic in this slicer: the same project gave times and weights about 3% "
    "apart between runs. Treat smaller differences as noise, or use repeats in plate_compare."
)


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
            state["project"] = scene(s.project) | {
                "unsaved_changes": s.project.revision != s.saved_revision,
                "sliced_plates": [p for p, d in s.slices.items() if d.revision == s.project.revision],
            }
        return state


@tool(read_only=True)
def app_wait(job: str, timeout_s: Seconds = 30) -> dict[str, Any]:
    """Wait for a job, up to timeout_s seconds (max 50), and return its result. On timeout the reply has
    status "running": call it again."""
    s = session()
    return s.jobs.reply(s.jobs.get(job), timeout_s)


@tool(idempotent=True)
def job_cancel(job: str) -> dict[str, Any]:
    """Stop a running job and the slicer processes it started."""
    entry = session().jobs.get(job)
    was_running = entry.status == "running"
    entry.cancel.set()
    entry.done.wait(10)
    return entry.describe() | {"was_running": was_running}


# ---------------------------------------------------------------------- project
@tool()
def project_open(path: AbsolutePath, discard_changes: Discard = False) -> dict[str, Any]:
    """Open a .3mf project with the settings it was saved with. The server works on a copy, so the file is
    never changed. A 3MF without slicer settings is refused: project_import takes it. Refused when the open
    project has changes not yet exported, unless discard_changes."""
    s = session()
    source = input_file(path, {".3mf"})
    if not is_project(source):
        raise ToolError(
            f"{source.name} is not a project saved by Anycubic Slicer Next or a related slicer. "
            "Add its models with project_import."
        )
    with s.lock:
        s.check_unsaved(discard_changes)
        s.adopt(Project(source, s.folder("project"), s.store, path=str(source)), saved=True)
        reply = scene(s.project)
        scripts = s.project.settings.config.get("post_process")
        if scripts and any(scripts if isinstance(scripts, list) else [scripts]):
            reply["warning"] = "This project runs a post-processing script, so it will not be sliced here."
        return reply


@tool()
def project_import(
    paths: list[AbsolutePath],
    printer: str | None = None,
    process: str | None = None,
    filament: str | None = None,
    plate: PlateIndex = 0,
    new_project: bool = False,
    discard_changes: Discard = False,
    wait_s: Seconds = WAIT,
) -> dict[str, Any]:
    """Add models (STL, OBJ, or the objects of a 3MF) to a plate of the open project. With no project
    open, or with new_project, start a project from them: printer is a preset name from preset_list (default:
    the one selected in the app), process and filament default to that printer's. STL and OBJ keep the
    orientation of the file; sizes_mm gives each object's size. New models land where the slicer puts them,
    possibly over others: object_arrange afterwards. outside_bed names those that do not fit."""
    s = session()
    files = [input_file(p, MODEL_FILES) for p in paths]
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
        process = process and s.store.get("process", process, printer).name
        filament = filament and s.store.get("filament", filament, printer).name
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
            project = Project(made, s.folder("project"), s.store, name=loose[0].stem)
            if not any(f.suffix.lower() == ".3mf" for f in loose) and project.unturn() and len(loose) > 1:
                try:
                    project.arrange(0, 6, False)
                except ToolError:
                    pass  # they stay where the slicer put them, maybe overlapping
            parts.insert(0, project)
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
            with s.project.atomic():
                added = [i for part in parts for i in s.project.merge(part, plate)]
            if fresh:
                s.project.forget_history()
            added = added or [o.index for o in s.project.objects()]
            rows = [o for o in s.project.describe() if o["index"] in added]
            sizes = {o["index"]: o["instances"][0]["size"] for o in rows if o["instances"]}
            reply = {"added": added, "sizes_mm": sizes}
            if outside := [o["index"] for o in rows if any("outside_bed" in i for i in o["instances"])]:
                reply["outside_bed"] = outside
            return reply | scene(s.project)

    return s.jobs.reply(s.jobs.start("project_import", work), wait_s)


@tool(destructive=True)
def project_export(
    path: AbsolutePath,
    format: Literal["gcode", "sliced_3mf", "3mf", "stl"] | None = None,
    plate: PlateIndex = 0,
    objects: ObjectIndexes | None = None,
    overwrite: Overwrite = False,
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
    target = output_file(path, overwrite)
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
def object_list(detail: bool = False, limit: Limit = 200, offset: Offset = 0) -> dict[str, Any]:
    """Objects with their setting overrides and instances: plate, printable, size in mm, and position, which is
    the centre in X and Y on the plate and the lowest point in Z. outside_bed marks one the slicer would
    silently leave out. Objects of several parts list them. With detail, each part's size in the object's own
    coordinates, triangles, volume and open_edges (0 for a closed mesh). A mesh of millions of triangles takes
    some seconds the first time. Indices shift when objects are deleted."""
    s = session()
    with s.lock:
        reply = page(s.current().describe(detail), offset, limit)
        return {"objects": reply.pop("items")} | reply


@tool()
def object_transform(
    object: ObjectIndex,
    instance: InstanceIndex = 0,
    plate: PlateIndex | None = None,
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
    replace it. It is put back on the bed unless drop_to_bed is false. plate moves it to another plate first."""
    s = session()
    with s.lock:
        p = s.current()
        with p.atomic():
            if plate is not None:
                p.move_to_plate(p.object(object), instance, plate)
            return p.transform(
                p.object(object), instance, mode, translate, position, rotate, scale, size, drop_to_bed
            )


class Placement(TypedDict):
    object: int
    instance: NotRequired[int]
    mode: NotRequired[Literal["relative", "absolute"]]
    translate: NotRequired[list[float]]
    position: NotRequired[list[float]]
    rotate: NotRequired[list[float]]
    scale: NotRequired[float | list[float]]
    size: NotRequired[list[float | None]]
    drop_to_bed: NotRequired[bool]


@tool()
def object_transform_many(
    moves: Annotated[list[Placement], Field(min_length=1, max_length=200)],
) -> dict[str, Any]:
    """Move, turn or resize several objects in one step: each move names an object and takes what
    object_transform takes, except plate. If one of them is wrong, nothing moves."""
    s = session()
    with s.lock:
        p = s.current()
        with p.atomic():
            for move in moves:
                how = dict(move)
                p.transform(p.object(how.pop("object")), **how)
        rows = p.describe()
        return {"objects": [rows[i] for i in dict.fromkeys(m["object"] for m in moves)]}


@tool(idempotent=True)
def object_reorder(order: ObjectIndexes) -> dict[str, Any]:
    """Put the objects in another order: order lists every index once, first to last. With print_sequence
    "by object" they print in that order. Indices change with it."""
    s = session()
    with s.lock:
        p = s.current()
        p.reorder(order)
        return {"objects": [{"index": o.index, "name": o.name} for o in p.objects()]}


@tool()
def object_clone(
    objects: ObjectIndexes, count: int = 1, arrange: bool = True, spacing: float = 6.0
) -> dict[str, Any]:
    """Add count copies of each object as new objects on the same plate, with the original's settings: count 3
    of one object makes 4 pieces in all.
    With arrange the plates concerned are then arranged; if the copies do not fit, nothing is added. Without
    it the copies lie exactly on the original until moved."""
    s = session()
    with s.lock:
        p = s.current()
        with p.atomic():
            added = p.clone(objects, count)
            if arrange:
                plates = {i.plate for n in objects for i in p.object(n).instances if i.plate is not None}
                for plate in sorted(plates):
                    p.arrange(plate, spacing, False)
        total = len(p.objects())
        return {"added": added, "originals_kept": objects, "object_count": total, "arranged": arrange}


@tool(destructive=True)
def object_delete(objects: ObjectIndexes) -> dict[str, Any]:
    """Remove objects from the project. The objects after them move down in index."""
    s = session()
    with s.lock:
        p = s.current()
        return {"deleted": p.delete(objects), "object_count": len(p.objects())}


@tool(idempotent=True)
def object_set_printable(objects: ObjectIndexes, printable: bool) -> dict[str, Any]:
    """Include objects in slicing or leave them out, without removing them."""
    s = session()
    with s.lock:
        s.current().set_printable(objects, printable)
        return {"objects": objects, "printable": printable}


@tool(idempotent=True)
def object_arrange(plate: PlateIndex = 0, spacing: float = 6.0, rotate: bool = False) -> dict[str, Any]:
    """Arrange a plate's printable objects in rows by their bounding boxes, centred on the bed, spacing mm
    apart. rotate allows quarter turns. Simpler than the app's own arrange: it does not nest shapes or keep
    clear of a prime tower. If they do not fit, nothing moves."""
    s = session()
    with s.lock:
        p = s.current()
        count = p.arrange(plate, spacing, rotate)
        return {"arranged": count, "plate": plate, "objects": p.describe()}


@tool()
def object_auto_orient(objects: ObjectIndexes | None = None, wait_s: Seconds = WAIT) -> dict[str, Any]:
    """Turn objects (default: all) to the orientation the slicer's own auto-orient picks, and put them on the
    bed. Objects may overlap afterwards: object_arrange."""
    s = session()
    with s.lock:
        p = s.current()
        chosen = (
            [p.object(i).index for i in objects] if objects is not None else [o.index for o in p.objects()]
        )
        folder = s.folder("orient")
        p.write(folder / "input.3mf", for_slicer=True)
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
    type: SettingType,
    query: str = "",
    filament_slot: Slot = 1,
    modified_only: bool = False,
    limit: Limit = 50,
    offset: Offset = 0,
) -> dict[str, Any]:
    """Settings of a type with their values; preset_value shows where one differs from its preset. query keeps
    keys containing it ("support", "speed"), modified_only those that differ. accepts lists the words a setting
    takes. type project holds what belongs to no preset (plate type, prime tower, colours)."""
    s = session()
    with s.lock:
        settings = s.current().settings
        keys = [k for k in settings.keys(type) if query.lower() in k]
        if modified_only:
            changed = settings.modified(type, filament_slot) if type != "project" else []
            keys = [k for k in keys if k in changed]
        reply = {"type": type} | page(keys, offset, limit)
        return reply | {"items": settings.read(reply["items"], filament_slot)["items"]}


@tool(read_only=True)
def settings_get(
    keys: list[str], filament_slot: Slot = 1, object: ObjectIndex | None = None, part: PartIndex | None = None
) -> dict[str, Any]:
    """Settings by key, each with its type, value and, where it differs, preset_value. With object, what that
    object, or that part of it, overrides (value null: it prints with the global one). Unknown keys come back with similar names."""
    s = session()
    with s.lock:
        p = s.current()
        reply = p.settings.read(keys, filament_slot)
        if object is not None:
            obj = p.object(object)
            own = p.overrides(p.part(obj, part).settings if part is not None else obj.settings)
            reply["items"] = [
                {"key": i["key"], "type": i["type"], "value": own.get(i["key"]), "global": i["value"]}
                for i in reply["items"]
            ]
        return reply


@tool(idempotent=True)
def settings_set(
    values: dict[str, Any],
    type: SettingType | None = None,
    filament_slot: Slot = 1,
    object: ObjectIndex | None = None,
    part: PartIndex | None = None,
) -> dict[str, Any]:
    """Change settings: {"layer_height": 0.2, "sparse_infill_pattern": "lightning"}. All are checked first and
    applied together. null takes a key back to its preset. A setting with several entries takes one value for
    all, {"index": i, "value": v} for one, or the whole list. Filament settings go to filament_slot, together
    with their per-nozzle copies (_HS, _BRASS), which the slicer really uses. With object, set process settings
    for that object, or that part of it (a modifier), alone (null removes one). changed lists everything that changed."""
    s = session()
    with s.lock:
        p = s.current()
        if object is not None:
            obj = p.object(object)
            notes = [n for k, v in values.items() if v is not None for n in p.settings.notes(k, str(v))]
            target = p.part(obj, part).settings if part is not None else obj.settings
            changed = p.set_overrides(target, values)
            return {"object": object, "part": part, "changed": changed, **({"notes": notes} if notes else {})}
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
    limit: Limit = 100,
    offset: Offset = 0,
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
        return {"type": type, "printer": printer if type != "printer" else None} | page(rows, offset, limit)


@tool(idempotent=True)
def preset_select(
    type: Literal["printer", "process", "filament"],
    name: str,
    filament_slot: Slot = 1,
    preset_changes: Literal["transfer", "discard"] | None = None,
) -> dict[str, Any]:
    """Switch the project to a preset by its exact name. For a process or filament, the name without the printer
    suffix (" @Anycubic Kobra X 0.4 nozzle") also works when only one preset of that name fits the printer. A printer also brings its default process and filament
    where the current ones do not fit it, and objects keep their place relative to the bed's centre; with several plates, only a printer with a bed
    of the same size is taken. When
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
                raise ToolError(
                    "This project has several plates, and that printer's bed has another size. Switch it in the app, or in a project with one plate."
                )
            p.recentre(new_low + new_size / 2 - low - size / 2)
            reply["note"] = "The bed changed size. Check object_list for outside_bed."
        p.touch()
        return reply


# ---------------------------------------------------------------------- plates
@tool(read_only=True)
def plate_list() -> dict[str, Any]:
    """Plates with their name, objects, own settings, G-code at given layers, and whether an up-to-date slice
    exists."""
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
                    "settings": plate_settings(p, number),
                    "layer_gcode": [c.describe() for c in p.extras.codes[number]],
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
        low = {o.name: project.bounds(o, i)[0, 2] for o, i in here}
        if sunk := [name for name, z in low.items() if z < -0.001]:
            raise ToolError(
                f"Partly below the bed: {', '.join(sunk)}. The slicer's command line crashes on that. Put them on "
                "the bed with object_transform, or remove what is below with object_cut (z 0, keep upper)."
            )
        if low and min(low.values()) > 0.05:
            raise ToolError(
                f"Nothing on plate {plate} touches the bed, which the slicer refuses. Use object_transform with "
                "drop_to_bed."
            )
        expected[plate] = len(here)
    return expected


def _on_plate(settings: Settings, own: dict[str, Any]) -> Settings:
    """The settings a plate prints with, its own over the global ones."""
    view = Settings(settings.config | own, settings.store)
    view.touched = settings.touched | own.keys()
    return view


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


def _explain(warning: str, settings: Settings) -> str:
    """Add the numbers behind a warning the slicer words too briefly."""
    if not warning.startswith("bed temperature too high"):
        return warning
    plate = {"High Temp Plate": "hot_plate_temp", "Cool Plate": "cool_plate_temp"}
    key = plate.get(str(settings.config.get("curr_bed_type")), "textured_plate_temp")
    bed, soft = settings.config.get(key), settings.config.get("temperature_vitrification")
    return (
        f"{warning}: the bed is at {'/'.join(map(str, bed or ['?']))} °C ({key}) and the filament softens at "
        f"{'/'.join(map(str, soft or ['?']))} °C (temperature_vitrification). Common with these presets; in a "
        "closed printer, open the door or lid to avoid clogs."
    )


def _reason(project: Project, plate: int, settings: Settings) -> str:
    """Why the slicer may have given up on a plate without a word: an object that stands on a point."""
    height = float(settings.config.get("initial_layer_print_height", 0.2))
    thin = []
    for obj in project.objects():
        if not any(i.plate == plate and i.printable for i in obj.instances):
            continue
        meshes = project.placed_meshes(obj, plate)
        low = min((m.vertices[:, 2].min() for m in meshes), default=0.0)
        if meshes and max(section_width(m, low + height / 2) for m in meshes) < 0.4:
            thin.append(f"'{obj.name}'")
    if not thin:
        return "Try the objects one at a time to find the one it stops at."
    return (
        f"Likely cause: {', '.join(thin)} touches the bed in a spot narrower than a line, which leaves the first "
        "layer empty. Turn it, cut its bottom flat or enable supports."
    )


def _tree_supports(settings: Settings) -> bool:
    config = settings.config
    return config.get("enable_support") == "1" and str(config.get("support_type", "")).startswith("tree")


def _read_slice(file: Path, settings: Settings, expected: int) -> dict[str, Any]:
    if not file.is_file():
        raise ToolError("The slicer reported success but wrote no G-code.")
    result = gcode.summary(file)
    result["not_applied"] = _not_applied(settings, settings.touched, gcode.config(file))
    if result.get("instances", expected) != expected:
        result["missing_objects"] = expected - result["instances"]
    return result


@tool(idempotent=True)
def plate_slice(
    plates: int | Literal["all"] = 0, timeout_s: float = 3600, wait_s: Seconds = WAIT
) -> dict[str, Any]:
    """Slice a plate (0-based) or "all" in the background. A large mesh takes minutes: the reply is then a job to
    poll with app_wait. Each plate gives time_s (normal mode), sport and silent times, filament grams and metres,
    layers (those that print only supports count too), the slicer's warnings, not_applied (settings the slicer did
    not use as asked; empty when all is well) and missing_objects. A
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
        p.write(folder / "input.3mf", for_slicer=True)
        revision = p.revision
        settings = Settings(copy.deepcopy(p.settings.config), s.store)
        settings.touched = set(p.settings.touched)
        views = {n: _on_plate(settings, plate_settings(p, n)) for n in numbers}

    def work(job: Job) -> dict[str, Any]:
        results, keep = [], False
        try:
            for done, plate in enumerate(numbers):
                job.progress = f"plate {plate} ({done + 1} of {len(numbers)})"
                out = folder / f"plate{plate}"
                try:
                    retried = s.slicer.slice(folder / "input.3mf", out, plate, job, True, timeout_s)
                except NoReason as exc:
                    with s.lock:
                        raise ToolError(f"Plate {plate}: {exc} {_reason(p, plate, views[plate])}") from None
                file = out / f"plate_{plate + 1}.gcode"
                result = {"plate": plate} | _read_slice(file, views[plate], expected[plate])
                if warnings := slice_warnings(out / "sliced.gcode.3mf", plate):
                    result["warnings"] = [_explain(w, views[plate]) for w in warnings]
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
    plate: PlateIndex = 0,
    include: list[Literal["features", "layers"]] | None = None,
    offset: Offset = 0,
    limit: Limit = 100,
) -> dict[str, Any]:
    """Numbers of a plate's up-to-date slice. The summary is the slicer's own, except object_filaments (the slots
    each object prints with), filament_order (the first 20 stretches) and purge_between_objects_g, an estimate of
    what filament_g leaves out when objects print one by one. features (default): seconds, share,
    length and grams per line type, with the filament purged at colour changes under "Filament change"; layers: Z and seconds per layer, paged. Those seconds are worked out from the
    moves and scaled to add up to time_s: against the app's table, the large types are within 6% and small ones
    made of many short lines within 20%. Some seconds on a large G-code file."""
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
            reply["layer_times"] = page(done.breakdown["layers"], offset, limit)
        if not done.breakdown["scaled_to_slicer_time"]:
            reply["note"] = "The G-code has no progress marks, so these times ignore acceleration."
        return reply


@tool(destructive=True)
def plate_preview(
    plate: PlateIndex = 0,
    show: Literal["model", "slice"] = "model",
    view: Literal["iso", "top", "front", "right", "back", "bottom"] = "iso",
    whole_bed: bool = False,
    first_layer: Annotated[int, Field(ge=1)] = 1,
    layer: Annotated[int, Field(ge=1)] | None = None,
    colour_by: Literal["feature", "filament"] = "feature",
    path: AbsolutePath | None = None,
    overwrite: Overwrite = False,
) -> Any:
    """A picture of a plate. model: the objects as placed, each in a colour, without modifiers and negative
    parts. slice: the printed lines of an up-to-date slice, from first_layer up to layer (1-based, all by
    default): layer 40 in view iso is the print stopped there; with first_layer 40 too and view top, that layer
    alone. Lines are coloured by type (colour_by feature), or with filament in the colour of the filament slot
    that prints them, which shows where each colour of a multicolour print goes. It frames the objects, or the
    bed with whole_bed; the bed's red edge is its front (X), the green one its left side (Y). path also saves the
    PNG, in a new file unless overwrite. The reply says what each colour is. Some seconds for a large model."""
    s = session()
    target = output_file(path, overwrite) if path else None
    if target and target.suffix.lower() != ".png":
        raise ToolError("path must end in .png.")
    if colour_by == "filament" and show != "slice":
        raise ToolError('colour_by "filament" needs show "slice".')
    with s.lock:
        p = s.current()
        p.plate_shift(plate)
        low, size, _ = p.bed()
        reply: dict[str, Any] = {"plate": plate, "show": show, "view": view}
        if show == "slice":
            t = gcode.toolpath(s.slice_of(plate).gcode)
            last = len(t.heights) if layer is None else layer
            if not 1 <= first_layer <= last <= len(t.heights):
                raise ToolError(f"Layers go from 1 to {len(t.heights)}, and first_layer not above layer.")
            t.ends[:, :2] -= low
            filaments = None
            if colour_by == "filament":
                filaments = [p.settings.colour(slot) for slot in range(1, p.settings.slots + 1)]
            picture, key = render.lines(t, size, view, whole_bed, (first_layer - 1, last - 1), filaments)
            if not picture:
                raise ToolError("Those layers print nothing.")
            reply |= {"layers": [first_layer, last], "z": t.heights[last - 1]}
            if colour_by == "filament":
                reply["colour_by"] = "filament"
                if len(set(key.values())) < len(key):
                    reply["note"] = (
                        "Some of these filaments have the same colour; filament_set_colour tells them apart."
                    )
        else:
            meshes, key = [], {}
            for obj in p.objects():
                colour = render.OBJECT_COLOURS[obj.index % len(render.OBJECT_COLOURS)]
                for mesh in p.placed_meshes(obj, plate):
                    key[f"{obj.index}: {obj.name}"] = colour
                    mesh.vertices[:, :2] -= low
                    meshes.append((mesh, colour))
            if not meshes:
                raise ToolError(f"Plate {plate} is empty.")
            picture = render.models(meshes, size, view, whole_bed)
    if target:
        with archive.landing(target) as temporary:
            temporary.write_bytes(picture)
        reply["path"] = str(target)
    return [Image(data=picture, format="png"), reply | {"colours": key}]


@tool(idempotent=True)
def plate_compare(
    variants: dict[str, dict[str, Any]],
    plate: PlateIndex = 0,
    repeats: int = 1,
    include_current: bool = True,
    timeout_s: float = 3600,
    wait_s: Seconds = WAIT,
) -> dict[str, Any]:
    """Slice a plate with several sets of settings and compare time, filament and layers side by side, leaving
    the project as it is: {"thick": {"layer_height": 0.2}, "light": {"layer_height": 0.2, "wall_loops": 2}}. Each
    set is applied over the current settings, which are sliced too as "current". A variant that fails does not
    stop the others. repeats (1 to 5) slices each several times and reports the middle one with the range: use it with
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
        own = plate_settings(p, plate)
        folder = s.folder("compare")
        try:
            for number, (_, _, trial) in enumerate(plans):
                p.settings = trial
                p.write(folder / f"{number}.3mf", for_slicer=True)
        finally:
            p.settings = original

    def work(job: Job) -> dict[str, Any]:
        finished = 0
        count = threading.Lock()
        job.progress = f"0 of {len(plans) * repeats} slices done"

        def one(number: int, run: int) -> dict[str, Any] | ToolError:
            nonlocal finished
            out = folder / f"{number}-{run}"
            try:
                retried = s.slicer.slice(folder / f"{number}.3mf", out, plate, job, False, timeout_s)
                result = _read_slice(
                    out / f"plate_{plate + 1}.gcode", _on_plate(plans[number][2], own), expected
                )
                return result | ({"crashes_retried": retried} if retried else {})
            except NoReason as exc:
                with s.lock:
                    return ToolError(f"{exc} {_reason(p, plate, plans[number][2])}")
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
        row["time_s_range"] = [min(r["time_s"] for r in good), max(r["time_s"] for r in good)]
        row["filament_g_range"] = [min(r["filament_g"] for r in good), max(r["filament_g"] for r in good)]
    if len(good) < len(runs):
        row["failed_runs"] = len(runs) - len(good)
    return row


from . import model_tools  # noqa: F401  registers its tools, listed after those above


def main() -> None:
    # A client may end the server with SIGTERM, which would skip atexit and leave slicers and files behind.
    signal.signal(signal.SIGTERM, lambda *_: stop())
    try:
        mcp.run("stdio")
    finally:
        close()  # Python would first wait for a comparison to slice everything it still has to


if __name__ == "__main__":
    main()
