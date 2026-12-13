# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy>=1.26", "manifold3d>=3.2"]
# ///
"""Split a painted model into parts of one colour, with a peg and a hole to press them together.

  uv run split_by_colour.py borders model.3mf [--object N]
      List the borders between colours: centre, normal, how far each one strays from a plane, and radius.

  uv run split_by_colour.py cut model.3mf --point X Y Z --normal X Y Z --out FOLDER [--object N]
      [--peg square|round|none] [--size 5] [--height 3] [--clearance 0.1] [--wall 0.84] [--names base top]
      [--overwrite]
      Cut along the plane, only inside the outline nearest to the point: other places the plane goes through stay
      whole. The base gets the peg, the top gets the hole, and the fit is checked. FOLDER/NAME.stl keeps the
      position of the model, for the next cut. FOLDER/bed_NAME.stl is the one to print: the top lies on its cut.

The normal points to the part that comes off (the top). If that is the wrong side, change its three signs. Lengths are
in mm and the clearance is per side. The parts come out without paint. The model is never
replaced.
"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

import manifold3d as m3
import numpy as np

ROOF = 0.8  # least plastic above the hole
DEEPER = 0.4  # the hole goes this much deeper than the peg
SLIT = 0.002  # thickness of the cut
STL = np.dtype([("normal", "<f4", 3), ("corners", "<f4", (3, 3)), ("attribute", "<u2")])


def attribute(tag: str, name: str) -> str:
    found = re.search(rf'\b{name}="([^"]*)"', tag)
    return found[1] if found else ""


def matrix(tag: str) -> np.ndarray:
    """The transform of a 3MF tag: three rows of rotation and scale, then the position."""
    text = attribute(tag, "transform")
    if not text:
        return np.vstack([np.eye(3), np.zeros(3)])
    return np.array([float(x) for x in text.split()]).reshape(4, 3)


def part_kinds(settings: str, number: str) -> dict[str, str]:
    """What each part of an object is to the slicer: normal_part, modifier_part, support_blocker..."""
    body = re.search(rf'<object\b[^>]*\bid="{re.escape(number)}".*?</object>', settings, re.DOTALL)
    parts = re.findall(r"<part\b[^>]*>", body[0]) if body else []
    return {attribute(part, "id"): attribute(part, "subtype") for part in parts}


def read_3mf(path: str, index: int) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Corners, triangles and paint code of each triangle of one object, as it stands on the plate."""
    corners, triangles, paint = [], [], []
    with zipfile.ZipFile(path) as archive:

        def text(name: str) -> str:
            return archive.read(name.lstrip("/")).decode("utf-8", "replace")

        def collect(document: str, number: str, placements: list[np.ndarray]) -> None:
            body = re.search(rf'<object\b[^>]*\bid="{re.escape(number)}".*?</object>', document, re.DOTALL)
            if not body:
                sys.exit(f"object {number} is missing in {path}")
            for component in re.findall(r"<component\b[^>]*>", body[0]):
                kind = kinds.get(attribute(component, "objectid")) if number == whole else None
                if kind == "negative_part":
                    sys.exit(
                        "the object has a part that is a hole: make it real with part_boolean, export, and cut that"
                    )
                if kind not in (None, "", "normal_part"):
                    continue  # a modifier or a support blocker is no plastic
                other = attribute(component, "p:path")
                collect(
                    text(other) if other else document,
                    attribute(component, "objectid"),
                    [matrix(component), *placements],
                )
            points = re.findall(r"<vertex\b[^>]*>", body[0])
            if not points:
                return
            placed = np.array([[float(attribute(p, axis)) for axis in "xyz"] for p in points])
            for placement in placements:
                placed = placed @ placement[:3] + placement[3]
            faces = re.findall(r"<triangle\b[^>]*>", body[0])
            so_far = sum(map(len, corners))
            corners.append(placed)
            numbers = np.array([[int(attribute(f, v)) for v in ("v1", "v2", "v3")] for f in faces])
            if np.prod([np.linalg.det(placement[:3]) for placement in placements]) < 0:
                numbers = numbers[:, ::-1]  # mirrored: without this the mesh would be inside out
            triangles.append(numbers + so_far)
            paint.extend(attribute(f, "paint_color") for f in faces)

        root = text("3D/3dmodel.model")
        items = re.findall(r"<item\b[^>]*>", root)
        if not 0 <= index < len(items):
            sys.exit(f"the file has {len(items)} object(s), counted from 0")
        whole = attribute(items[index], "objectid")
        settings = "Metadata/model_settings.config"
        kinds = part_kinds(text(settings), whole) if settings in archive.namelist() else {}
        collect(root, whole, [matrix(items[index])])
    if not corners:
        sys.exit("the object has no mesh")
    return np.vstack(corners), np.vstack(triangles), paint


def read_stl(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    data = Path(path).read_bytes()
    if len(data) >= 84 and len(data) == 84 + 50 * int.from_bytes(data[80:84], "little"):
        corners = np.frombuffer(data, STL, offset=84)["corners"].astype(float).reshape(-1, 3)
    else:
        corners = np.array(re.findall(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data), dtype=float).reshape(-1, 3)
    return corners, np.arange(len(corners)).reshape(-1, 3)


def write_stl(path: Path, corners: np.ndarray, triangles: np.ndarray) -> None:
    table = np.zeros(len(triangles), STL)
    table["corners"] = corners[triangles]
    path.write_bytes(b"\0" * 80 + len(triangles).to_bytes(4, "little") + table.tobytes())


def weld(corners: np.ndarray, triangles: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Join equal corners. Also returns which triangles were kept: flat ones are dropped."""
    _, first, joined = np.unique(np.round(corners, 5), axis=0, return_index=True, return_inverse=True)
    triangles = joined.reshape(-1)[triangles]
    a, b, c = triangles.T
    kept = (a != b) & (b != c) & (c != a)
    return corners[first], triangles[kept], kept


def closed(path: Path) -> bool:
    _, triangles, _ = weld(*read_stl(path))
    edges = np.sort(np.vstack([triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]]), axis=1)
    return bool((np.unique(edges, axis=0, return_counts=True)[1] % 2 == 0).all())


def filament(code: str) -> int | None:
    """Filament slot of a triangle painted in one colour, 0 if unpainted; None if the paint divides it."""
    if code in ("", "4", "8"):
        return {"": 0, "4": 1, "8": 2}[code]
    return int(code[0], 16) + 3 if re.fullmatch(r"[0-9A-Fa-f]C", code) else None


def fill_divided(slots: list[int | None], edges: dict[tuple[int, int], list[int]]) -> None:
    """Give each triangle the paint divides the colour of a neighbour."""
    divided = [i for i, slot in enumerate(slots) if slot is None]
    beside = defaultdict(list)
    wanted = set(divided)
    for sharing in edges.values():
        for i in wanted.intersection(sharing):
            beside[i] += [j for j in sharing if j != i]
    while divided:
        found = {i: next((slots[j] for j in beside[i] if slots[j] is not None), None) for i in divided}
        found = {i: slot for i, slot in found.items() if slot is not None}
        if not found:
            return
        for i, slot in found.items():
            slots[i] = slot
        divided = [i for i in divided if i not in found]


def borders(args: argparse.Namespace) -> None:
    corners, triangles, paint = read_3mf(args.model, args.object)
    corners, triangles, kept = weld(corners, triangles)
    slots = [filament(code) for code, keep in zip(paint, kept, strict=True) if keep]
    edges = defaultdict(list)
    for i, (a, b, c) in enumerate(triangles.tolist()):
        for edge in ((a, b), (b, c), (c, a)):
            edges[tuple(sorted(edge))].append(i)
    divided = slots.count(None)
    fill_divided(slots, edges)
    counts = {str(slot): count for slot, count in Counter(slots).items()}
    print(f"triangles per filament (0 = the object's own): {counts}; divided by the paint: {divided}")

    parent = {}

    def root(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    lines = []
    for edge, sharing in edges.items():
        pair = tuple(sorted({slots[i] for i in sharing} - {None}))
        if len(pair) == 2:
            lines.append((edge, pair))
            parent[root((edge[0], *pair))] = root((edge[1], *pair))
    groups = defaultdict(set)
    for edge, pair in lines:
        groups[pair, root((edge[0], *pair))] |= set(edge)
    if not groups:
        print("no painted border. If each colour already is a part of its own, use object_split")
        return
    print("filaments | points | centre | normal | off the plane, rms / most | radius")
    ordered = sorted(groups.items(), key=lambda group: -len(group[1]))
    for (pair, _), points in ordered[:12]:
        if len(points) < 3:
            continue
        line = corners[list(points)]
        centre = line.mean(axis=0)
        normal = np.linalg.svd(line - centre, full_matrices=False)[2][2]
        normal = normal if normal[2] >= 0 else -normal
        off = (line - centre) @ normal
        radius = np.linalg.norm(line - centre, axis=1).max()
        print(
            f"{pair[0]}-{pair[1]} | {len(line)} | {centre.round(2).tolist()} | {normal.round(3).tolist()} | "
            f"{off.std():.2f} / {abs(off).max():.2f} | {radius:.1f}"
        )
    if len(ordered) > 12:
        print(f"and {len(ordered) - 12} smaller ones")
    print("Up to about 0.3 rms is flat enough to cut. Otherwise try a plane along the nearest crease.")


def solid(corners: np.ndarray, triangles: np.ndarray, name: str) -> m3.Manifold:
    try:
        shape = m3.Manifold(m3.Mesh64(np.asarray(corners, float), np.asarray(triangles, np.uint64)))
        sound = shape.status() == m3.Error.NoError and not shape.is_empty()
    except Exception:  # noqa: BLE001 (the type of the error depends on the version of manifold3d)
        sound = False
    if not sound:
        sys.exit(f"{name}: the mesh is not a closed solid. Repair it in the slicer first")
    if shape.volume() <= 0:
        sys.exit(f"{name}: the mesh is inside out")
    return shape


def mesh(shape: m3.Manifold) -> tuple[np.ndarray, np.ndarray]:
    raw = shape.to_mesh64()
    return np.array(raw.vert_properties)[:, :3], np.array(raw.tri_verts).astype(np.int64)


def widest_place(face: m3.CrossSection) -> tuple[np.ndarray, float]:
    """Centre and radius of about the largest circle that fits in the face."""
    outlines = [np.asarray(outline) for outline in face.to_polygons()]
    start = np.vstack(outlines)
    end = np.vstack([np.roll(outline, -1, axis=0) for outline in outlines])
    run = end - start

    def room(spots: np.ndarray) -> np.ndarray:
        """Distance to the outline, negative outside."""
        share = ((spots[:, None] - start) * run).sum(axis=2) / np.maximum((run * run).sum(axis=1), 1e-18)
        nearest = start + np.clip(share, 0, 1)[..., None] * run
        distance = np.linalg.norm(spots[:, None] - nearest, axis=2).min(axis=1)
        crosses = (start[:, 1] > spots[:, None, 1]) != (end[:, 1] > spots[:, None, 1])
        with np.errstate(divide="ignore", invalid="ignore"):
            x = start[:, 0] + (spots[:, None, 1] - start[:, 1]) * run[:, 0] / run[:, 1]
        inside = (crosses & (spots[:, None, 0] < x)).sum(axis=1) % 2 == 1
        return np.where(inside, distance, -distance)

    low, high = start.min(axis=0), start.max(axis=0)
    for _ in range(4):
        spots = np.stack(np.meshgrid(*np.linspace(low, high, 31).T), axis=-1).reshape(-1, 2)
        rooms = room(spots)
        best, step = spots[rooms.argmax()], (high - low) / 15
        low, high = best - step, best + step
    return best, float(rooms.max())


def along(normal: list[float], point: list[float]) -> np.ndarray:
    """The 3 x 4 matrix from the plane's own coordinates, with Z along the normal, to the model's."""
    z = np.array(normal, float)
    if not np.linalg.norm(z):
        sys.exit("the normal has no direction")
    z /= np.linalg.norm(z)
    x = np.cross(z, [0, 1, 0] if abs(z[1]) < 0.9 else [1, 0, 0])
    x /= np.linalg.norm(x)
    return np.column_stack([x, np.cross(z, x), z, np.array(point, float)])


def separate(shape: m3.Manifold) -> tuple[m3.Manifold, m3.Manifold, m3.CrossSection]:
    """Cut at Z 0, inside the outline nearest to the origin. Returns the base, the top and the face of the cut."""
    outlines = shape.slice(0).decompose()
    if not outlines:
        sys.exit("the plane does not go through the model: check the point and the normal")

    def away(outline: m3.CrossSection) -> float:
        if (m3.CrossSection.square([0.01, 0.01], True) ^ outline).area() > 0:
            return 0.0
        return min(np.linalg.norm(p) for polygon in outline.to_polygons() for p in np.asarray(polygon))

    face = min(outlines, key=away)
    if away(face) > 5:
        sys.exit(f"the nearest cut is {away(face):.1f} mm from the point: check the point and the normal")
    slit = m3.Manifold.extrude(face.offset(0.005), SLIT).translate([0, 0, -SLIT / 2])
    pieces = (shape - slit).decompose()
    probe = m3.Manifold.extrude(face, 0.05).translate([0, 0, SLIT])
    top = max(pieces, key=lambda piece: (piece ^ probe).volume())
    rest = [piece for piece in pieces if piece is not top]
    base = m3.Manifold.batch_boolean(rest or [m3.Manifold()], m3.OpType.Add)
    if (base ^ probe.translate([0, 0, -0.05 - 2 * SLIT])).volume() < 1e-6:
        sys.exit(
            "the parts still touch somewhere else, so this cut does not separate them: look at the other borders"
        )
    return base, top, face


def add_peg(
    base: m3.Manifold, top: m3.Manifold, face: m3.CrossSection, centre: np.ndarray, args: argparse.Namespace
) -> tuple[m3.Manifold, m3.Manifold]:
    def outline(size: float) -> m3.CrossSection:
        if args.peg == "square":
            shape = m3.CrossSection.square([size, size], True)
        else:
            shape = m3.CrossSection.circle(size / 2, 64)
        return shape.translate(centre.tolist())

    opening = outline(args.size + 2 * args.clearance)
    if (opening.offset(args.wall, m3.JoinType.Miter) - face).area() > 0.01:
        sys.exit(
            f"a {args.size:g} mm peg does not fit with {args.wall:g} mm of wall around it: use a smaller --size"
        )
    depth = args.height + DEEPER
    roof = m3.Manifold.extrude(opening, ROOF).translate([0, 0, depth])
    if (roof - top).volume() > 0.01:
        sys.exit(
            f"a {args.height:g} mm peg leaves less than {ROOF} mm above the hole: use a smaller --height"
        )
    bevel = min(0.5, args.size / 5, args.height / 3)
    shaft = m3.Manifold.extrude(outline(args.size), args.height - bevel + 0.5).translate([0, 0, -0.5])
    rings = []
    for size, z in ((args.size, args.height - bevel), (args.size - 2 * bevel, args.height)):
        ring = np.vstack(outline(size).to_polygons())
        rings.append(np.column_stack([ring, np.full(len(ring), z)]))
    tip = m3.Manifold.hull_points(np.vstack(rings))
    hole = m3.Manifold.extrude(opening, depth + 0.5).translate([0, 0, -0.5])
    return base + shaft + tip, top - hole


def cut(args: argparse.Namespace) -> None:
    numbers = [*args.point, *args.normal, args.size, args.height, args.clearance, args.wall]
    if not np.isfinite(numbers).all():
        sys.exit("the measures must be ordinary numbers")
    if min(args.size, args.height) <= 0 or min(args.clearance, args.wall) < 0:
        sys.exit("--size and --height must be above 0, --clearance and --wall 0 or more")
    if any(re.search(r'[\\/:*?"<>|]', name) or not name.strip(". ") for name in args.names):
        sys.exit("--names takes two plain names, not a path")
    folder, model = Path(args.out), Path(args.model)
    if folder.exists() and not folder.is_dir():
        sys.exit(f"--out must be a folder, and {folder} is a file")
    targets = [folder / f"{prefix}{name}.stl" for name in args.names for prefix in ("", "bed_")]
    taken = [target for target in targets if target.exists()]
    twice = len({target.name.casefold() for target in targets}) < len(targets)
    if twice or (model.exists() and any(target.samefile(model) for target in taken)):
        sys.exit("these --names would write one file over another: choose others")
    if taken and not args.overwrite:
        there = ", ".join(target.name for target in taken)
        sys.exit(f"{folder} already has {there}: choose other --names, or add --overwrite")

    if args.model.lower().endswith(".3mf"):
        corners, triangles, _ = read_3mf(args.model, args.object)
    else:
        corners, triangles = read_stl(args.model)
    corners, triangles, _ = weld(corners, triangles)
    place = along(args.normal, args.point)
    whole = solid(corners, triangles, args.model)
    base, top, face = separate(whole.transform(np.linalg.inv(np.vstack([place, [0, 0, 0, 1]]))[:3]))

    x0, y0, x1, y1 = face.bounds()
    centre, radius = widest_place(face)
    fits = max(0.0, 2 * (radius - args.wall - args.clearance))
    print(
        f"face of the cut: {x1 - x0:.1f} x {y1 - y0:.1f} mm, {face.area():.1f} mm2. Widest round peg: {fits:.1f} mm"
    )
    if args.peg == "none":
        print(
            f"volume: {whole.volume():.1f} mm3 before, {base.volume() + top.volume():.1f} mm3 in the two parts"
        )
    else:
        base, top = add_peg(base, top, face, centre, args)

    for name, part in zip(args.names, (base, top), strict=True):
        if len(part.decompose()) > 1:
            print(
                f"WARNING: {name} is in {len(part.decompose())} loose pieces. If one has another colour, cut it first"
            )
    travel = np.linspace(0.02, top.bounding_box()[5] + args.height + 1, 40)
    overlap, lift = max(((top.translate([0, 0, z]) ^ base).volume(), z) for z in travel)
    if overlap < 0.05:
        print("the top goes straight in, nothing in the way")
    else:
        print(f"WARNING: {overlap:.2f} mm3 in the way with the top {lift:.1f} mm up. It won't go straight in")
    if top.bounding_box()[2] < -0.1:
        below = -top.bounding_box()[2]
        print(
            f"WARNING: {args.names[1]} reaches {below:.1f} mm below its cut, so it won't lie flat: use supports"
        )

    folder.mkdir(parents=True, exist_ok=True)
    for name, part in zip(args.names, (base, top), strict=True):
        write_stl(folder / f"{name}.stl", *mesh(part.transform(place)))
        corners, triangles = mesh(part if part is top else part.transform(place))
        corners = corners - corners.min(axis=0)
        write_stl(folder / f"bed_{name}.stl", corners, triangles)
        size = " x ".join(f"{side:.2f}" for side in corners.max(axis=0))
        sound = "closed" if closed(folder / f"bed_{name}.stl") else "NOT CLOSED"
        print(f"{name}: {size} mm, {part.volume():.1f} mm3, {sound}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, run in (("borders", borders), ("cut", cut)):
        command = commands.add_parser(name)
        command.set_defaults(run=run)
        command.add_argument("model", help="a .3mf project, or for cut also an .stl")
        command.add_argument("--object", type=int, default=0, help="counted from 0")
    command.add_argument("--point", type=float, nargs=3, required=True, metavar=("X", "Y", "Z"))
    command.add_argument("--normal", type=float, nargs=3, required=True, metavar=("X", "Y", "Z"))
    command.add_argument("--out", required=True, help="folder for the parts")
    command.add_argument("--peg", choices=["square", "round", "none"], default="square")
    command.add_argument("--size", type=float, default=5, help="side or diameter of the peg")
    command.add_argument("--height", type=float, default=3, help="of the peg")
    command.add_argument("--clearance", type=float, default=0.1, help="gap on each side of the peg")
    command.add_argument("--wall", type=float, default=0.84, help="least wall around the hole, at the cut")
    command.add_argument("--names", nargs=2, default=["base", "top"], metavar=("BASE", "TOP"))
    command.add_argument(
        "--overwrite", action="store_true", help="replace parts that are already in the folder"
    )
    args = parser.parse_args()
    try:
        args.run(args)
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as error:
        sys.exit(f"{args.model}: {error}")


if __name__ == "__main__":
    main()
