"""What the shape of an object says about printing it: overhangs, parts that start in the air, thin places, loose
pieces, hold on the bed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import manifold3d
import numpy as np

from . import solids
from .errors import ToolError
from .gcode import Toolpath
from .mesh import Mesh, open_edges, shells
from .project import Object, Project, numbers, signed_volume

ANGLES = (15, 30, 45)
SECTIONS = 60
LARGEST = 20
SUPPORT_GAP = 1.2  # mm between a support and what it holds, in height
SUPPORT_REACH = 1.0  # and sideways
_SKIPPED = "Thin places and parts that start in the air were not looked for"


@dataclass
class _Piece:
    """A piece of a layer with nothing of the object under it, in plate coordinates."""

    z: float  # of its underside
    area: float
    box: np.ndarray
    outlines: list[np.ndarray]


def analyze(
    p: Project, obj: Object, instance: int, sliced: Callable[[], Toolpath] | None = None
) -> dict[str, Any]:
    """sliced gives the moves of an up-to-date slice of the instance's plate, to look for supports in."""
    place = numbers(p.instance(obj, instance).item.get("transform"))
    solid_parts, holes = [], []
    for part in p.parts(obj):
        if part.kind not in ("normal_part", "negative_part"):
            continue
        linear = part.transform[:3] @ place[:3]
        mesh = p.mesh(part)
        triangles = mesh.triangles[:, ::-1] if np.linalg.det(linear) < 0 else mesh.triangles
        vertices = (mesh.vertices @ part.transform[:3] + part.transform[3]) @ place[:3] + place[3]
        (solid_parts if part.kind == "normal_part" else holes).append((part.name, Mesh(vertices, triangles)))
    if not solid_parts:
        raise ToolError(f"'{obj.name}' has no printable geometry.")

    broken = [(name, n) for name, m in solid_parts + holes if (n := open_edges(m))]
    reply: dict[str, Any] = {"name": obj.name, "closed": not broken}
    solid = None
    if not broken:
        try:
            solid = solids.union(solid_parts, holes)
        except ToolError as exc:
            reply["warning"] = f"{exc} {_SKIPPED}."
    else:
        listed = ", ".join(f"'{name}' ({n})" for name, n in broken[:5])
        reply["warning"] = f"Open edges in {listed}: repair the mesh. {_SKIPPED}" + (
            ", and the holes of negative parts are not counted." if holes else "."
        )
    if solid is not None:
        mesh = solids.mesh_of(solid)
        if mesh is None:
            raise ToolError(f"Negative parts remove all of '{obj.name}'.")
        reply["pieces"] = len(solid.decompose())
    else:
        mesh = _together([m for _, m in solid_parts])
        reply["pieces"] = len(shells(mesh))

    low, high = mesh.vertices.min(axis=0), mesh.vertices.max(axis=0)
    first = _number(p, "initial_layer_print_height") or 0.2
    reply["size"] = [round(float(v), 3) for v in high - low]
    reply["volume_cm3"] = round(abs(signed_volume(mesh)) / 1000, 3)
    reply["overhangs"] = _overhangs(mesh, float(low[2]) + first)
    if solid is not None:
        reply["bed_contact_cm2"] = round(solid.slice(float(low[2]) + first / 2).area() / 100, 2)
        nozzle = _number(p, "nozzle_diameter") or 0.4
        line = _number(p, "outer_wall_line_width") or nozzle * 1.05
        reply["thin"] = _thin(solid, float(low[2]), float(high[2]), line)
        own = p.object_overrides(obj)
        height = _number(p, "layer_height", own) or 0.2
        if _number(p, "raft_layers", own):
            sliced = None  # a raft lifts the print, so its heights are not those of the model
        plate = p.instance(obj, instance).plate
        shift = p.plate_shift(plate) if plate is not None else np.zeros(2)
        reply["starts_in_air"] = _in_the_air(
            solid, float(low[2]), float(high[2]), first, height, line, shift, sliced
        )
    return reply


def _number(p: Project, key: str, own: dict[str, str] | None = None) -> float:
    value = (own or {}).get(key, p.settings.config.get(key))
    try:
        return float(value[0] if isinstance(value, list) else value)
    except (TypeError, ValueError, IndexError):
        return 0.0  # missing, or a percentage


def _together(meshes: list[Mesh]) -> Mesh:
    starts = np.cumsum([0] + [len(m.vertices) for m in meshes[:-1]])
    triangles = [m.triangles + n for m, n in zip(meshes, starts, strict=True)]
    return Mesh(np.vstack([m.vertices for m in meshes]), np.vstack(triangles))


def _overhangs(mesh: Mesh, above: float) -> list[dict[str, Any]]:
    """Area facing down whose slope is below each angle, measured from the bed as the slicer does."""
    a, b, c = (mesh.vertices[mesh.triangles[:, i]] for i in range(3))
    cross = np.cross(b - a, c - a)
    double = np.linalg.norm(cross, axis=1)
    middle = (a[:, 2] + b[:, 2] + c[:, 2]) / 3
    down = (cross[:, 2] < 0) & (middle > above)
    cross, double, middle = cross[down], double[down], middle[down]
    slope = np.degrees(np.arccos(np.clip(-cross[:, 2] / double, 0, 1)))
    rows = []
    for angle in ANGLES:
        chosen = slope < angle
        row: dict[str, Any] = {
            "below_degrees": angle,
            "area_cm2": round(float(double[chosen].sum()) / 200, 2),
        }
        if chosen.any():
            row["z"] = [round(float(v), 2) for v in (middle[chosen].min(), middle[chosen].max())]
        rows.append(row)
    return rows


def _thin(solid: manifold3d.Manifold, low: float, high: float, line: float) -> list[dict[str, Any]]:
    """How much of the horizontal sections is too narrow for one and for two lines side by side."""
    heights = low + (np.arange(SECTIONS) + 0.5) * (high - low) / SECTIONS
    sections = [solid.slice(float(z)) for z in heights]
    areas = np.array([s.area() for s in sections])
    miter = manifold3d.JoinType.Miter
    rows = []
    for lines in (1, 2):
        width = line * lines
        half = width * 0.49  # a wall of exactly this width is wide enough
        kept = np.array([s.offset(-half, miter).offset(half, miter).area() for s in sections])
        lost = np.clip(areas - kept, 0, None)
        share = np.divide(lost, areas, out=np.zeros_like(lost), where=areas > 0)
        row: dict[str, Any] = {
            "narrower_than_mm": round(width, 2),
            "percent": round(100 * float(lost.sum() / max(areas.sum(), 1e-9)), 1),
        }
        if row["percent"]:
            worst = int(share.argmax())
            row["worst"] = {
                "z": round(float(heights[worst] - low), 2),
                "percent": round(100 * float(share[worst]), 1),
            }
        rows.append(row)
    return rows


def _in_the_air(
    solid: manifold3d.Manifold,
    low: float,
    high: float,
    first: float,
    height: float,
    line: float,
    shift: np.ndarray,
    sliced: Callable[[], Toolpath] | None,
) -> dict[str, Any]:
    """Places where a layer has a piece with nothing of the object under it."""
    found: list[_Piece] = []
    below = solid.slice(low + first / 2)
    for bottom in np.arange(low + first, high, height):
        section = solid.slice(float(bottom + height / 2))
        for piece in section.decompose():
            # What is smaller than a line in both directions is hardly printed.
            if piece.area() >= line * line and (piece ^ below).is_empty():
                outlines = [np.array(o) - shift for o in piece.to_polygons()]
                box = np.array(piece.bounds()).reshape(2, 2) - shift
                found.append(_Piece(float(bottom), piece.area(), box, outlines))
        below = section
    reply: dict[str, Any] = {"count": len(found)}
    if not found:
        return reply
    held = _held(found, sliced()) if sliced else None
    if held is not None:
        reply["supported"] = sum(held)
    reply["largest"] = []
    for n in sorted(range(len(found)), key=lambda n: -found[n].area)[:LARGEST]:
        row: dict[str, Any] = {
            "z": round(found[n].z, 2),
            "area_mm2": round(found[n].area, 2),
            "position": [round(float(v), 2) for v in found[n].box.mean(axis=0)],
        }
        if held is not None:
            row["supported"] = held[n]
        reply["largest"].append(row)
    return reply


def _held(found: list[_Piece], t: Toolpath) -> list[bool]:
    """Whether most of each piece has a support line just under it."""
    kinds = [n for n, name in enumerate(t.kinds) if name.startswith("Support")]
    chosen = np.flatnonzero(np.isin(t.kind, kinds) & (t.push > 0) & t.direction[:, :2].any(axis=1))
    ends = t.ends[chosen]
    starts = np.where(chosen[:, None] > 0, t.ends[chosen - 1], 0.0)
    held = []
    for piece in found:
        low, high = piece.box - np.array([[SUPPORT_REACH], [-SUPPORT_REACH]])
        near = (ends[:, 2] <= piece.z + 0.05) & (ends[:, 2] >= piece.z - SUPPORT_GAP)
        a, b = starts[near, :2], ends[near, :2]
        near = (np.maximum(a, b) >= low).all(axis=1) & (np.minimum(a, b) <= high).all(axis=1)
        points = _points_in(piece)
        covered = np.zeros(len(points), dtype=bool)
        for one, two in zip(a[near], b[near], strict=True):
            way = two - one
            along = np.clip((points - one) @ way / max(float(way @ way), 1e-12), 0, 1)
            covered |= np.linalg.norm(points - one - along[:, None] * way, axis=1) <= SUPPORT_REACH
        held.append(bool(covered.mean() >= 0.5))
    return held


def _points_in(piece: _Piece) -> np.ndarray:
    """Points spread over a piece, at least its corners."""
    low, high = piece.box
    step = max(0.2, float((high - low).max()) / 60)
    x, y = (np.arange(low[i] + step / 2, high[i], step) for i in (0, 1))
    grid = np.stack(np.meshgrid(x, y), axis=-1).reshape(-1, 2)
    inside = np.zeros(len(grid), dtype=bool)
    for outline in piece.outlines:
        for (x1, y1), (x2, y2) in zip(outline, np.roll(outline, -1, axis=0), strict=True):
            if y1 != y2:
                cut = (y1 > grid[:, 1]) != (y2 > grid[:, 1])
                inside ^= cut & (grid[:, 0] < x1 + (x2 - x1) * (grid[:, 1] - y1) / (y2 - y1))
    return grid[inside] if inside.any() else np.vstack(piece.outlines)
