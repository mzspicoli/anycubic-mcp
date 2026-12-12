"""Cutting, combining and simplifying closed meshes, with the Manifold library."""

from __future__ import annotations

import manifold3d
import numpy as np

from .errors import ToolError
from .mesh import Mesh, open_edges, weld

OPERATIONS = {
    "union": manifold3d.OpType.Add,
    "difference": manifold3d.OpType.Subtract,
    "intersection": manifold3d.OpType.Intersect,
}


def _solid(mesh: Mesh, name: str) -> manifold3d.Manifold:
    clean = weld(mesh)
    solid = manifold3d.Manifold(
        manifold3d.Mesh64(clean.vertices.astype(np.float64), clean.triangles.astype(np.uint64))
    )
    if solid.status() != manifold3d.Error.NoError or solid.is_empty():
        edges = open_edges(mesh)
        raise ToolError(
            f"The mesh of '{name}' is not a closed solid"
            + (f" ({edges} open edges)" if edges else "")
            + ". Repair it in the app first."
        )
    return solid


def mesh_of(solid: manifold3d.Manifold) -> Mesh | None:
    if solid.status() != manifold3d.Error.NoError:
        raise ToolError(f"The operation failed: {solid.status()}.")
    if solid.is_empty():
        return None
    made = solid.to_mesh64()
    return Mesh(np.array(made.vert_properties)[:, :3], np.array(made.tri_verts).astype(np.int64))


def union(parts: list[tuple[str, Mesh]], holes: list[tuple[str, Mesh]]) -> manifold3d.Manifold:
    """Named meshes as one solid, less the holes."""
    solid = manifold3d.Manifold.batch_boolean([_solid(m, n) for n, m in parts], OPERATIONS["union"])
    for name, mesh in holes:
        solid = solid - _solid(mesh, name)
    return solid


def cut(mesh: Mesh, name: str, normal: np.ndarray, distance: float) -> tuple[Mesh | None, Mesh | None]:
    """The pieces in front of and behind the plane of points p with p . normal = distance."""
    length = float(np.linalg.norm(normal))
    front, back = _solid(mesh, name).split_by_plane((normal / length).tolist(), distance / length)
    return mesh_of(front), mesh_of(back)


def combine(meshes: list[Mesh], names: list[str], operation: str) -> Mesh | None:
    if operation not in OPERATIONS:
        raise ToolError(f"operation must be one of {', '.join(OPERATIONS)}.")
    solids = [_solid(m, n) for m, n in zip(meshes, names, strict=True)]
    return mesh_of(manifold3d.Manifold.batch_boolean(solids, OPERATIONS[operation]))


def simplify(mesh: Mesh, name: str, tolerance: float) -> Mesh:
    return mesh_of(_solid(mesh, name).simplify(tolerance)) or mesh
