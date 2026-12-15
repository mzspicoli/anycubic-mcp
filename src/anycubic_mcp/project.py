"""An open 3MF project: its scene, its plates and the file it is written back to.

The user's file is copied into a working folder on open and never touched again. Edits change three small
members in memory (model, model settings, project settings); meshes stay in the working copy.

Transforms follow the 3MF convention: points are row vectors, so p' = p @ linear + offset."""

from __future__ import annotations

import copy
import itertools
import json
import math
import posixpath
import re
import shutil
import uuid
import zipfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from lxml import etree

from . import archive
from .errors import ToolError
from .mesh import Mesh, open_edges, read_meshes
from .settings import Settings
from .sidecars import Extras

MODEL = "3D/3dmodel.model"
MODEL_RELS = "3D/_rels/3dmodel.model.rels"
MODEL_SETTINGS = "Metadata/model_settings.config"
PROJECT_SETTINGS = "Metadata/project_settings.config"
CORE = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
PROD = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}"
# Output of an earlier slice. It stops matching as soon as a setting changes, so it is dropped on open.
_SLICE_OUTPUT = re.compile(
    r"Metadata/(plate_\d+\.gcode(\.md5|\.metadata)?|_rels/model_settings\.config\.rels)$"
)
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, remove_blank_text=False)
PLATE_GAP = 1.2  # plates sit on a grid whose step is the bed size times this
MAX_COPIES = 200
MAX_UNDO = 50


@dataclass
class _State:
    model: etree._Element
    model_settings: etree._Element
    config: dict[str, Any]
    touched: set[str]
    extras: Extras
    revision: int


@dataclass
class Instance:
    index: int
    item: etree._Element
    plate: int | None

    @property
    def printable(self) -> bool:
        return self.item.get("printable", "1") != "0"


@dataclass
class Object:
    index: int
    id: str
    name: str
    element: etree._Element
    settings: etree._Element
    instances: list[Instance]


# The slicer's name for what a part is -> the name used here, as in OrcaSlicer's MCP server.
PART_TYPES = {
    "normal_part": "part",
    "negative_part": "negative",
    "modifier_part": "modifier",
    "support_blocker": "support_blocker",
    "support_enforcer": "support_enforcer",
}


@dataclass
class Part:
    id: str
    name: str
    component: etree._Element
    settings: etree._Element

    @property
    def kind(self) -> str:
        return self.settings.get("subtype", "normal_part")

    @property
    def transform(self) -> np.ndarray:
        return numbers(self.component.get("transform"))


def numbers(text: str | None) -> np.ndarray:
    return np.array([float(v) for v in (text or "1 0 0 0 1 0 0 0 1 0 0 0").split()]).reshape(4, 3)


def matrix_text(matrix: np.ndarray) -> str:
    return " ".join(f"{v + 0.0:.9g}" for v in matrix.ravel())


def rotation(degrees: list[float]) -> np.ndarray:
    """Rotation about X, then Y, then Z, for row vectors."""
    x, y, z = np.radians(degrees)
    rx = np.array([[1, 0, 0], [0, math.cos(x), math.sin(x)], [0, -math.sin(x), math.cos(x)]])
    ry = np.array([[math.cos(y), 0, -math.sin(y)], [0, 1, 0], [math.sin(y), 0, math.cos(y)]])
    rz = np.array([[math.cos(z), math.sin(z), 0], [-math.sin(z), math.cos(z), 0], [0, 0, 1]])
    return rx @ ry @ rz


def metadata(element: etree._Element, key: str) -> etree._Element | None:
    return next((m for m in element.findall("metadata") if m.get("key") == key), None)


def set_metadata(element: etree._Element, key: str, value: str | None) -> None:
    entry = metadata(element, key)
    if value is None:
        if entry is not None:
            element.remove(entry)
    elif entry is not None:
        entry.set("value", value)
    else:
        element.insert(len(element.findall("metadata")), etree.Element("metadata", key=key, value=value))


def filament_of(element: etree._Element) -> int:
    entry = metadata(element, "extruder")
    return max(1, int(entry.get("value"))) if entry is not None else 1


def is_project(path: Path) -> bool:
    """Whether a 3MF carries slicer settings and split meshes, so that it can be edited as it is."""
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if not {MODEL, MODEL_SETTINGS, PROJECT_SETTINGS} <= names:
                return False
            with z.open(MODEL) as main:
                tail = b""
                while chunk := main.read(1 << 20):
                    if b"<mesh" in tail + chunk:
                        return False
                    tail = chunk[-8:]
            return True
    except zipfile.BadZipFile as exc:
        raise ToolError(f"{path.name} is not a valid 3MF file.") from exc


class Project:
    def __init__(self, source: Path, workdir: Path, store, name: str | None = None, path: str | None = None):
        self.name = name or source.name
        self.path = path
        self.file = workdir / "project.3mf"
        shutil.copyfile(source, self.file)
        try:
            with zipfile.ZipFile(self.file) as z:
                self.model = etree.fromstring(z.read(MODEL), _PARSER)
                self.model_settings = etree.fromstring(z.read(MODEL_SETTINGS), _PARSER)
                self.settings = Settings(json.loads(z.read(PROJECT_SETTINGS)), store)
                self.extras = Extras.read(z, [o.id for o in self.objects()], len(self.plates))
        except (KeyError, ValueError, etree.XMLSyntaxError, zipfile.BadZipFile) as exc:
            raise ToolError(f"{source.name} cannot be read as a slicer project: {exc}") from exc
        self.revision = 0
        self._revisions = itertools.count(1)
        self._undo: list[tuple[Any, _State]] = []
        self._redo: list[_State] = []
        self.call: Any = None  # edits of one tool call are undone together
        self._meshes: dict[str, dict[str, Mesh]] = {}
        self._points: dict[str, np.ndarray] = {}
        self._now = self._state()

    # ------------------------------------------------------------------ file
    def write(self, target: Path, for_slicer: bool = False) -> None:
        """Write the project. The slicer's command line crashes on a plate with a name, so a copy made for it
        leaves the names out."""
        dump = {"xml_declaration": True, "encoding": "UTF-8"}
        used = {(c.get(f"{PROD}path") or "").lstrip("/") for c in self.model.iter(f"{CORE}component")}
        with zipfile.ZipFile(self.file) as z:
            meshes = {n for n in z.namelist() if n.startswith("3D/Objects/")}
            rels = etree.fromstring(z.read(MODEL_RELS), _PARSER) if MODEL_RELS in z.namelist() else None
        unused = meshes - used  # of deleted objects
        model_settings = self.model_settings
        if for_slicer:
            model_settings = copy.deepcopy(model_settings)
            for plate in model_settings.findall("plate"):
                set_metadata(plate, "plater_name", "")
        files = {
            MODEL: etree.tostring(self.model, **dump),
            MODEL_SETTINGS: etree.tostring(model_settings, **dump),
            PROJECT_SETTINGS: json.dumps(self.settings.config, indent=4, ensure_ascii=False).encode(),
        }
        if unused and rels is not None:
            for entry in list(rels):
                if entry.get("Target", "").lstrip("/") in unused:
                    rels.remove(entry)
            files[MODEL_RELS] = etree.tostring(rels, **dump)
        files |= self.extras.files([o.id for o in self.objects()], len(self.plates))
        archive.rewrite(
            self.file,
            target,
            files,
            lambda name: bool(_SLICE_OUTPUT.match(name)) or name in unused or name in Extras.NAMES,
        )

    def add_members(self, members: dict[str, bytes]) -> None:
        """Add mesh files to the working copy."""
        with zipfile.ZipFile(self.file) as z:
            rels = etree.fromstring(z.read(MODEL_RELS), _PARSER)
        for member in members:
            etree.SubElement(
                rels,
                f"{{{rels.nsmap[None]}}}Relationship",
                Target="/" + member,
                Id="rel-" + uuid.uuid4().hex[:8],
                Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel",
            )
        rels_text = etree.tostring(rels, xml_declaration=True, encoding="UTF-8")
        archive.rewrite(self.file, self.file, {**members, MODEL_RELS: rels_text})

    # ------------------------------------------------------------------ history
    def _state(self) -> _State:
        return _State(
            copy.deepcopy(self.model),
            copy.deepcopy(self.model_settings),
            copy.deepcopy(self.settings.config),
            set(self.settings.touched),
            copy.deepcopy(self.extras),
            self.revision,
        )

    def _restore(self, state: _State) -> None:
        self.model, self.model_settings = copy.deepcopy(state.model), copy.deepcopy(state.model_settings)
        self.settings.config = copy.deepcopy(state.config)
        self.settings.touched = set(state.touched)
        self.extras = copy.deepcopy(state.extras)
        self.revision = state.revision
        self._now = state
        self._points.clear()  # object ids given out since then will be given out again

    def touch(self) -> None:
        """Note that something changed. Edits of one call make one undo step."""
        self.revision = next(self._revisions)
        if self.call is None or not self._undo or self._undo[-1][0] != self.call:
            self._undo.append((self.call, self._now))
            del self._undo[:-MAX_UNDO]
        self._redo.clear()
        self._now = self._state()

    def forget_history(self) -> None:
        self._undo.clear()
        self._redo.clear()
        self._now = self._state()

    @contextmanager
    def atomic(self):
        """Make several edits one undo step, and put everything back when one of them fails."""
        state, undo, redo, call = self._now, list(self._undo), list(self._redo), self.call
        self.call = call or object()
        try:
            yield
        except BaseException:
            self._restore(state)
            self._undo, self._redo = undo, redo
            raise
        finally:
            self.call = call

    def undo(self) -> None:
        if not self._undo:
            raise ToolError("There is nothing to undo.")
        _, state = self._undo.pop()
        self._redo.append(self._now)
        self._restore(state)

    def redo(self) -> None:
        if not self._redo:
            raise ToolError("There is nothing to redo.")
        self._undo.append((None, self._now))
        self._restore(self._redo.pop())

    def history(self) -> dict[str, int]:
        return {"undo_depth": len(self._undo), "redo_depth": len(self._redo)}

    # ------------------------------------------------------------------ scene
    @property
    def resources(self) -> etree._Element:
        return self.model.find(f"{CORE}resources")

    @property
    def build(self) -> etree._Element:
        return self.model.find(f"{CORE}build")

    @property
    def plates(self) -> list[etree._Element]:
        return self.model_settings.findall("plate")

    def objects(self) -> list[Object]:
        where = {}
        for number, plate in enumerate(self.plates):
            for entry in plate.findall("model_instance"):
                oid, iid = metadata(entry, "object_id"), metadata(entry, "instance_id")
                if oid is not None and iid is not None:
                    where[oid.get("value"), int(iid.get("value"))] = number
        items: dict[str, list] = {}
        for item in self.build:
            if item.tag == f"{CORE}item":
                items.setdefault(item.get("objectid"), []).append(item)
        config = {o.get("id"): o for o in self.model_settings.findall("object")}
        result = []
        for element in self.resources.findall(f"{CORE}object"):
            oid = element.get("id")
            if oid not in items:
                continue
            settings = config.get(oid)
            if settings is None:
                settings = etree.Element("object", id=oid)
                self.model_settings.insert(0, settings)
            label = metadata(settings, "name")
            result.append(
                Object(
                    len(result),
                    oid,
                    label.get("value") if label is not None else f"object {oid}",
                    element,
                    settings,
                    [Instance(i, item, where.get((oid, i))) for i, item in enumerate(items[oid])],
                )
            )
        return result

    def object(self, index: int) -> Object:
        objects = self.objects()
        if not 0 <= index < len(objects):
            raise ToolError(f"There is no object {index}; the project has {len(objects)} (0-based).")
        return objects[index]

    def parts(self, obj: Object) -> list[Part]:
        # Parts with the same mesh share its number, so their settings are told apart by their order.
        config: dict[str, list[etree._Element]] = {}
        for entry in obj.settings.findall("part"):
            config.setdefault(entry.get("id"), []).append(entry)
        seen: Counter[str] = Counter()
        result = []
        for component in obj.element.iterfind(f"{CORE}components/{CORE}component"):
            part_id = component.get("objectid")
            known = config.setdefault(part_id, [])
            if seen[part_id] == len(known):
                settings = (
                    copy.deepcopy(known[-1])
                    if known
                    else etree.Element("part", id=part_id, subtype="normal_part")
                )
                obj.settings.append(settings)
                known.append(settings)
            settings = known[seen[part_id]]
            seen[part_id] += 1
            label = metadata(settings, "name")
            name = label.get("value") if label is not None else obj.name
            result.append(Part(part_id, name, component, settings))
        return result

    def part(self, obj: Object, index: int) -> Part:
        parts = self.parts(obj)
        if not 0 <= index < len(parts):
            raise ToolError(f"'{obj.name}' has {len(parts)} part(s); there is no {index} (0-based).")
        return parts[index]

    def mesh(self, part: Part) -> Mesh:
        member = (part.component.get(f"{PROD}path") or "").lstrip("/")
        if member not in self._meshes:
            try:
                with zipfile.ZipFile(self.file) as z:
                    self._meshes[member] = read_meshes(z.read(member))
            except KeyError as exc:
                raise ToolError(f"The mesh of '{part.name}' is missing from the project.") from exc
        if part.id not in self._meshes[member]:
            raise ToolError(f"The mesh of '{part.name}' is missing from the project.")
        return self._meshes[member][part.id]

    def _part_meshes(self, obj: Object) -> list[tuple[str, np.ndarray, Mesh]]:
        """(subtype, transform, mesh) of every part of an object."""
        return [(p.kind, p.transform, self.mesh(p)) for p in self.parts(obj)]

    def points(self, obj: Object) -> np.ndarray:
        """Vertices of the printed parts of an object, before its instances place them."""
        if obj.id not in self._points:
            clouds = [
                mesh.vertices @ t[:3] + t[3]
                for kind, t, mesh in self._part_meshes(obj)
                if kind == "normal_part"
            ]
            if not clouds or not sum(map(len, clouds)):
                raise ToolError(f"'{obj.name}' has no printable geometry.")
            self._points[obj.id] = np.vstack(clouds)
        return self._points[obj.id]

    def bounds(self, obj: Object, instance: Instance) -> np.ndarray:
        t = numbers(instance.item.get("transform"))
        placed = self.points(obj) @ t[:3] + t[3]
        return np.array([placed.min(axis=0), placed.max(axis=0)])

    def bed(self) -> tuple[np.ndarray, np.ndarray, float]:
        """Front left corner, width and depth, and height of the printable volume."""
        corners = np.array([[float(v) for v in p.split("x")] for p in self.settings.config["printable_area"]])
        low = corners.min(axis=0)
        return low, corners.max(axis=0) - low, float(self.settings.config.get("printable_height", 0))

    def plate_shift(self, plate: int) -> np.ndarray:
        """Where a plate's origin sits in project coordinates."""
        if not 0 <= plate < len(self.plates):
            raise ToolError(f"There is no plate {plate}; the project has {len(self.plates)} (0-based).")
        columns = math.ceil(math.sqrt(len(self.plates)))
        step = self.bed()[1] * PLATE_GAP
        return np.array([plate % columns * step[0], -(plate // columns) * step[1]])

    def outside_bed(self, bounds: np.ndarray, plate: int) -> bool:
        low, size, height = self.bed()
        low = low + self.plate_shift(plate)
        slack = 0.01
        return bool(
            (bounds[0, :2] < low - slack).any()
            or (bounds[1, :2] > low + size + slack).any()
            or (height and bounds[1, 2] > height + slack)
        )

    def describe(self, detail: bool = False) -> list[dict[str, Any]]:
        rows = []
        for obj in self.objects():
            row: dict[str, Any] = {"index": obj.index, "id": int(obj.id), "name": obj.name, "instances": []}
            overrides = self.object_overrides(obj)
            if overrides:
                row["overrides"] = overrides
            for inst in obj.instances:
                b = self.bounds(obj, inst)
                shift = self.plate_shift(inst.plate) if inst.plate is not None else np.zeros(2)
                entry = {
                    "index": inst.index,
                    "plate": inst.plate,
                    "printable": inst.printable,
                    "size": _round(b[1] - b[0]),
                    "position": _round([*((b[0] + b[1])[:2] / 2 - shift), b[0, 2]]),
                }
                if inst.plate is None or self.outside_bed(b, inst.plate):
                    entry["outside_bed"] = True
                row["instances"].append(entry)
            row |= self.extras.describe(obj.id)
            if self.settings.slots > 1:
                row["filament"] = filament_of(obj.settings)
            parts = self.parts(obj)
            if detail or len(parts) > 1:
                row["parts"] = []
                for n, part in enumerate(parts):
                    entry = {"index": n, "name": part.name, "type": PART_TYPES.get(part.kind, part.kind)}
                    if own := self.overrides(part.settings):
                        entry["overrides"] = own
                    if metadata(part.settings, "extruder") is not None:
                        entry["filament"] = filament_of(part.settings)
                    if detail:
                        mesh = self.mesh(part)
                        volume = abs(signed_volume(mesh) * np.linalg.det(part.transform[:3]))
                        placed = (
                            mesh.vertices @ part.transform[:3] if len(mesh.vertices) else np.zeros((1, 3))
                        )
                        entry["size"] = _round(placed.max(axis=0) - placed.min(axis=0))
                        entry["triangles"] = len(mesh.triangles)
                        entry["volume_cm3"] = round(float(volume) / 1000, 3)
                        entry["open_edges"] = open_edges(mesh)
                    row["parts"].append(entry)
            rows.append(row)
        return rows

    def object_overrides(self, obj: Object) -> dict[str, str]:
        return self.overrides(obj.settings)

    def overrides(self, element: etree._Element) -> dict[str, str]:
        """Process settings an object or a part has of its own."""
        return {
            m.get("key"): m.get("value")
            for m in element.findall("metadata")
            if self.settings.kind_of(m.get("key")) == "process"
        }

    def check_overrides(self, values: dict[str, Any]) -> dict[str, str | None]:
        clean = {}
        for key, value in values.items():
            if self.settings.kind_of(key) != "process":
                raise ToolError(f"'{key}' is not a process setting, so an object cannot override it.")
            clean[key] = None if value is None else self.settings.check(key, value)
        return clean

    def set_object_overrides(self, obj: Object, values: dict[str, Any]) -> dict[str, str | None]:
        return self.set_overrides(obj.settings, values)

    def set_overrides(self, element: etree._Element, values: dict[str, Any]) -> dict[str, str | None]:
        clean = self.check_overrides(values)
        for key, value in clean.items():
            set_metadata(element, key, value)
        self.touch()
        return clean

    # ------------------------------------------------------------------ edits
    def transform(
        self,
        obj: Object,
        instance: int = 0,
        mode: str = "relative",
        translate=None,
        position=None,
        rotate=None,
        scale=None,
        size=None,
        drop_to_bed: bool = True,
    ) -> dict[str, Any]:
        if translate is not None and position is not None:
            raise ToolError("Give translate or position, not both.")
        inst = self.instance(obj, instance)
        before = self.bounds(obj, inst)
        t = numbers(inst.item.get("transform"))
        cloud = self.points(obj)
        linear = reshape(t[:3], cloud.max(axis=0) - cloud.min(axis=0), mode, rotate, scale, size)
        cloud = cloud @ linear
        low, high = cloud.min(axis=0), cloud.max(axis=0)
        target = (before[0] + before[1]) / 2
        bottom = before[0, 2]
        if translate is not None:
            step = _vector(translate, "translate")
            target[:2] += step[:2]
            bottom += step[2]
        if position is not None:
            place = [float(v) for v in position]
            if len(place) not in (2, 3):
                raise ToolError("position must be [x, y] or [x, y, z].")
            target[:2] = np.array(place[:2]) + (self.plate_shift(inst.plate) if inst.plate is not None else 0)
            bottom = place[2] if len(place) == 3 else bottom
        if drop_to_bed:
            bottom = 0.0
        offset = np.array([*(target[:2] - (low + high)[:2] / 2), bottom - low[2]])
        inst.item.set("transform", matrix_text(np.vstack([linear, offset])))
        self.after_turn(obj, t[:3], linear)
        self.touch()
        return self.describe()[obj.index]

    def after_turn(self, obj: Object, old: np.ndarray, new: np.ndarray) -> None:
        """Drop what was made for the height and the underside an object no longer has."""
        if not np.allclose(old[:, 2], new[:, 2], atol=1e-6):
            self.extras.profiles.pop(obj.id, None)
            self.extras.ears.pop(obj.id, None)

    def instance(self, obj: Object, index: int) -> Instance:
        if not 0 <= index < len(obj.instances):
            raise ToolError(f"'{obj.name}' has {len(obj.instances)} instance(s); there is no {index}.")
        return obj.instances[index]

    def next_id(self) -> int:
        ids = [int(e.get("id")) for e in self.resources.findall(f"{CORE}object")]
        ids += [int(e.get("objectid")) for e in self.model.iter(f"{CORE}component")]
        return max(ids, default=0) + 1

    def add_to_plate(self, plate: int, object_id: str, instance: int = 0) -> None:
        taken = [
            int(m.get("value")) for m in self.model_settings.iter("metadata") if m.get("key") == "identify_id"
        ]
        entry = etree.SubElement(self.plates[plate], "model_instance")
        for key, value in (
            ("object_id", object_id),
            ("instance_id", str(instance)),
            ("identify_id", str(max(taken, default=0) + 1)),
        ):
            etree.SubElement(entry, "metadata", key=key, value=value)

    def move_to_plate(self, obj: Object, instance: int, plate: int) -> None:
        """Assign an instance to another plate, at the same place on it."""
        inst = self.instance(obj, instance)
        shift = self.plate_shift(plate)
        if inst.plate is not None:
            shift = shift - self.plate_shift(inst.plate)
            for entry in self.plates[inst.plate].findall("model_instance"):
                if (metadata(entry, "object_id").get("value"), metadata(entry, "instance_id").get("value")) == (
                    obj.id, str(instance),
                ):  # fmt: skip
                    entry.getparent().remove(entry)
        self.add_to_plate(plate, obj.id, instance)
        t = numbers(inst.item.get("transform"))
        t[3, :2] += shift
        inst.item.set("transform", matrix_text(t))
        self.touch()

    def filaments_on(self, plate: int) -> set[int]:
        """Filament slots the solid parts on a plate print with."""
        return {
            filament_of(part.settings) if metadata(part.settings, "extruder") is not None
            else filament_of(obj.settings)
            for obj in self.objects()
            if any(i.plate == plate and i.printable for i in obj.instances)
            for part in self.parts(obj)
            if part.kind in ("normal_part", "modifier_part")
        }  # fmt: skip

    def set_filament(self, indices: list[int], slot: int, part: int | None = None) -> None:
        self.settings.check_slot(slot)
        chosen = [self.object(i) for i in indices]
        if part is not None and len(chosen) != 1:
            raise ToolError("Name one object to set the filament of a part.")
        for obj in chosen:
            if part is not None:
                set_metadata(self.part(obj, part).settings, "extruder", str(slot))
                continue
            set_metadata(obj.settings, "extruder", str(slot))
            for entry in self.parts(obj):  # a part of its own filament would keep it
                set_metadata(entry.settings, "extruder", None)
        self.touch()

    def filament_added(self) -> None:
        self._filament_maps()
        self.touch()

    def filament_removed(self, slot: int, target: int) -> None:
        """Renumber what names a filament after a slot is gone; what used it takes `target`."""

        def renumber(number: int) -> int:
            number = target if number == slot else number
            return number - 1 if number > slot else number

        for obj in self.objects():
            for element in (obj.settings, *(q.settings for q in self.parts(obj))):
                for entry in element.findall("metadata"):
                    key = entry.get("key")
                    if key == "extruder" or self.settings.names_filament(key):
                        entry.set("value", str(renumber(int(entry.get("value")))))
        for rows in self.extras.ranges.values():
            for row in rows:
                for key, value in row.options.items():
                    if key == "extruder" or self.settings.names_filament(key):
                        row.options[key] = str(renumber(int(value)))
        for key, value in self.settings.config.items():
            if self.settings.names_filament(key) and isinstance(value, str):
                self.settings.config[key] = str(renumber(int(value)))
        for codes in self.extras.codes:
            for code in codes:
                code.filament = renumber(code.filament)
        for plate in self.plates:
            set_metadata(plate, "first_layer_print_sequence", None)
        self._filament_maps()
        self.touch()

    def _filament_maps(self) -> None:
        for plate in self.plates:
            if metadata(plate, "filament_maps") is not None:
                set_metadata(plate, "filament_maps", " ".join(["1"] * self.settings.slots))

    def forget_points(self, obj: Object) -> None:
        self._points.pop(obj.id, None)

    def clone(self, indices: list[int], count: int) -> list[int]:
        """Add copies as new objects at the place of the original; returns their indices."""
        if not 1 <= count <= MAX_COPIES:
            raise ToolError(f"count must be between 1 and {MAX_COPIES}.")
        added = []
        for obj in [self.object(i) for i in indices]:
            first = obj.instances[0]
            for n in range(count):
                new_id = str(self.next_id())
                element = copy.deepcopy(obj.element)
                element.set("id", new_id)
                for node in (element, *element.iter(f"{CORE}component")):
                    if node.get(f"{PROD}UUID"):
                        node.set(f"{PROD}UUID", str(uuid.uuid4()))
                self.resources.append(element)
                item = copy.deepcopy(first.item)
                item.set("objectid", new_id)
                if item.get(f"{PROD}UUID"):
                    item.set(f"{PROD}UUID", str(uuid.uuid4()))
                self.build.append(item)
                settings = copy.deepcopy(obj.settings)
                settings.set("id", new_id)
                label = metadata(settings, "name")
                if label is not None:
                    label.set("value", f"{obj.name} ({n + 2})")
                self.model_settings.insert(len(self.model_settings.findall("object")), settings)
                if first.plate is not None:
                    self.add_to_plate(first.plate, new_id)
                self.extras.copy_object(obj.id, new_id)
                added.append(new_id)
        self.touch()
        return [o.index for o in self.objects() if o.id in added]

    def delete(self, indices: list[int]) -> list[str]:
        doomed = [self.object(i) for i in sorted(set(indices))]
        ids = {o.id for o in doomed}
        for obj in doomed:
            self.resources.remove(obj.element)
            obj.settings.getparent().remove(obj.settings)
            for inst in obj.instances:
                self.build.remove(inst.item)
            self._points.pop(obj.id, None)
            self.extras.drop_object(obj.id)
        for entry in list(self.model_settings.iter("model_instance")):
            if metadata(entry, "object_id").get("value") in ids:
                entry.getparent().remove(entry)
        for entry in list(self.model_settings.iter("assemble_item")):
            if entry.get("object_id") in ids:
                entry.getparent().remove(entry)
        self.touch()
        return [o.name for o in doomed]

    def reorder(self, order: list[int]) -> None:
        """Put the objects in another order, which is the one they print in one by one."""
        objects = self.objects()
        if sorted(order) != list(range(len(objects))):
            raise ToolError(f"order must name each of the {len(objects)} objects once (0-based).")
        chosen = [objects[i] for i in order]
        ranks = {obj.id: n for n, obj in enumerate(chosen)}
        for obj in chosen:
            self.resources.append(obj.element)
            for inst in obj.instances:
                self.build.append(inst.item)
        for n, obj in enumerate(chosen):
            self.model_settings.insert(n, obj.settings)
        for plate in self.plates:
            entries = plate.findall("model_instance")
            entries.sort(key=lambda e: ranks.get(metadata(e, "object_id").get("value"), len(ranks)))
            for entry in entries:
                plate.append(entry)
        self.touch()

    def set_printable(self, indices: list[int], printable: bool) -> None:
        for obj in [self.object(i) for i in indices]:
            for inst in obj.instances:
                inst.item.set("printable", "1" if printable else "0")
        self.touch()

    def arrange(self, plate: int, spacing: float, rotate: bool) -> int:
        """Pack a plate's instances in rows by their bounding boxes, centred on the bed."""
        if not 0 <= spacing <= 100:
            raise ToolError("spacing must be between 0 and 100 mm.")
        low, size, _ = self.bed()
        corner = low + self.plate_shift(plate)
        boxes = []
        for obj in self.objects():
            for inst in obj.instances:
                if inst.plate == plate and inst.printable:
                    b = self.bounds(obj, inst)
                    boxes.append((inst, b, b[1, :2] - b[0, :2]))
        if not boxes:
            raise ToolError(f"Plate {plate} has no printable objects.")

        def pack(gap: float) -> list | None:
            for margin in (5.0, 1.0, 0.0):
                for turn in (False, True) if rotate else (False,):
                    if layout := _pack([b[2] for b in boxes], size - 2 * margin, gap, turn):
                        return layout
            return None

        layout = pack(spacing)
        if layout is None:
            # The slicer's own arrange leaves about 2 mm, so do not suggest less than that.
            closer = next((gap for gap in (5, 4, 3, 2) if gap < spacing and pack(gap)), None)
            hint = f"They fit with spacing {closer}." if closer else "Remove some or scale them."
            raise ToolError(
                f"The {len(boxes)} objects do not fit on plate {plate} with {spacing:g} mm between them. "
                f"Nothing was moved. {hint}"
            )
        used = np.max([np.array(p) + s for p, s, _ in layout], axis=0)
        start = corner + (size - used) / 2
        for (inst, b, _), (place, footprint, turned) in zip(boxes, layout, strict=True):
            t = numbers(inst.item.get("transform"))
            centre = (b[0] + b[1]) / 2
            if turned:
                quarter = np.round(rotation([0, 0, 90]))
                t[:3] = t[:3] @ quarter
                t[3] = (t[3] - centre) @ quarter + centre
            t[3, :2] += start + np.array(place) + np.array(footprint) / 2 - centre[:2]
            inst.item.set("transform", matrix_text(t))
        self.touch()
        return len(boxes)

    def orientations(self) -> dict[tuple[int, int], np.ndarray]:
        """Linear part of every (object, instance) as its first part is placed, without reading meshes."""
        result = {}
        for obj in self.objects():
            component = obj.element.find(f"{CORE}components/{CORE}component")
            first = numbers(component.get("transform"))[:3]
            for inst in obj.instances:
                result[obj.index, inst.index] = first @ numbers(inst.item.get("transform"))[:3]
        return result

    def apply_orientations(self, wanted: dict[tuple[int, int], np.ndarray], indices: list[int]) -> list[int]:
        """Turn objects so that their first part is placed as `wanted` says, keeping their XY centre."""
        current = self.orientations()
        turned = []
        for obj in [self.object(i) for i in indices]:
            for inst in obj.instances:
                key = (obj.index, inst.index)
                turn = np.linalg.inv(current[key]) @ wanted[key]
                if np.allclose(turn, np.eye(3), atol=1e-6):
                    continue
                centre = self.bounds(obj, inst).mean(axis=0)
                old = numbers(inst.item.get("transform"))[:3]
                linear = old @ turn
                self.after_turn(obj, old, linear)
                cloud = self.points(obj) @ linear
                low, high = cloud.min(axis=0), cloud.max(axis=0)
                offset = [*(centre[:2] - (low + high)[:2] / 2), -low[2]]
                inst.item.set("transform", matrix_text(np.vstack([linear, offset])))
                turned.append(obj.index)
        if turned:
            self.touch()
        return sorted(set(turned))

    def unturn(self) -> bool:
        """Undo the turns about Z the slicer gives models it arranges. Returns whether there were any."""
        turned = False
        for obj in self.objects():
            for inst in obj.instances:
                t = numbers(inst.item.get("transform"))
                if np.allclose(t[:3], np.eye(3), atol=1e-9):
                    continue
                if np.allclose(t[:3] @ t[:3].T, np.eye(3), atol=1e-6) and abs(t[2, 2] - 1) < 1e-6:
                    centre = self.bounds(obj, inst).mean(axis=0)
                    cloud = self.points(obj)
                    middle = (cloud.min(axis=0) + cloud.max(axis=0)) / 2
                    t = np.vstack([np.eye(3), [*(centre[:2] - middle[:2]), t[3, 2]]])
                    inst.item.set("transform", matrix_text(t))
                    turned = True
        self.forget_history()  # only a project just made by an import comes here
        return turned

    def recentre(self, shift: np.ndarray) -> None:
        for item in self.build.iter(f"{CORE}item"):
            t = numbers(item.get("transform"))
            t[3, :2] += shift
            item.set("transform", matrix_text(t))

    def merge(self, other: Project, plate: int) -> list[int]:
        """Add another project's objects to a plate; returns their indices."""
        self.plate_shift(plate)  # refuses an unknown plate
        base = self.next_id()
        new_members, added, renamed = {}, [], {}
        with zipfile.ZipFile(other.file) as z:
            for obj in other.objects():
                element, settings = copy.deepcopy(obj.element), copy.deepcopy(obj.settings)
                element.set("id", str(int(obj.id) + base))
                settings.set("id", str(int(obj.id) + base))
                for component in element.iter(f"{CORE}component"):
                    member = component.get(f"{PROD}path").lstrip("/")
                    if member not in renamed:
                        renamed[member] = (
                            f"3D/Objects/import_{uuid.uuid4().hex[:8]}_{posixpath.basename(member)}"
                        )
                        new_members[renamed[member]] = re.sub(
                            rb'(<object\b[^>]*?\bid=")(\d+)"',
                            lambda m: m[1] + str(int(m[2]) + base).encode() + b'"',
                            z.read(member),
                        )
                    component.set(f"{PROD}path", "/" + renamed[member])
                    component.set("objectid", str(int(component.get("objectid")) + base))
                for entry in settings.iter("metadata"):
                    if entry.get("key") == "extruder" and int(entry.get("value")) > self.settings.slots:
                        entry.set("value", "1")  # that filament slot does not exist here
                for part in settings.findall("part"):
                    part.set("id", str(int(part.get("id")) + base))
                for node in (element, *element.iter(f"{CORE}component")):
                    if node.get(f"{PROD}UUID"):
                        node.set(f"{PROD}UUID", str(uuid.uuid4()))
                self.resources.append(element)
                self.model_settings.insert(len(self.model_settings.findall("object")), settings)
                item = copy.deepcopy(obj.instances[0].item)
                item.set("objectid", element.get("id"))
                if item.get(f"{PROD}UUID"):
                    item.set(f"{PROD}UUID", str(uuid.uuid4()))
                t = numbers(item.get("transform"))
                t[3, :2] += self.plate_shift(plate)
                item.set("transform", matrix_text(t))
                self.build.append(item)
                self.add_to_plate(plate, element.get("id"))
                self.extras.copy_object(obj.id, element.get("id"), other.extras)
                added.append(element.get("id"))
        self.add_members(new_members)
        self.touch()
        return [o.index for o in self.objects() if o.id in added]

    def placed_meshes(self, obj: Object, plate: int | None = None) -> list[Mesh]:
        """Printed parts of an object's instances, on one plate or all, in plate coordinates."""
        meshes = []
        for inst in obj.instances:
            if plate is not None and inst.plate != plate:
                continue
            t = numbers(inst.item.get("transform"))
            if inst.plate is not None:
                t[3, :2] -= self.plate_shift(inst.plate)
            for kind, part, mesh in self._part_meshes(obj):
                if kind != "normal_part":
                    continue
                linear = part[:3] @ t[:3]
                triangles = mesh.triangles[:, ::-1] if np.linalg.det(linear) < 0 else mesh.triangles
                meshes.append(Mesh((mesh.vertices @ part[:3] + part[3]) @ t[:3] + t[3], triangles))
        return meshes


def reshape(linear: np.ndarray, extent: np.ndarray, mode: str, rotate, scale, size) -> np.ndarray:
    """The linear part of a placement after a turn and a resize. extent is the size of what it places, in mm
    along its own axes; scale and size go along those axes, rotate about the axes of what holds it."""
    if mode not in ("relative", "absolute"):
        raise ToolError('mode must be "relative" or "absolute"')
    if scale is not None and size is not None:
        raise ToolError("Give scale or size, not both.")
    factors = np.linalg.norm(linear, axis=1)
    frame = linear / factors[:, None]  # rows are its own axes; keeps any mirroring
    if scale is not None:
        wanted = np.array([scale] * 3 if isinstance(scale, (int, float)) else scale, dtype=float)
        if wanted.shape != (3,) or not np.isfinite(wanted).all() or (wanted <= 0).any():
            raise ToolError("scale must be a positive factor or three of them.")
        factors = wanted if mode == "absolute" else factors * wanted
    if size is not None:
        factors = _factors_for_size(extent, factors, size)
    if rotate is not None:
        turn = rotation(_vector(rotate, "rotate"))
        if mode == "absolute":
            frame = np.diag([np.sign(np.linalg.det(frame)), 1, 1]) @ turn
        else:
            frame = frame @ turn
    return np.diag(factors) @ frame


def _factors_for_size(own: np.ndarray, factors: np.ndarray, size) -> np.ndarray:
    if len(size) != 3 or all(s is None for s in size):
        raise ToolError("size must be [x, y, z] in mm, with null for an axis to keep.")
    if any(s is not None and not s > 0 for s in size):
        raise ToolError("size must be positive.")
    if any(s is not None and not own[i] > 0 for i, s in enumerate(size)):
        raise ToolError("It is flat along an axis given in size.")
    wanted = [None if s is None else s / own[i] for i, s in enumerate(size)]
    given = [i for i, w in enumerate(wanted) if w is not None]
    if len(given) == 1:  # keep the proportions
        return factors * (wanted[given[0]] / factors[given[0]])
    return np.array([factors[i] if w is None else w for i, w in enumerate(wanted)])


def _vector(values, name: str) -> np.ndarray:
    vector = np.array(values, dtype=float)
    if vector.shape != (3,) or not np.isfinite(vector).all():
        raise ToolError(f"{name} must be [x, y, z].")
    return vector


def _round(values) -> list[float]:
    return [round(float(v), 3) + 0.0 for v in values]


def signed_volume(mesh: Mesh) -> float:
    a, b, c = (mesh.vertices[mesh.triangles[:, i]] for i in range(3))
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6)


def _pack(sizes: list[np.ndarray], bed: np.ndarray, gap: float, turn: bool):
    """Shelf packing, deepest first. Returns (corner, footprint, turned) per box, or None if they don't fit."""
    boxes = []
    for i, (w, d) in enumerate(sizes):
        turned = turn and d > w  # lay the long side along X, which makes the shelves shallower
        boxes.append((i, (d, w) if turned else (w, d), turned))
    boxes.sort(key=lambda b: -b[1][1])
    result: list = [None] * len(boxes)
    x = y = shelf = 0.0
    for i, (w, d), turned in boxes:
        if x and x + w > bed[0] + 1e-6:
            x, y, shelf = 0.0, y + shelf + gap, 0.0
        if x + w > bed[0] + 1e-6 or y + d > bed[1] + 1e-6:
            return None
        result[i] = ((x, y), np.array([w, d]), turned)
        x += w + gap
        shelf = max(shelf, d)
    return result
