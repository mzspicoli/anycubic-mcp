"""Fast mesh reading for 3MF model parts with millions of triangles, and binary STL output."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .errors import ToolError

_OBJECT = re.compile(rb'<object\b[^>]*?\bid="(\d+)"')
_VERTEX = re.compile(rb'<vertex\s+x="([^"]+)"\s+y="([^"]+)"\s+z="([^"]+)"')
_TRIANGLE = re.compile(rb'<triangle\s+v1="(\d+)"\s+v2="(\d+)"\s+v3="(\d+)"')
_BLANK = bytes.maketrans(b'xyz="<>/\r\n\t', b" " * 11)


@dataclass
class Mesh:
    vertices: np.ndarray  # (n, 3) float64
    triangles: np.ndarray  # (m, 3) int64


def read_meshes(data: bytes) -> dict[str, Mesh]:
    """Meshes of a 3MF model part, by object id."""
    starts = list(_OBJECT.finditer(data))
    meshes = {}
    for i, match in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(data)
        v0 = data.find(b"<vertices>", match.end(), end)
        if v0 < 0:
            continue  # an object made of components
        v1 = data.find(b"</vertices>", v0, end)
        t0, t1 = data.find(b"<triangles>", v1, end), data.find(b"</triangles>", v1, end)
        if min(v1, t0, t1) < 0:
            raise ToolError("The project holds a mesh that cannot be read.")
        meshes[match[1].decode()] = Mesh(_vertices(data[v0 + 10 : v1]), _triangles(data[t0 + 11 : t1]))
    return meshes


def _vertices(block: bytes) -> np.ndarray:
    count = block.count(b"<vertex")
    first = _VERTEX.search(block)
    if count and first:
        # Blank everything but the numbers and let numpy parse them in one go. Extra attributes would
        # add or break numbers, which the length check catches.
        text = block.replace(b"<vertex", b"").translate(_BLANK)
        if not re.search(rb"[a-df-zA-DF-Z]", text):
            values = np.array(text.split(), dtype=np.float64)
            if len(values) == 3 * count:
                return values.reshape(-1, 3)
    rows = _VERTEX.findall(block)
    if len(rows) != count:
        raise ToolError("The project holds a mesh that cannot be read.")
    return np.array(rows, dtype=np.float64).reshape(-1, 3)


def _triangles(block: bytes) -> np.ndarray:
    rows = _TRIANGLE.findall(block)
    if len(rows) != block.count(b"<triangle"):
        raise ToolError("The project holds a mesh that cannot be read.")
    return np.array(rows, dtype=np.int64).reshape(-1, 3)


def write_stl(path: Path, meshes: list[Mesh]) -> int:
    """Write meshes as one binary STL; returns the number of triangles."""
    record = np.dtype([("normal", "<f4", 3), ("points", "<f4", (3, 3)), ("attribute", "<u2")])
    total = sum(len(m.triangles) for m in meshes)
    with open(path, "wb") as out:
        out.write(b"anycubic-mcp".ljust(80, b"\0") + np.uint32(total).tobytes())
        for mesh in meshes:
            points = mesh.vertices[mesh.triangles]
            normals = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
            lengths = np.linalg.norm(normals, axis=1, keepdims=True)
            rows = np.zeros(len(points), record)
            rows["normal"] = np.divide(normals, lengths, out=np.zeros_like(normals), where=lengths > 0)
            rows["points"] = points
            out.write(rows.tobytes())
    return total


def model_xml(part_id: str, mesh: Mesh) -> bytes:
    """A 3MF model part holding one mesh."""
    vertices = "\n".join(
        f'<vertex x="{x:.9g}" y="{y:.9g}" z="{z:.9g}"/>' for x, y, z in mesh.vertices.tolist()
    )
    triangles = "\n".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in mesh.triangles.tolist())
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        f'<resources>\n<object id="{part_id}" type="model">\n<mesh>\n<vertices>\n{vertices}\n</vertices>\n'
        f"<triangles>\n{triangles}\n</triangles>\n</mesh>\n</object>\n</resources>\n<build/>\n</model>\n"
    ).encode()


def weld(mesh: Mesh) -> Mesh:
    """Join vertices at the same place and drop triangles without area."""
    points, index = np.unique(np.round(mesh.vertices, 6), axis=0, return_inverse=True)
    triangles = index.reshape(-1)[mesh.triangles]
    a, b, c = triangles.T
    return Mesh(points, triangles[(a != b) & (b != c) & (a != c)])


def open_edges(mesh: Mesh) -> int:
    """Edges that do not have exactly one neighbour in the opposite direction: 0 for a closed mesh."""
    t = weld(mesh).triangles
    edges = np.vstack([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])
    n = int(t.max()) + 1 if len(t) else 1
    there, counts = np.unique(edges[:, 0] * n + edges[:, 1], return_counts=True)
    back, back_counts = np.unique(edges[:, 1] * n + edges[:, 0], return_counts=True)
    matched = np.intersect1d(there, back, assume_unique=True, return_indices=True)
    paired = np.minimum(counts[matched[1]], back_counts[matched[2]]).sum()
    return int(len(edges) - paired)


def shells(mesh: Mesh) -> list[Mesh]:
    """The pieces of a mesh that do not touch each other, biggest first."""
    joined = weld(mesh)
    label = np.arange(len(joined.vertices))
    edges = np.vstack([joined.triangles[:, [0, 1]], joined.triangles[:, [1, 2]]])
    while True:
        low = np.minimum(label[edges[:, 0]], label[edges[:, 1]])
        new = label.copy()
        for side in (0, 1):
            np.minimum.at(new, label[edges[:, side]], low)
        while (new[new] != new).any():
            new = new[new]
        new = new[label]
        while (new[new] != new).any():
            new = new[new]
        if (new == label).all():
            break
        label = new
    owner = label[joined.triangles[:, 0]]
    names, counts = np.unique(owner, return_counts=True)
    pieces = []
    for name in names[np.argsort(-counts, kind="stable")]:
        chosen = joined.triangles[owner == name]
        used, index = np.unique(chosen, return_inverse=True)
        pieces.append(Mesh(joined.vertices[used], index.reshape(-1, 3)))
    return pieces


def _turned(outline: list[tuple[float, float]], steps: int) -> Mesh:
    """The solid made by turning an outline of (radius, z), from the bottom of the axis to its top."""
    angles = np.linspace(0, 2 * np.pi, steps, endpoint=False)
    circle = np.stack([np.cos(angles), np.sin(angles)], axis=1)
    rings = outline[1:-1]
    vertices = [np.array([[0, 0, outline[0][1]], [0, 0, outline[-1][1]]], dtype=float)]
    vertices += [np.column_stack([circle * r, np.full(steps, z)]) for r, z in rings]
    here = np.arange(steps)
    after = (here + 1) % steps
    ring = lambda n: 2 + n * steps
    faces = [np.column_stack([np.zeros(steps, int), ring(0) + after, ring(0) + here])]
    for n in range(len(rings) - 1):
        a, b, c, d = ring(n) + here, ring(n) + after, ring(n + 1) + here, ring(n + 1) + after
        faces += [np.column_stack([a, b, d]), np.column_stack([a, d, c])]
    last = ring(len(rings) - 1)
    faces.append(np.column_stack([np.ones(steps, int), last + here, last + after]))
    return Mesh(np.vstack(vertices), np.vstack(faces))


SHAPES = {
    "cube": ([20, 20, 20], "[x, y, z]"),
    "cylinder": ([20, 20], "[diameter, height]"),
    "sphere": ([20], "[diameter]"),
    "cone": ([20, 20], "[diameter, height]"),
    "disc": ([20, 2], "[diameter, height]"),
    "torus": ([20, 6], "[inner diameter, tube diameter]"),
}


def primitive(shape: str, size: list[float] | None = None, steps: int = 96) -> Mesh:
    """A simple solid centred on the origin."""
    if shape not in SHAPES:
        raise ToolError(f"shape must be one of {', '.join(SHAPES)}.")
    default, meaning = SHAPES[shape]
    size = [float(v) for v in (size or default)]
    if len(size) != len(default) or not all(0 < v < 10000 for v in size):
        raise ToolError(f"The size of a {shape} is {meaning} in mm, each above 0.")
    if shape == "cube":
        corners = [[a, b, c] for c in (-0.5, 0.5) for b in (-0.5, 0.5) for a in (-0.5, 0.5)]
        faces = [
            (0, 2, 3), (0, 3, 1), (4, 5, 7), (4, 7, 6), (0, 1, 5), (0, 5, 4),
            (2, 6, 7), (2, 7, 3), (0, 4, 6), (0, 6, 2), (1, 3, 7), (1, 7, 5),
        ]  # fmt: skip
        return Mesh(np.array(corners) * size, np.array(faces))
    if shape in ("cylinder", "disc"):
        r, h = size[0] / 2, size[1] / 2
        return _turned([(0, -h), (r, -h), (r, h), (0, h)], steps)
    if shape == "cone":
        r, h = size[0] / 2, size[1] / 2
        return _turned([(0, -h), (r, -h), (0, h)], steps)
    if shape == "sphere":
        r, arcs = size[0] / 2, np.linspace(-np.pi / 2, np.pi / 2, steps // 2 + 1)
        return _turned([(r * np.cos(a), r * np.sin(a)) for a in arcs], steps)
    tube, middle = size[1] / 2, (size[0] + size[1]) / 2
    sides = steps // 2
    around, across = np.meshgrid(np.arange(steps), np.arange(sides), indexing="ij")
    u, v = 2 * np.pi * around.ravel() / steps, 2 * np.pi * across.ravel() / sides
    radius = middle + tube * np.cos(v)
    vertices = np.column_stack([radius * np.cos(u), radius * np.sin(u), tube * np.sin(v)])
    at = lambda i, j: (i % steps) * sides + j % sides
    i, j = around.ravel(), across.ravel()
    a, b, c, d = at(i, j), at(i + 1, j), at(i + 1, j + 1), at(i, j + 1)
    return Mesh(vertices, np.vstack([np.column_stack([a, b, c]), np.column_stack([a, c, d])]))


def section_width(mesh: Mesh, z: float) -> float:
    """The smaller side of the box around the mesh's cross-section at height z."""
    a = mesh.vertices[mesh.triangles].reshape(-1, 3)
    b = mesh.vertices[np.roll(mesh.triangles, -1, axis=1)].reshape(-1, 3)
    cut = (a[:, 2] - z) * (b[:, 2] - z) < 0
    if not cut.any():
        return 0.0
    a, b = a[cut], b[cut]
    points = a + (b - a) * ((z - a[:, 2]) / (b[:, 2] - a[:, 2]))[:, None]
    return float(np.ptp(points[:, :2], axis=0).min())
