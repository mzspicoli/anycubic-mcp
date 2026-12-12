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
        out.write(b"anycubic-3mf-mcp".ljust(80, b"\0") + np.uint32(total).tobytes())
        for mesh in meshes:
            points = mesh.vertices[mesh.triangles]
            normals = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
            lengths = np.linalg.norm(normals, axis=1, keepdims=True)
            rows = np.zeros(len(points), record)
            rows["normal"] = np.divide(normals, lengths, out=np.zeros_like(normals), where=lengths > 0)
            rows["points"] = points
            out.write(rows.tobytes())
    return total
