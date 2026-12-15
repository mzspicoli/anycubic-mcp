"""Edits that make, join or take apart the objects, parts and plates of a project."""

from __future__ import annotations

import copy
import itertools
import math
import uuid
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import numpy as np
from lxml import etree

from . import solids
from .errors import ToolError
from .mesh import Mesh, model_xml, primitive, shells
from .project import (
    CORE,
    PART_TYPES,
    PROD,
    Instance,
    Object,
    Part,
    Project,
    filament_of,
    matrix_text,
    metadata,
    numbers,
    reshape,
    set_metadata,
    signed_volume,
)
from .sidecars import Code, Range

SUBTYPES = {name: subtype for subtype, name in PART_TYPES.items()}
MAX_PLATES = 36
# Files with pictures of a plate, which say nothing about a new one.
_PICTURES = ("thumbnail_file", "thumbnail_no_light_file", "top_file", "pick_file", "pattern_file")
BED_TYPES = ("Cool Plate", "High Temp Plate", "Textured PEI Plate")
# Setting of a plate -> the key its metadata has in the project file.
PLATE_KEYS = {
    "curr_bed_type": "bed_type",
    "print_sequence": "print_sequence",
    "spiral_mode": "spiral_mode",
    "first_layer_print_sequence": "first_layer_print_sequence",
}


# ---------------------------------------------------------------------- objects and parts
@dataclass
class Piece:
    """A part to make: like `like`, with another mesh (or the same one), and maybe placed elsewhere."""

    like: Part | None
    mesh: Mesh | None = None
    name: str | None = None
    transform: np.ndarray | None = None
    kind: str | None = None


class Builder:
    """Collects the meshes of one edit, since every write to the working copy rewrites the whole file."""

    def __init__(self, project: Project):
        self.project = project
        self.members: dict[str, bytes] = {}
        self._last_id = project.next_id() - 1

    def new_id(self) -> str:
        self._last_id += 1
        return str(self._last_id)

    def finish(self) -> None:
        if self.members:
            self.project.add_members(self.members)

    def add_part(self, element: etree._Element, settings: etree._Element, piece: Piece) -> None:
        components = element.find(f"{CORE}components")
        if components is None:
            components = etree.SubElement(element, f"{CORE}components")
        if piece.like is not None:
            component, config = copy.deepcopy(piece.like.component), copy.deepcopy(piece.like.settings)
            component.tail = None
        else:
            component = etree.Element(f"{CORE}component", transform="1 0 0 0 1 0 0 0 1 0 0 0")
            config = etree.Element("part", subtype="normal_part")
            set_metadata(config, "matrix", "1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1")
        if piece.mesh is not None:
            part_id = self.new_id()
            member = f"3D/Objects/part_{uuid.uuid4().hex[:8]}.model"
            self.members[member] = model_xml(part_id, piece.mesh)
            component.set(f"{PROD}path", "/" + member)
            component.set("objectid", part_id)
            config.set("id", part_id)
            for entry in list(config):  # they describe the mesh this one replaces
                if entry.tag == "mesh_stat" or entry.get("key", "").startswith("source_"):
                    config.remove(entry)
        component.set(f"{PROD}UUID", str(uuid.uuid4()))
        if piece.transform is not None:
            component.set("transform", matrix_text(piece.transform))
        if piece.name is not None:
            set_metadata(config, "name", piece.name)
        if piece.kind is not None:
            config.set("subtype", piece.kind)
        components.append(component)
        settings.append(config)

    def add_object(
        self, name: str, pieces: list[Piece], places: list[tuple[np.ndarray, int | None, bool]], like=None
    ) -> str:
        """Add an object at the end. places: transform, plate and printable of each instance."""
        p, new_id = self.project, self.new_id()
        element = etree.SubElement(p.resources, f"{CORE}object", id=new_id, type="model")
        element.set(f"{PROD}UUID", str(uuid.uuid4()))
        settings = etree.Element("object", id=new_id)
        for entry in like.settings.findall("metadata") if like is not None else []:
            settings.append(copy.deepcopy(entry))
        set_metadata(settings, "name", name)
        if metadata(settings, "extruder") is None:
            set_metadata(settings, "extruder", "1")
        for piece in pieces:
            self.add_part(element, settings, piece)
        p.model_settings.insert(len(p.model_settings.findall("object")), settings)
        for number, (transform, plate, printable) in enumerate(places):
            item = etree.SubElement(p.build, f"{CORE}item", objectid=new_id)
            item.set(f"{PROD}UUID", str(uuid.uuid4()))
            item.set("transform", matrix_text(transform))
            item.set("printable", "1" if printable else "0")
            if plate is not None:
                p.add_to_plate(plate, new_id, number)
        return new_id


def _places(obj: Object) -> list[tuple[np.ndarray, int | None, bool]]:
    return [(numbers(i.item.get("transform")), i.plate, i.printable) for i in obj.instances]


def _by_id(p: Project, ids: list[str]) -> list[Object]:
    return [o for o in p.objects() if o.id in ids]


def rests(p: Project, obj: Object) -> bool:
    return all(abs(p.bounds(obj, i)[0, 2]) < 1e-3 for i in obj.instances)


@contextmanager
def kept_on_bed(p: Project, obj: Object):
    """Put an object that stood on the bed back on it after its solid parts changed."""
    stood = rests(p, obj)
    yield
    p.forget_points(obj)
    if stood:
        drop(p, obj)


def drop(p: Project, obj: Object) -> None:
    for inst in obj.instances:
        t = numbers(inst.item.get("transform"))
        t[3, 2] -= p.bounds(obj, inst)[0, 2]
        inst.item.set("transform", matrix_text(t))


def check_name(name: str) -> str:
    if not name.strip() or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name):
        raise ToolError('A name cannot be empty or hold any of < > : " / \\ | ? * or line breaks.')
    return name


def rename(p: Project, obj: Object, name: str, part: int | None) -> None:
    set_metadata(p.part(obj, part).settings if part is not None else obj.settings, "name", check_name(name))
    p.touch()


def mirror(p: Project, indices: list[int], axis: str) -> None:
    flip = np.diag([-1.0 if a == axis else 1.0 for a in "xyz"])
    for obj in [p.object(i) for i in indices]:
        for inst in obj.instances:
            before = p.bounds(obj, inst)
            t = numbers(inst.item.get("transform"))
            centre = (before[0] + before[1]) / 2
            new = np.vstack([t[:3] @ flip, (t[3] - centre) @ flip + centre])
            inst.item.set("transform", matrix_text(new))
            p.after_turn(obj, t[:3], new[:3])
    p.touch()


def add_primitive(p: Project, shape: str, size, name: str | None, plate: int, position) -> int:
    mesh = primitive(shape, size)
    low, bed, _ = p.bed()
    place = low + bed / 2
    if position is not None:
        if len(position) not in (2, 3):
            raise ToolError("position must be [x, y] or [x, y, z].")
        place = np.array(position[:2], dtype=float)
    bottom = float(position[2]) if position is not None and len(position) == 3 else 0.0
    offset = [*(place + p.plate_shift(plate)), bottom - mesh.vertices[:, 2].min()]
    label = check_name(name) if name is not None else shape.capitalize()
    builder = Builder(p)
    new_id = builder.add_object(
        label, [Piece(None, mesh, label)], [(np.vstack([np.eye(3), offset]), plate, True)]
    )
    builder.finish()
    p.touch()
    return _by_id(p, [new_id])[0].index


def _pieces_of(mesh: Mesh) -> list[Mesh]:
    """Pieces that can stand alone: an inner surface, which bounds a hollow, stays with the piece around it."""
    solid, hollow = [], []
    for piece in shells(mesh):
        (solid if signed_volume(piece) >= 0 else hollow).append(piece)
    if not solid:
        return [mesh]
    extra: list[list[Mesh]] = [[] for _ in solid]
    boxes = [(m.vertices.min(axis=0), m.vertices.max(axis=0)) for m in solid]
    for piece in hollow:
        low, high = piece.vertices.min(axis=0), piece.vertices.max(axis=0)
        around = [
            (float(np.prod(b - a)), i)
            for i, (a, b) in enumerate(boxes)
            if (a <= low + 1e-6).all() and (b >= high - 1e-6).all()
        ]
        extra[min(around)[1] if around else 0].append(piece)
    result = []
    for piece, holes in zip(solid, extra, strict=True):
        vertices, triangles, count = [piece.vertices], [piece.triangles], len(piece.vertices)
        for hole in holes:
            vertices.append(hole.vertices)
            triangles.append(hole.triangles + count)
            count += len(hole.vertices)
        result.append(Mesh(np.vstack(vertices), np.vstack(triangles)))
    return result


def split(p: Project, obj: Object, into: str, keep_z: bool) -> dict[str, Any]:
    parts = p.parts(obj)
    reply: dict[str, Any] = _paint_note(p, parts)
    builder = Builder(p)
    if into == "parts":
        pieces = []
        for part in parts:
            found = _pieces_of(p.mesh(part)) if part.kind == "normal_part" else []
            pieces += (
                [Piece(part, m, f"{part.name} {n + 1}") for n, m in enumerate(found)]
                if len(found) > 1
                else [Piece(part)]
            )
        if len(pieces) == len(parts):
            raise ToolError(
                f"Every part of '{obj.name}' is one connected piece, so there is nothing to split."
            )
        _replace_parts(p, builder, obj, pieces)
        p.touch()
        return reply | {"parts": len(pieces)}
    pieces = []
    for part in parts:
        if part.kind != "normal_part":
            continue
        found = _pieces_of(p.mesh(part))
        if len(found) > 1:
            base = obj.name if len(parts) == 1 else part.name
            pieces += [(part, m, f"{base} {n + 1}") for n, m in enumerate(found)]
        else:
            pieces.append((part, None, part.name))
    if len(pieces) < 2:
        raise ToolError(f"'{obj.name}' is one connected piece, so there is nothing to split.")
    if len(pieces) > 200:
        raise ToolError(f"'{obj.name}' has {len(pieces)} separate pieces, too many to make objects of.")
    others = [Piece(part) for part in parts if part.kind != "normal_part"]
    ids = [
        builder.add_object(name or obj.name, [Piece(part, mesh), *others], _places(obj), obj)
        for part, mesh, name in pieces
    ]
    builder.finish()
    for new_id in ids:
        p.extras.copy_object(obj.id, new_id)
        p.extras.profiles.pop(new_id, None)  # made for the height of the whole
        p.extras.ears.pop(new_id, None)
    p.delete([obj.index])
    if not keep_z:
        for new in _by_id(p, ids):
            drop(p, new)
        p.touch()
    return reply | {"objects": [o.index for o in _by_id(p, ids)]}


def _replace_parts(p: Project, builder: Builder, obj: Object, pieces: list[Piece]) -> None:
    for part in p.parts(obj):
        part.component.getparent().remove(part.component)
        obj.settings.remove(part.settings)
    for piece in pieces:
        builder.add_part(obj.element, obj.settings, piece)
    builder.finish()
    p.forget_points(obj)


def _paint_note(p: Project, parts: list[Part]) -> dict[str, Any]:
    with zipfile.ZipFile(p.file) as z:
        members = {(part.component.get(f"{PROD}path") or "").lstrip("/") for part in parts}
        painted = any(b" paint_" in z.read(m) for m in members if m in z.namelist())
    if not painted:
        return {}
    return {
        "note": "Supports, seams or colours painted on this object are lost: they belong to its old mesh."
    }


def assemble(p: Project, indices: list[int], name: str | None) -> dict[str, Any]:
    chosen = [p.object(i) for i in dict.fromkeys(indices)]
    if len(chosen) < 2:
        raise ToolError("Name at least two objects.")
    if any(len(o.instances) != 1 for o in chosen):
        raise ToolError("An object with several instances cannot be assembled.")
    if len({o.instances[0].plate for o in chosen}) > 1:
        raise ToolError("The objects are on different plates.")
    first = chosen[0]
    back = _inverse(numbers(first.instances[0].item.get("transform")))
    pieces, moved = [], set()
    for obj in chosen:
        own_parts = p.parts(obj)
        place = _chain(numbers(obj.instances[0].item.get("transform")), back)
        own = p.object_overrides(obj) if obj is not first else {}
        moved |= own.keys()
        for part in own_parts:
            for key, value in own.items():
                if metadata(part.settings, key) is None:
                    set_metadata(part.settings, key, value)
            if metadata(part.settings, "extruder") is None:
                set_metadata(part.settings, "extruder", str(filament_of(obj.settings)))
            pieces.append(
                Piece(
                    part,
                    transform=_chain(part.transform, place),
                    name=obj.name if len(own_parts) == 1 else part.name,
                )
            )
    builder = Builder(p)
    new_id = builder.add_object(check_name(name) if name else "Assembly", pieces, _places(first), first)
    p.delete([o.index for o in chosen])
    reply: dict[str, Any] = {"object": _by_id(p, [new_id])[0].index, "parts": len(pieces)}
    if moved:
        reply["note"] = (
            f"Settings of the joined objects went to their parts: {', '.join(sorted(moved))}. One that rules a "
            "whole object, such as layer_height or supports, has no effect there."
        )
    return reply


def _chain(first: np.ndarray, then: np.ndarray) -> np.ndarray:
    return np.vstack([first[:3] @ then[:3], first[3] @ then[:3] + then[3]])


def _inverse(t: np.ndarray) -> np.ndarray:
    linear = np.linalg.inv(t[:3])
    return np.vstack([linear, -t[3] @ linear])


def add_part(p: Project, obj: Object, kind: str, shape: str, size, position, name: str | None) -> int:
    if kind not in SUBTYPES:
        raise ToolError(f"type must be one of {', '.join(SUBTYPES)}.")
    inst = obj.instances[0]
    placed = numbers(inst.item.get("transform"))
    shift = p.plate_shift(inst.plate) if inst.plate is not None else np.zeros(2)
    if position is None:
        centre = p.bounds(obj, inst).mean(axis=0)
    elif len(position) == 3:
        centre = np.array(position, dtype=float) + [*shift, 0]
    else:
        raise ToolError("position must be [x, y, z], the centre of the part.")
    # Upright and at its own size on the bed, whatever turn and scale the object has.
    transform = _chain(np.vstack([np.eye(3), centre]), _inverse(placed))
    builder = Builder(p)
    label = check_name(name) if name is not None else f"{shape} {kind}"
    piece = Piece(None, primitive(shape, size), label, transform, SUBTYPES[kind])
    with kept_on_bed(p, obj):
        builder.add_part(obj.element, obj.settings, piece)
        builder.finish()
    if kind == "part":
        p.extras.profiles.pop(obj.id, None)
    p.touch()
    return len(p.parts(obj)) - 1


def transform_part(
    p: Project, obj: Object, index: int, mode: str, translate, rotate, scale, size
) -> list[float]:
    """Move, turn or resize one part inside its object. It keeps its centre in X and Y and its lowest point,
    in the object's coordinates, unless translate moves it. Returns the part's new size."""
    part = p.part(obj, index)
    vertices = p.mesh(part).vertices
    if not len(vertices):
        raise ToolError(f"Part {index} of '{obj.name}' has no geometry.")
    t = part.transform
    before = vertices @ t[:3] + t[3]
    linear = reshape(t[:3], vertices.max(axis=0) - vertices.min(axis=0), mode, rotate, scale, size)
    after = vertices @ linear
    low, high = after.min(axis=0), after.max(axis=0)
    target = np.array([*(before.min(axis=0) + before.max(axis=0))[:2] / 2, before[:, 2].min()])
    if translate is not None:
        step = np.array(translate, dtype=float)
        if step.shape != (3,) or not np.isfinite(step).all():
            raise ToolError("translate must be [x, y, z].")
        target += step
    offset = np.array([*(target[:2] - (low + high)[:2] / 2), target[2] - low[2]])
    new = np.vstack([linear, offset])
    floor = p.points(obj)[:, 2].min()
    with kept_on_bed(p, obj):
        part.component.set("transform", matrix_text(new))
        if metadata(part.settings, "matrix") is not None:  # the same placement, as the app writes it
            set_metadata(part.settings, "matrix", matrix_text(np.vstack([new.T, [0, 0, 0, 1]])))
    if part.kind == "normal_part":
        p.extras.profiles.pop(obj.id, None)
        if abs(p.points(obj)[:, 2].min() - floor) > 1e-6:  # the ears sit at the bottom it had
            p.extras.ears.pop(obj.id, None)
    p.touch()
    return [round(float(v), 3) + 0.0 for v in high - low]


def change_part_type(p: Project, obj: Object, index: int, kind: str) -> None:
    if kind not in SUBTYPES:
        raise ToolError(f"type must be one of {', '.join(SUBTYPES)}.")
    part = p.part(obj, index)
    _keep_a_solid(p, obj, part, kind)
    with kept_on_bed(p, obj):
        part.settings.set("subtype", SUBTYPES[kind])
    p.extras.profiles.pop(obj.id, None)
    p.touch()


def _keep_a_solid(p: Project, obj: Object, part: Part, kind: str | None) -> None:
    solid = [q.id for q in p.parts(obj) if q.kind == "normal_part"]
    if kind != "part" and solid == [part.id]:
        raise ToolError(f"That is the only solid part of '{obj.name}'.")


def delete_part(p: Project, obj: Object, index: int) -> str:
    part = p.part(obj, index)
    _keep_a_solid(p, obj, part, None)
    with kept_on_bed(p, obj):
        part.component.getparent().remove(part.component)
        obj.settings.remove(part.settings)
    p.extras.profiles.pop(obj.id, None)
    p.touch()
    return part.name


# ---------------------------------------------------------------------- solids
def cut(p: Project, obj: Object, instance: int, point, normal, keep: str, lay_flat: bool) -> dict[str, Any]:
    if keep not in ("both", "upper", "lower"):
        raise ToolError("keep must be both, upper or lower.")
    inst = p.instance(obj, instance)
    direction = np.array(normal, dtype=float)
    if direction.shape != (3,) or not np.isfinite(direction).all() or not direction.any():
        raise ToolError("normal must be [x, y, z], not all zero.")
    direction /= np.linalg.norm(direction)
    origin = np.array(point, dtype=float)
    if inst.plate is not None:
        origin[:2] += p.plate_shift(inst.plate)
    parts = p.parts(obj)
    reply = _paint_note(p, parts)
    pieces: dict[str, list[Piece]] = {"upper": [], "lower": []}
    for part in parts:
        if part.kind != "normal_part":
            continue
        t = _chain(part.transform, numbers(inst.item.get("transform")))
        # The same plane seen from the part, so its mesh and its place need no change.
        halves = solids.cut(p.mesh(part), part.name, t[:3] @ direction, float((origin - t[3]) @ direction))
        for side, mesh in zip(("upper", "lower"), halves, strict=True):
            if mesh is not None:
                pieces[side].append(Piece(part, mesh))
    if not pieces["upper"] or not pieces["lower"]:
        raise ToolError(f"The plane does not pass through '{obj.name}'.")
    others = [Piece(part) for part in parts if part.kind != "normal_part"]
    builder, made = Builder(p), {}
    for side in ("upper", "lower") if keep == "both" else (keep,):
        made[side] = builder.add_object(f"{obj.name} {side}", [*pieces[side], *others], _places(obj), obj)
    builder.finish()
    p.delete([obj.index])
    for side, new_id in made.items():
        new = _by_id(p, [new_id])[0]
        if lay_flat and side == "upper":
            turn = _turn_to(direction, np.array([0.0, 0.0, 1.0]))
            for i in new.instances:
                t = numbers(i.item.get("transform"))
                i.item.set("transform", matrix_text(np.vstack([t[:3] @ turn, t[3]])))
        drop(p, new)
    p.touch()
    return reply | {"pieces": {side: _by_id(p, [i])[0].index for side, i in made.items()}}


def _turn_to(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Rotation, for row vectors, that takes direction a to direction b."""
    cosine = float(a @ b)
    if cosine < -1 + 1e-12:
        return np.diag([1.0, -1.0, -1.0])
    x, y, z = np.cross(a, b)
    skew = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return (np.eye(3) + skew + skew @ skew / (1 + cosine)).T


def simplify(p: Project, obj: Object, tolerance: float) -> dict[str, Any]:
    if not 0 < tolerance <= 5:
        raise ToolError("tolerance must be above 0 and at most 5 mm.")
    parts = p.parts(obj)
    reply = _paint_note(p, parts)
    scale = np.linalg.norm(numbers(obj.instances[0].item.get("transform"))[:3], axis=1).max()
    pieces, before, after = [], 0, 0
    for part in parts:
        if part.kind != "normal_part":
            pieces.append(Piece(part))
            continue
        mesh = p.mesh(part)
        size = scale * np.linalg.norm(part.transform[:3], axis=1).max()
        small = solids.simplify(mesh, part.name, tolerance / size)
        before, after = before + len(mesh.triangles), after + len(small.triangles)
        pieces.append(Piece(part, small))
    if after >= before:
        return {"triangles_before": before, "triangles_after": before, "changed": False}
    with kept_on_bed(p, obj):
        _replace_parts(p, Builder(p), obj, pieces)
    p.extras.profiles.pop(obj.id, None)
    p.touch()
    return reply | {"triangles_before": before, "triangles_after": after, "changed": True}


def boolean(p: Project, obj: Object, operation: str, indices: list[int] | None) -> dict[str, Any]:
    parts = p.parts(obj)
    chosen = (
        [p.part(obj, i) for i in dict.fromkeys(indices)]
        if indices is not None
        else [q for q in parts if q.kind in ("normal_part", "negative_part")]
    )
    if len(chosen) < 2:
        raise ToolError("Name at least two parts of the object. object_assemble joins objects into one.")
    reply = _paint_note(p, chosen)
    first = chosen[0]
    back = _inverse(first.transform)
    meshes = []
    for part in chosen:
        t, mesh = _chain(part.transform, back), p.mesh(part)
        triangles = mesh.triangles[:, ::-1] if np.linalg.det(t[:3]) < 0 else mesh.triangles
        meshes.append(Mesh(mesh.vertices @ t[:3] + t[3], triangles))
    result = solids.combine(meshes, [q.name for q in chosen], operation)
    if result is None:
        raise ToolError("Nothing would be left of the parts.")
    used = {q.id for q in chosen}
    pieces = [
        Piece(first, result, kind="normal_part") if q.id == first.id else Piece(q)
        for q in parts
        if q.id == first.id or q.id not in used
    ]
    with kept_on_bed(p, obj):
        _replace_parts(p, Builder(p), obj, pieces)
    p.extras.profiles.pop(obj.id, None)
    p.touch()
    return reply | {"parts": len(pieces), "triangles": len(result.triangles)}


# ---------------------------------------------------------------------- layers
def height(p: Project, obj: Object) -> float:
    b = p.bounds(obj, obj.instances[0])
    return float(b[1, 2] - b[0, 2])


def set_height_ranges(p: Project, obj: Object, ranges: list[dict[str, Any]]) -> list[Range]:
    rows = []
    for entry in ranges:
        low, high = float(entry["min_z"]), float(entry["max_z"])
        if not 0 <= low < high:
            raise ToolError(f"A range needs 0 <= min_z < max_z, not {low:g} to {high:g}.")
        settings = dict(entry.get("settings") or {})
        slot = entry.get("filament_slot")
        if slot is not None:
            p.settings.check_slot(slot)
        own = {k: v for k, v in p.check_overrides(settings).items() if v is not None}
        default = p.object_overrides(obj).get("layer_height") or p.settings.config["layer_height"]
        rows.append(Range(low, high, {"extruder": str(slot or 0), "layer_height": str(default)} | own))
    rows.sort(key=lambda r: r.min_z)
    for a, b in itertools.pairwise(rows):
        if b.min_z < a.max_z - 1e-6:
            raise ToolError(f"The ranges {a.min_z:g}-{a.max_z:g} and {b.min_z:g}-{b.max_z:g} overlap.")
    if rows and rows[0].min_z >= height(p, obj):
        raise ToolError(f"'{obj.name}' is only {height(p, obj):g} mm tall.")
    p.extras.ranges.pop(obj.id, None)
    if rows:
        p.extras.ranges[obj.id] = rows
    p.touch()
    return rows


def _layer_limits(p: Project) -> tuple[float, float, float]:
    config = p.settings.config

    def first(key: str) -> float:
        value = config.get(key) or 0
        return float((value[0] if isinstance(value, list) else value) or 0)

    nozzle = first("nozzle_diameter") or 0.4
    return (
        first("min_layer_height") or 0.07,
        first("max_layer_height") or 0.75 * nozzle,
        first("initial_layer_print_height") or 0.2,
    )


def adaptive_heights(p: Project, obj: Object, quality: float) -> list[float]:
    """Thin layers where the surface is nearly flat and would show steps, thick ones where it is steep."""
    if not 0 <= quality <= 1:
        raise ToolError("quality goes from 0 (finest) to 1 (fastest).")
    least, most, first = _layer_limits(p)
    inst = obj.instances[0]
    placed = numbers(inst.item.get("transform"))
    top = height(p, obj)
    base = p.bounds(obj, inst)[0, 2]
    step = 0.05
    count = max(1, math.ceil(top / step))
    levels = int(math.log2(count)) + 1
    slope = np.zeros((levels, count))  # row k, cell i: steepest |nz| seen over cells i .. i + 2^k
    for part in p.parts(obj):
        if part.kind != "normal_part":
            continue
        t, mesh = _chain(part.transform, placed), p.mesh(part)
        corners = (mesh.vertices @ t[:3] + t[3])[mesh.triangles]
        normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        length = np.linalg.norm(normal, axis=1)
        good = length > 1e-12
        nz = np.abs(normal[good, 2]) / length[good]
        z = corners[good][:, :, 2] - base
        low, high = z.min(axis=1), z.max(axis=1)
        sloped = (nz < 0.9999) & (nz > 1e-3)  # a flat face has no steps and an upright one shows none
        a = np.clip((low[sloped] / step).astype(int), 0, count - 1)
        b = np.clip(np.ceil(high[sloped] / step).astype(int) - 1, a, count - 1)
        k = np.log2(b - a + 1).astype(int)
        for start in (a, b - 2**k + 1):
            np.maximum.at(slope, (k, start), nz[sloped])
    for k in range(levels - 1, 0, -1):
        half = 2 ** (k - 1)
        np.maximum(slope[k - 1], slope[k], out=slope[k - 1])
        slope[k - 1, half:] = np.maximum(slope[k - 1, half:], slope[k, : count - half])
    allowed = 0.7 * (least + (most - least) * quality) / np.maximum(slope[0], 1e-6)
    allowed = np.clip(allowed, least, most)
    z = (np.arange(count) + 0.5) * step  # spread each limit, so that the height changes gently
    ramp = 0.05
    allowed = np.minimum.accumulate(allowed - ramp * z) + ramp * z
    allowed = (np.minimum.accumulate((allowed + ramp * z)[::-1]) - (ramp * z)[::-1])[::-1]
    points, level = [0.0, first, first, first], first
    while level < top - 1e-6:
        thick = float(allowed[min(count - 1, int(level / step))])
        level = min(top, level + thick)
        points += [level, thick]
    return points


def set_layer_heights(p: Project, obj: Object, action: str, quality: float, points) -> dict[str, Any]:
    if action == "reset":
        if obj.id not in p.extras.profiles:
            raise ToolError(f"'{obj.name}' has no variable layer heights.")
        del p.extras.profiles[obj.id]
        p.touch()
        return {}
    least, most, first = _layer_limits(p)
    top = height(p, obj)
    if action == "adaptive":
        profile = adaptive_heights(p, obj, quality)
    elif action == "custom":
        rows = sorted((float(z), float(h)) for z, h in points or [])
        if not rows:
            raise ToolError("custom needs points: [[z, layer height], ...].")
        if any(not least - 1e-9 <= h <= most + 1e-9 for _, h in rows) or rows[0][0] < 0:
            raise ToolError(f"Layer heights must be between {least:g} and {most:g} mm on this printer.")
        rows = [(z, h) for z, h in rows if first < z < top]
        ends = sorted((float(z), float(h)) for z, h in points)
        profile = [0.0, first, first, first]
        profile += [v for row in rows for v in row] + [top, float(ends[-1][1])]
    else:
        raise ToolError("action must be adaptive, custom or reset.")
    p.extras.profiles[obj.id] = profile
    p.touch()
    reply = p.extras.describe(obj.id)
    if p.extras.ranges.get(obj.id):
        reply["note"] = "The object also has height ranges; these layer heights replace theirs."
    return reply


def set_ears(p: Project, obj: Object, instance: int, points: list[dict[str, Any]]) -> None:
    inst = p.instance(obj, instance)
    back = _inverse(numbers(inst.item.get("transform")))
    shift = p.plate_shift(inst.plate) if inst.plate is not None else np.zeros(2)
    bottom = p.bounds(obj, inst)[0, 2]
    rows = []
    for entry in points:
        place, radius = entry["position"], float(entry.get("radius") or 5)
        if len(place) != 2 or not 0.1 <= radius <= 100:
            raise ToolError("An ear needs a position [x, y] on the plate and a radius from 0.1 to 100 mm.")
        local = np.array([place[0] + shift[0], place[1] + shift[1], bottom]) @ back[:3] + back[3]
        rows.append([*map(float, local), radius])
    p.extras.ears.pop(obj.id, None)
    if rows:
        p.extras.ears[obj.id] = rows
    p.touch()


# ---------------------------------------------------------------------- plates
def _relayout(p: Project, change) -> None:
    """Change the list of plates and keep every object where it was on its own plate: the plates sit on a
    grid whose width depends on how many there are."""
    before: list[tuple[Instance, np.ndarray, etree._Element]] = [
        (i, p.plate_shift(i.plate), p.plates[i.plate])
        for o in p.objects()
        for i in o.instances
        if i.plate is not None
    ]
    change()
    plates = p.plates
    for number, plate in enumerate(plates):
        set_metadata(plate, "plater_id", str(number + 1))
    for inst, old, plate in before:
        if plate in plates:
            t = numbers(inst.item.get("transform"))
            t[3, :2] += p.plate_shift(plates.index(plate)) - old
            inst.item.set("transform", matrix_text(t))


def _tower_places(p: Project, edit) -> None:
    for key in ("wipe_tower_x", "wipe_tower_y"):
        value = p.settings.config.get(key)
        if isinstance(value, list) and value:
            p.settings.config[key] = edit(list(value))


def add_plate(p: Project, name: str = "", like: int | None = None) -> int:
    count = len(p.plates)
    if count >= MAX_PLATES:
        raise ToolError(f"The project has {count} plates, the most the app takes.")
    if like is not None:
        p.plate_shift(like)

    def change() -> None:
        plate = etree.Element("plate")
        for entry in p.plates[like or 0].findall("metadata"):
            key = entry.get("key")
            own = key in PLATE_KEYS.values()
            if key in _PICTURES or key == "pattern_bbox_file" or (own and like is None):
                continue
            plate.append(copy.deepcopy(entry))
        for key, value in (("plater_name", name), ("locked", "false"), ("gcode_file", "")):
            set_metadata(plate, key, value)
        p.plates[-1].addnext(plate)
        p.extras.codes.append(copy.deepcopy(p.extras.codes[like]) if like is not None else [])

    _relayout(p, change)
    _tower_places(p, lambda v: (v + [v[-1]] * count)[:count] + [v[min(like or 0, len(v) - 1)]])
    p.touch()
    return count


def duplicate_plate(p: Project, plate: int) -> int:
    name = metadata(p.plates[plate], "plater_name") if plate < len(p.plates) else None
    new = add_plate(p, name.get("value") if name is not None else "", plate)
    here = [o.index for o in p.objects() if any(i.plate == plate for i in o.instances)]
    if here:
        for index, source in zip(p.clone(here, 1), here, strict=True):
            copy_, original = p.object(index), p.object(source)
            set_metadata(copy_.settings, "name", original.name)
            placed = next(i for i in original.instances if i.plate == plate)
            copy_.instances[0].item.set("transform", placed.item.get("transform"))
            copy_.instances[0].item.set("printable", placed.item.get("printable", "1"))
            p.move_to_plate(copy_, 0, new)
    p.touch()
    return new


def delete_plate(p: Project, plate: int, delete_objects: bool) -> list[str]:
    p.plate_shift(plate)
    if len(p.plates) == 1:
        raise ToolError("That is the only plate.")
    here = [o for o in p.objects() if any(i.plate == plate for i in o.instances)]
    if here and not delete_objects:
        raise ToolError(
            f"Plate {plate} holds {', '.join(o.name for o in here)}. Move them with object_transform (plate), or "
            "pass delete_objects: true."
        )
    if any(i.plate != plate for o in here for i in o.instances):
        raise ToolError("An object on this plate has instances on another one.")
    names = p.delete([o.index for o in here]) if here else []

    def change() -> None:
        entry = p.plates[plate]
        entry.getparent().remove(entry)
        del p.extras.codes[plate]

    _relayout(p, change)
    _tower_places(p, lambda v: v[:plate] + v[plate + 1 :] if len(v) > plate and len(v) > 1 else v)
    p.touch()
    return names


def rename_plate(p: Project, plate: int, name: str) -> None:
    set_metadata(p.plates[plate], "plater_name", check_name(name) if name else "")
    p.touch()


def set_plate_settings(p: Project, plate: int, values: dict[str, Any]) -> None:
    p.plate_shift(plate)
    clean: dict[str, str | None] = {}
    for key, value in values.items():
        if key not in PLATE_KEYS:
            raise ToolError(f"A plate has no setting '{key}'. It has {', '.join(PLATE_KEYS)}.")
        if value is None:
            clean[key] = None
        elif key == "curr_bed_type":
            if value not in BED_TYPES:
                raise ToolError(f"curr_bed_type must be one of {', '.join(BED_TYPES)}.")
            clean[key] = value
        elif key == "print_sequence":
            if value not in ("by layer", "by object"):
                raise ToolError('print_sequence must be "by layer" or "by object".')
            clean[key] = value
        elif key == "spiral_mode":
            if not isinstance(value, bool):
                raise ToolError("spiral_mode must be true or false.")
            clean[key] = "true" if value else "false"
        else:
            slots = list(range(1, p.settings.slots + 1))
            if not isinstance(value, list) or sorted(value) != slots:
                raise ToolError(f"first_layer_print_sequence lists every filament slot once: {slots}.")
            clean[key] = " ".join(map(str, value))
    for key, value in clean.items():
        set_metadata(p.plates[plate], PLATE_KEYS[key], value)
    p.touch()


def plate_settings(p: Project, plate: int) -> dict[str, Any]:
    """The settings a plate has of its own, as the G-code reports them."""
    own: dict[str, Any] = {}
    for key, stored in PLATE_KEYS.items():
        entry = metadata(p.plates[plate], stored)
        if entry is not None and entry.get("value"):
            value = entry.get("value")
            if key == "spiral_mode":
                value = "1" if value == "true" else "0"
            own[key] = value.split() if key == "first_layer_print_sequence" else value
    return own


def set_codes(p: Project, plate: int, add, remove, clear: bool, layers: list[float] | None) -> None:
    p.plate_shift(plate)
    if not (add or remove or clear):
        raise ToolError("Give add, remove or clear.")

    def level(entry: dict[str, Any]) -> float:
        if (entry.get("z") is None) == (entry.get("layer") is None):
            raise ToolError("Each entry needs z or layer, not both.")
        if entry.get("z") is not None:
            if not entry["z"] > 0:
                raise ToolError("z must be above 0.")
            return round(float(entry["z"]), 4)
        if layers is None:
            raise ToolError("A layer number needs an up-to-date slice: call plate_slice, or give z in mm.")
        if not 1 <= entry["layer"] <= len(layers):
            raise ToolError(f"The plate has {len(layers)} layers; there is no {entry['layer']} (1-based).")
        return layers[entry["layer"] - 1]

    codes = [] if clear else list(p.extras.codes[plate])
    for entry in remove or []:
        z = level(entry)
        left = [c for c in codes if abs(c.z - z) > 0.001]
        if len(left) == len(codes):
            raise ToolError(f"There is nothing at z {z:g}.")
        codes = left
    for entry in add or []:
        z, kind = level(entry), entry["type"]
        new = Code(z, kind)
        if kind == "custom":
            new.text = (entry.get("gcode") or "").strip()
            if not new.text:
                raise ToolError("A custom entry needs gcode.")
        elif kind == "pause":
            new.text = entry.get("message") or ""
        elif kind == "change_filament":
            slot = entry.get("filament_slot")
            if slot is None:
                raise ToolError("change_filament needs filament_slot.")
            p.settings.check_slot(slot)
            used = p.filaments_on(plate)
            if len(used) > 1:
                raise ToolError(
                    f"The objects on plate {plate} print with filaments {sorted(used)}. The slicer changes filament "
                    "at a height only on a plate that uses one."
                )
            new.filament = slot
            new.colour = p.settings.colour(slot)
        else:
            raise ToolError("type must be pause, custom or change_filament.")
        if any(abs(c.z - z) < 0.001 for c in codes):
            raise ToolError(f"There is already an entry at z {z:g}. Remove it first: a layer takes one.")
        codes.append(new)
    p.extras.codes[plate] = sorted(codes, key=lambda c: c.z)
    p.touch()
