"""An open 3MF project: its scene, its plates and the file it is written back to.

The user's file is copied into a working folder on open and never touched again. Edits change three small
members in memory (model, model settings, project settings); meshes stay in the working copy.

Transforms follow the 3MF convention: points are row vectors, so p' = p @ linear + offset."""

from __future__ import annotations

import copy
import json
import math
import posixpath
import re
import shutil
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from lxml import etree

from . import archive
from .errors import ToolError
from .mesh import Mesh, read_meshes
from .settings import Settings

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


def _numbers(text: str | None) -> np.ndarray:
    return np.array([float(v) for v in (text or "1 0 0 0 1 0 0 0 1 0 0 0").split()]).reshape(4, 3)


def _text(matrix: np.ndarray) -> str:
    return " ".join(f"{v + 0.0:.9g}" for v in matrix.ravel())


def rotation(degrees: list[float]) -> np.ndarray:
    """Rotation about X, then Y, then Z, for row vectors."""
    x, y, z = np.radians(degrees)
    rx = np.array([[1, 0, 0], [0, math.cos(x), math.sin(x)], [0, -math.sin(x), math.cos(x)]])
    ry = np.array([[math.cos(y), 0, -math.sin(y)], [0, 1, 0], [math.sin(y), 0, math.cos(y)]])
    rz = np.array([[math.cos(z), math.sin(z), 0], [-math.sin(z), math.cos(z), 0], [0, 0, 1]])
    return rx @ ry @ rz


def _metadata(element: etree._Element, key: str) -> etree._Element | None:
    return next((m for m in element.findall("metadata") if m.get("key") == key), None)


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
        except (KeyError, ValueError, etree.XMLSyntaxError, zipfile.BadZipFile) as exc:
            raise ToolError(f"{source.name} cannot be read as a slicer project: {exc}") from exc
        self.revision = 0
        self._meshes: dict[str, dict[str, Mesh]] = {}
        self._points: dict[str, np.ndarray] = {}

    # ------------------------------------------------------------------ file
    def write(self, target: Path) -> None:
        dump = {"xml_declaration": True, "encoding": "UTF-8"}
        archive.rewrite(
            self.file,
            target,
            {
                MODEL: etree.tostring(self.model, **dump),
                MODEL_SETTINGS: etree.tostring(self.model_settings, **dump),
                PROJECT_SETTINGS: json.dumps(self.settings.config, indent=4, ensure_ascii=False).encode(),
            },
            lambda name: bool(_SLICE_OUTPUT.match(name)),
        )

    def touch(self) -> None:
        self.revision += 1

    def restore_scene(self, model: etree._Element, model_settings: etree._Element, revision: int) -> None:
        self.model, self.model_settings, self.revision = model, model_settings, revision
        self._points.clear()  # ids given out since then will be given out again

    # ------------------------------------------------------------------ scene
    @property
    def _resources(self) -> etree._Element:
        return self.model.find(f"{CORE}resources")

    @property
    def _build(self) -> etree._Element:
        return self.model.find(f"{CORE}build")

    @property
    def plates(self) -> list[etree._Element]:
        return self.model_settings.findall("plate")

    def objects(self) -> list[Object]:
        where = {}
        for number, plate in enumerate(self.plates):
            for entry in plate.findall("model_instance"):
                oid, iid = _metadata(entry, "object_id"), _metadata(entry, "instance_id")
                if oid is not None and iid is not None:
                    where[oid.get("value"), int(iid.get("value"))] = number
        items: dict[str, list] = {}
        for item in self._build:
            if item.tag == f"{CORE}item":
                items.setdefault(item.get("objectid"), []).append(item)
        config = {o.get("id"): o for o in self.model_settings.findall("object")}
        result = []
        for element in self._resources.findall(f"{CORE}object"):
            oid = element.get("id")
            if oid not in items:
                continue
            settings = config.get(oid)
            if settings is None:
                settings = etree.Element("object", id=oid)
                self.model_settings.insert(0, settings)
            label = _metadata(settings, "name")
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

    def _part_meshes(self, obj: Object) -> list[tuple[str, np.ndarray, Mesh]]:
        """(subtype, transform, mesh) of every part of an object."""
        kinds = {p.get("id"): p.get("subtype", "normal_part") for p in obj.settings.findall("part")}
        parts = []
        for component in obj.element.iterfind(f"{CORE}components/{CORE}component"):
            member = (component.get(f"{PROD}path") or "").lstrip("/")
            if member not in self._meshes:
                try:
                    with zipfile.ZipFile(self.file) as z:
                        self._meshes[member] = read_meshes(z.read(member))
                except KeyError as exc:
                    raise ToolError(f"The mesh of '{obj.name}' is missing from the project.") from exc
            part = component.get("objectid")
            if part not in self._meshes[member]:
                raise ToolError(f"The mesh of '{obj.name}' is missing from the project.")
            parts.append(
                (
                    kinds.get(part, "normal_part"),
                    _numbers(component.get("transform")),
                    self._meshes[member][part],
                )
            )
        return parts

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
        t = _numbers(instance.item.get("transform"))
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
                if inst.plate is not None and self.outside_bed(b, inst.plate):
                    entry["outside_bed"] = True
                row["instances"].append(entry)
            if detail:
                parts = self._part_meshes(obj)
                row["parts"] = [
                    {
                        "type": kind,
                        "triangles": len(mesh.triangles),
                        "volume_cm3": round(abs(_volume(mesh) * np.linalg.det(t[:3])) / 1000, 3),
                    }
                    for kind, t, mesh in parts
                ]
            rows.append(row)
        return rows

    def object_overrides(self, obj: Object) -> dict[str, str]:
        return {
            m.get("key"): m.get("value")
            for m in obj.settings.findall("metadata")
            if self.settings.kind_of(m.get("key")) == "process"
        }

    def set_object_overrides(self, obj: Object, values: dict[str, Any]) -> dict[str, str | None]:
        clean = {}
        for key, value in values.items():
            if self.settings.kind_of(key) != "process":
                raise ToolError(f"'{key}' is not a process setting, so an object cannot override it.")
            clean[key] = None if value is None else self.settings.check(key, value)
        for key, value in clean.items():
            entry = _metadata(obj.settings, key)
            if value is None:
                if entry is not None:
                    obj.settings.remove(entry)
            elif entry is not None:
                entry.set("value", value)
            else:
                position = len(obj.settings.findall("metadata"))
                obj.settings.insert(position, etree.Element("metadata", key=key, value=value))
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
        if mode not in ("relative", "absolute"):
            raise ToolError('mode must be "relative" or "absolute"')
        if translate is not None and position is not None:
            raise ToolError("Give translate or position, not both.")
        if scale is not None and size is not None:
            raise ToolError("Give scale or size, not both.")
        inst = self._instance(obj, instance)
        before = self.bounds(obj, inst)
        t = _numbers(inst.item.get("transform"))
        linear = t[:3]
        factors = np.linalg.norm(linear, axis=1)
        frame = linear / factors[:, None]  # rows are the object's own axes; keeps any mirroring
        if scale is not None:
            wanted = np.array([scale] * 3 if isinstance(scale, (int, float)) else scale, dtype=float)
            if wanted.shape != (3,) or not np.isfinite(wanted).all() or (wanted <= 0).any():
                raise ToolError("scale must be a positive factor or three of them.")
            factors = wanted if mode == "absolute" else factors * wanted
        if size is not None:
            factors = self._factors_for_size(obj, factors, size)
        if rotate is not None:
            turn = rotation(_vector(rotate, "rotate"))
            if mode == "absolute":
                mirror = np.diag([np.sign(np.linalg.det(frame)), 1, 1])
                frame = mirror @ turn
            else:
                frame = frame @ turn
        linear = np.diag(factors) @ frame
        cloud = self.points(obj) @ linear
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
        inst.item.set("transform", _text(np.vstack([linear, offset])))
        self.touch()
        return self.describe()[obj.index]

    def _factors_for_size(self, obj: Object, factors: np.ndarray, size) -> np.ndarray:
        cloud = self.points(obj)
        own = cloud.max(axis=0) - cloud.min(axis=0)
        if len(size) != 3 or all(s is None for s in size):
            raise ToolError("size must be [x, y, z] in mm, with null for an axis to keep.")
        if any(s is not None and not s > 0 for s in size):
            raise ToolError("size must be positive.")
        wanted = [None if s is None else s / own[i] for i, s in enumerate(size)]
        given = [i for i, w in enumerate(wanted) if w is not None]
        if len(given) == 1:  # keep the proportions
            return factors * (wanted[given[0]] / factors[given[0]])
        return np.array([factors[i] if w is None else w for i, w in enumerate(wanted)])

    def _instance(self, obj: Object, index: int) -> Instance:
        if not 0 <= index < len(obj.instances):
            raise ToolError(f"'{obj.name}' has {len(obj.instances)} instance(s); there is no {index}.")
        return obj.instances[index]

    def _next_id(self) -> int:
        ids = [int(e.get("id")) for e in self._resources.findall(f"{CORE}object")]
        ids += [int(e.get("objectid")) for e in self.model.iter(f"{CORE}component")]
        return max(ids, default=0) + 1

    def _add_to_plate(self, plate: int, object_id: str) -> None:
        taken = [
            int(m.get("value")) for m in self.model_settings.iter("metadata") if m.get("key") == "identify_id"
        ]
        entry = etree.SubElement(self.plates[plate], "model_instance")
        for key, value in (
            ("object_id", object_id),
            ("instance_id", "0"),
            ("identify_id", str(max(taken, default=0) + 1)),
        ):
            etree.SubElement(entry, "metadata", key=key, value=value)

    def clone(self, indices: list[int], count: int) -> list[int]:
        """Add copies as new objects at the place of the original; returns their indices."""
        if not 1 <= count <= MAX_COPIES:
            raise ToolError(f"count must be between 1 and {MAX_COPIES}.")
        added = []
        for obj in [self.object(i) for i in indices]:
            first = obj.instances[0]
            for n in range(count):
                new_id = str(self._next_id())
                element = copy.deepcopy(obj.element)
                element.set("id", new_id)
                for node in (element, *element.iter(f"{CORE}component")):
                    if node.get(f"{PROD}UUID"):
                        node.set(f"{PROD}UUID", str(uuid.uuid4()))
                self._resources.append(element)
                item = copy.deepcopy(first.item)
                item.set("objectid", new_id)
                if item.get(f"{PROD}UUID"):
                    item.set(f"{PROD}UUID", str(uuid.uuid4()))
                self._build.append(item)
                settings = copy.deepcopy(obj.settings)
                settings.set("id", new_id)
                label = _metadata(settings, "name")
                if label is not None:
                    label.set("value", f"{obj.name} ({n + 2})")
                self.model_settings.insert(len(self.model_settings.findall("object")), settings)
                if first.plate is not None:
                    self._add_to_plate(first.plate, new_id)
                added.append(new_id)
        self.touch()
        return [o.index for o in self.objects() if o.id in added]

    def delete(self, indices: list[int]) -> list[str]:
        doomed = [self.object(i) for i in sorted(set(indices))]
        ids = {o.id for o in doomed}
        for obj in doomed:
            self._resources.remove(obj.element)
            obj.settings.getparent().remove(obj.settings)
            for inst in obj.instances:
                self._build.remove(inst.item)
            self._points.pop(obj.id, None)
        for entry in list(self.model_settings.iter("model_instance")):
            if _metadata(entry, "object_id").get("value") in ids:
                entry.getparent().remove(entry)
        for entry in list(self.model_settings.iter("assemble_item")):
            if entry.get("object_id") in ids:
                entry.getparent().remove(entry)
        self.touch()
        return [o.name for o in doomed]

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
            t = _numbers(inst.item.get("transform"))
            centre = (b[0] + b[1]) / 2
            if turned:
                quarter = np.round(rotation([0, 0, 90]))
                t[:3] = t[:3] @ quarter
                t[3] = (t[3] - centre) @ quarter + centre
            t[3, :2] += start + np.array(place) + np.array(footprint) / 2 - centre[:2]
            inst.item.set("transform", _text(t))
        self.touch()
        return len(boxes)

    def orientations(self) -> dict[tuple[int, int], np.ndarray]:
        """Linear part of every (object, instance) as its first part is placed, without reading meshes."""
        result = {}
        for obj in self.objects():
            component = obj.element.find(f"{CORE}components/{CORE}component")
            first = _numbers(component.get("transform"))[:3]
            for inst in obj.instances:
                result[obj.index, inst.index] = first @ _numbers(inst.item.get("transform"))[:3]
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
                linear = _numbers(inst.item.get("transform"))[:3] @ turn
                cloud = self.points(obj) @ linear
                low, high = cloud.min(axis=0), cloud.max(axis=0)
                offset = [*(centre[:2] - (low + high)[:2] / 2), -low[2]]
                inst.item.set("transform", _text(np.vstack([linear, offset])))
                turned.append(obj.index)
        if turned:
            self.touch()
        return sorted(set(turned))

    def recentre(self, shift: np.ndarray) -> None:
        for item in self._build.iter(f"{CORE}item"):
            t = _numbers(item.get("transform"))
            t[3, :2] += shift
            item.set("transform", _text(t))

    def merge(self, other: Project, plate: int) -> list[int]:
        """Add another project's objects to a plate; returns their indices."""
        self.plate_shift(plate)  # refuses an unknown plate
        base = self._next_id()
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
                self._resources.append(element)
                self.model_settings.insert(len(self.model_settings.findall("object")), settings)
                item = copy.deepcopy(obj.instances[0].item)
                item.set("objectid", element.get("id"))
                if item.get(f"{PROD}UUID"):
                    item.set(f"{PROD}UUID", str(uuid.uuid4()))
                t = _numbers(item.get("transform"))
                t[3, :2] += self.plate_shift(plate)
                item.set("transform", _text(t))
                self._build.append(item)
                self._add_to_plate(plate, element.get("id"))
                added.append(element.get("id"))
        with zipfile.ZipFile(self.file) as z:
            rels = etree.fromstring(z.read(MODEL_RELS), _PARSER)
        space = rels.nsmap[None]
        for member in new_members:
            etree.SubElement(
                rels,
                f"{{{space}}}Relationship",
                Target="/" + member,
                Id="rel-" + uuid.uuid4().hex[:8],
                Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel",
            )
        new_members[MODEL_RELS] = etree.tostring(rels, xml_declaration=True, encoding="UTF-8")
        archive.rewrite(self.file, self.file, new_members)
        self.touch()
        return [o.index for o in self.objects() if o.id in added]

    def placed_meshes(self, obj: Object) -> list[Mesh]:
        """Printed parts of every instance of an object, in plate coordinates."""
        meshes = []
        for inst in obj.instances:
            t = _numbers(inst.item.get("transform"))
            if inst.plate is not None:
                t[3, :2] -= self.plate_shift(inst.plate)
            for kind, part, mesh in self._part_meshes(obj):
                if kind != "normal_part":
                    continue
                linear = part[:3] @ t[:3]
                triangles = mesh.triangles[:, ::-1] if np.linalg.det(linear) < 0 else mesh.triangles
                meshes.append(Mesh((mesh.vertices @ part[:3] + part[3]) @ t[:3] + t[3], triangles))
        return meshes


def _vector(values, name: str) -> np.ndarray:
    vector = np.array(values, dtype=float)
    if vector.shape != (3,) or not np.isfinite(vector).all():
        raise ToolError(f"{name} must be [x, y, z].")
    return vector


def _round(values) -> list[float]:
    return [round(float(v), 3) + 0.0 for v in values]


def _volume(mesh: Mesh) -> float:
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
