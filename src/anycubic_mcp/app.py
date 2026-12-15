"""What every tool shares: the open project, its slices and jobs, and the MCP server they register with."""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from typing import Annotated, Any

import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__
from .errors import ToolError
from .install import Install
from .jobs import Jobs
from .presets import PresetStore
from .project import Project
from .slicer import Slicer

INSTRUCTIONS = """\
Edits, slices and compares Anycubic Slicer Next projects through the slicer's command line, without its window.
One project is open at a time. The file it came from is never changed: project_export writes a new one.
Workflow: project_open (a .3mf project) or project_import (STL/OBJ, or a plain 3MF) -> object_list,
settings_get -> edit -> plate_slice -> plate_slice_stats -> project_export.
Edits: settings_set and preset_select for the whole project (settings_set with object or part for one of them),
object_* for models, part_* for what is inside one, plate_* for plates, filament_* for colours. undo takes back
the last one. plate_compare slices setting variants and leaves the project as it is. plate_preview shows the
models or the sliced lines as a picture: use it to check a placement or a cut, and with colour_by filament to see
where each colour of a multicolour print goes. object_analyze finds overhangs,
parts that start in the air and walls too thin to print.
Slow calls reply {"status": "running", "job": "j1"}: poll app_wait with that job, never repeat the call.
Objects, parts, instances and plates are 0-based, filament slots and layers 1-based. Lengths are mm, paths
absolute. Any edit makes the last slice stale. Check not_applied in the slice reply: it lists settings the slicer
did not use as asked.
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
        self.root = Path(tempfile.mkdtemp(prefix="anycubic-mcp-"))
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
        busy = [j.id for j in self.jobs.running() if j.kind == "plate_slice"]
        if busy and (not done or done.revision != project.revision):
            raise ToolError(f"Still slicing ({busy[-1]}). Wait for it with app_wait, then ask again.")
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


mcp = MCPServer("anycubic-mcp", version=__version__, instructions=INSTRUCTIONS, log_level="WARNING")


PlateIndex = Annotated[int, Field(ge=0, description="Plate, 0-based")]
ObjectIndex = Annotated[int, Field(ge=0, description="Object, 0-based, as object_list numbers it")]
ObjectIndexes = Annotated[
    list[ObjectIndex], Field(min_length=1, description="Objects, 0-based, as object_list numbers them")
]
PartIndex = Annotated[int, Field(ge=0, description="Part of the object, 0-based, as object_list numbers it")]
InstanceIndex = Annotated[int, Field(ge=0, description="Copy of the object, 0-based")]
Slot = Annotated[int, Field(ge=1, description="Filament slot, 1-based")]
Seconds = Annotated[
    float, Field(ge=0, le=50, description="Seconds to wait for the result before replying with a job to poll")
]
Overwrite = Annotated[bool, Field(description="Replace the file if it exists")]
Discard = Annotated[bool, Field(description="Drop changes of the open project that were not exported")]
Limit = Annotated[int, Field(ge=1, le=1000, description="Most entries to return")]
Offset = Annotated[int, Field(ge=0, description="Entries to skip: next_offset of the page before")]
AbsolutePath = Annotated[str, Field(min_length=1, description="Absolute path")]


def tool(read_only: bool = False, destructive: bool = False, idempotent: bool = False):
    """Register a tool that runs in a worker thread, so a slow one never holds up the connection.

    idempotent: repeating the call with the same arguments changes nothing more."""

    def register(fn):
        @wraps(fn)
        async def call(**kwargs):
            return await anyio.to_thread.run_sync(lambda: fn(**kwargs))

        hints = ToolAnnotations(
            read_only_hint=read_only,
            destructive_hint=destructive,
            idempotent_hint=read_only or idempotent,
            open_world_hint=False,
        )
        mcp.tool(annotations=hints)(call)
        # The SDK drops arguments it does not know. A misspelt one would then act on the default plate or
        # object without a word, so they are refused.
        made = mcp._tool_manager.get_tool(fn.__name__)
        arguments = made.fn_metadata.arg_model
        arguments.model_config["extra"] = "forbid"
        arguments.model_rebuild(force=True)
        made.parameters["additionalProperties"] = False
        return fn

    return register


def page(rows: list[Any], offset: int, limit: int) -> dict[str, Any]:
    """Part of a list, saying where the next part starts."""
    reply = {"total": len(rows), "offset": offset, "items": rows[offset : offset + limit]}
    if offset + limit < len(rows):
        reply["next_offset"] = offset + limit
    return reply


def input_file(path: str, allowed: set[str]) -> Path:
    file = Path(path).expanduser()
    if not file.is_absolute():
        raise ToolError(f"Give an absolute path, not '{path}'.")
    if file.suffix.lower() in {".step", ".stp"} and ".stl" in allowed:
        raise ToolError(
            f"{file.name}: the slicer's command line cannot read STEP. Open it in the app and save the project, "
            "or export it as STL from there or from your CAD program."
        )
    if file.suffix.lower() not in allowed:
        raise ToolError(f"{file.name}: expected {', '.join(sorted(allowed))}")
    if not file.is_file():
        raise ToolError(f"File not found: {file}")
    return file


def output_file(path: str, overwrite: bool) -> Path:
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


def scene(project: Project) -> dict[str, Any]:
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


def close() -> None:
    if _session:
        _session.close()


def stop() -> None:
    close()
    os._exit(0)
