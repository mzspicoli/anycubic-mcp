"""What the shape of an object says about printing it: overhangs, thin places, loose pieces, hold on the bed."""

from __future__ import annotations

from typing import Any

import manifold3d
import numpy as np

from . import solids
from .errors import ToolError
from .mesh import Mesh, open_edges, shells
from .project import Object, Project, numbers, signed_volume

ANGLES = (15, 30, 45)
SECTIONS = 60


def analyze(p: Project, obj: Object, instance: int) -> dict[str, Any]:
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
            reply["warning"] = f"{exc} Thin places were not looked for."
    else:
        listed = ", ".join(f"'{name}' ({n})" for name, n in broken[:5])
        reply["warning"] = f"Open edges in {listed}: repair the mesh. Thin places were not looked for" + (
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
    return reply


def _number(p: Project, key: str) -> float:
    value = p.settings.config.get(key)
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
