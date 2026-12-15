"""Pictures of a plate, drawn here with numpy: the models as they will be sliced, or the sliced lines."""

from __future__ import annotations

import struct
import zlib

import numpy as np

from .gcode import Toolpath
from .mesh import Mesh

WIDTH, HEIGHT, FINE = 900, 700, 2  # drawn at twice the size, then averaged
BACKGROUND = np.array([245, 246, 248]) / 255
# Direction the camera looks from, as (right, up, towards the camera) in plate coordinates.
VIEWS = {
    "top": np.eye(3),
    "front": np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], dtype=float),
    "right": np.array([[0, 1, 0], [0, 0, 1], [1, 0, 0]], dtype=float),
    "back": np.array([[-1, 0, 0], [0, 0, 1], [0, 1, 0]], dtype=float),
    "bottom": np.array([[1, 0, 0], [0, -1, 0], [0, 0, -1]], dtype=float),
}
_right = np.array([0.82, 0.57, 0.0]) / np.hypot(0.82, 0.57)
_towards = np.array([0.5, -0.72, 0.6]) / np.linalg.norm([0.5, -0.72, 0.6])
_right = np.cross([0, 0, 1], _towards) / np.linalg.norm(np.cross([0, 0, 1], _towards))
VIEWS["iso"] = np.array([_right, np.cross(_towards, _right), _towards])
OBJECT_COLOURS = ["#4C8DD6", "#E08A3C", "#58A868", "#B765B0", "#C8A13A", "#4FB0AE", "#D4646A", "#8C8F98"]
LINE_COLOURS = {
    "Outer wall": "#E8743B",
    "Inner wall": "#F2C14E",
    "Overhang wall": "#2E4DA7",
    "Sparse infill": "#B03A3A",
    "Internal solid infill": "#9A5CC6",
    "Top surface": "#E04848",
    "Bottom surface": "#5C66C6",
    "Bridge": "#4B86C2",
    "Internal Bridge": "#6FA7D6",
    "Gap infill": "#E6E6E6",
    "Support": "#46B05A",
    "Support interface": "#1F7A34",
    "Support transition": "#1F7A34",
    "Brim": "#2F5D3A",
    "Skirt": "#2F5D3A",
    "Prime tower": "#A9BCA0",
    "Ironing": "#F08A8A",
}


def rgb(colour: str) -> np.ndarray:
    return np.array([int(colour[i : i + 2], 16) for i in (1, 3, 5)]) / 255


class Canvas:
    def __init__(self, view: str, low: np.ndarray, high: np.ndarray):
        self.axes = VIEWS[view]
        self.size = (HEIGHT * FINE, WIDTH * FINE)
        corners = np.array([[(low, high)[i >> k & 1][k] for k in range(3)] for i in range(8)]) @ self.axes.T
        a, b = corners[:, :2].min(axis=0), corners[:, :2].max(axis=0)
        room = np.array([self.size[1], self.size[0]]) * 0.92
        self.scale = float((room / np.maximum(b - a, 1e-6)).min())
        self.middle = (a + b) / 2
        self.depth = np.full(self.size[0] * self.size[1], -np.inf)
        self.colour = np.tile(BACKGROUND, (self.size[0] * self.size[1], 1))

    def project(self, points: np.ndarray) -> np.ndarray:
        """Pixel column, pixel row and nearness in mm."""
        seen = points @ self.axes.T
        return np.column_stack(
            [
                (seen[:, 0] - self.middle[0]) * self.scale + self.size[1] / 2,
                self.size[0] / 2 - (seen[:, 1] - self.middle[1]) * self.scale,
                seen[:, 2],
            ]
        )

    def plot(self, spots: np.ndarray, colours: np.ndarray, dot: int = 1) -> None:
        """Paint projected points, the nearest winning."""
        for dx in range(dot):
            for dy in range(dot):
                x = (spots[:, 0] + dx - (dot - 1) / 2).astype(int)
                y = (spots[:, 1] + dy - (dot - 1) / 2).astype(int)
                ok = (x >= 0) & (y >= 0) & (x < self.size[1]) & (y < self.size[0])
                at, near = y[ok] * self.size[1] + x[ok], spots[ok, 2]
                np.maximum.at(self.depth, at, near)
                front = near >= self.depth[at]
                self.colour[at[front]] = colours if colours.ndim == 1 else colours[ok][front]

    def line(self, a, b, colour: np.ndarray, dot: int = 2) -> None:
        ends = np.array([a, b], dtype=float)
        n = int(np.linalg.norm(ends[1] - ends[0]) * self.scale) + 2
        points = ends[0] + (ends[1] - ends[0]) * np.linspace(0, 1, n)[:, None]
        self.plot(self.project(points), colour, dot)

    def bed(self, width: float, depth: float) -> None:
        for step in np.arange(0, width + 1e-6, 10):
            shade = 0.72 if round(step) % 50 == 0 else 0.87
            self.line((step, 0, -0.05), (step, depth, -0.05), np.full(3, shade), 2 if shade < 0.8 else 1)
        for step in np.arange(0, depth + 1e-6, 10):
            shade = 0.72 if round(step) % 50 == 0 else 0.87
            self.line((0, step, -0.05), (width, step, -0.05), np.full(3, shade), 2 if shade < 0.8 else 1)
        self.line((0, 0, -0.04), (width, 0, -0.04), rgb("#D03030"), 5)  # the front edge, along X
        self.line((0, 0, -0.04), (0, depth, -0.04), rgb("#2E9E45"), 5)  # the left edge, along Y

    def mesh(self, mesh: Mesh, colour: np.ndarray) -> None:
        for start in range(0, len(mesh.triangles), 500_000):
            self._triangles(mesh.vertices[mesh.triangles[start : start + 500_000]], colour)

    def _triangles(self, corners: np.ndarray, colour: np.ndarray) -> None:
        normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        size = np.linalg.norm(normal, axis=1)
        facing = normal @ self.axes[2]
        shown = (facing > 0) & (size > 0)
        corners, normal = corners[shown], normal[shown] / size[shown, None]
        light = self.axes.T @ (np.array([-0.35, 0.55, 0.76]))
        shade = 0.45 + 0.55 * np.clip(normal @ light, 0, 1)
        flat = self.project(corners.reshape(-1, 3)).reshape(-1, 3, 3)
        span = np.linalg.norm(flat[:, :, :2] - np.roll(flat, 1, axis=1)[:, :, :2], axis=2).max(axis=1)
        steps = np.ceil(span * 1.3).astype(int) + 1
        steps = np.where(steps > 8, 2 ** np.ceil(np.log2(steps)).astype(int), steps)
        for n in np.unique(steps):
            chosen = np.flatnonzero(steps == n)
            i, j = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij")
            keep = i + j <= n
            weights = np.column_stack([i[keep], j[keep], n - i[keep] - j[keep]]) / n
            block = max(1, 3_000_000 // len(weights))
            for k in range(0, len(chosen), block):
                some = chosen[k : k + block]
                spots = np.einsum("pc,tcx->tpx", weights, flat[some]).reshape(-1, 3)
                self.plot(spots, np.repeat(shade[some], len(weights))[:, None] * colour)

    def lines(self, starts: np.ndarray, ends: np.ndarray, colours: np.ndarray, width: float) -> None:
        """Lines of plastic `width` mm wide, shaded by their direction so that neighbours stand apart."""
        a, b = self.project(starts), self.project(ends)
        steps = np.ceil(np.linalg.norm((b - a)[:, :2], axis=1)).astype(int) + 1
        dot = max(1, min(12, round(width * self.scale)))
        block = np.cumsum(steps) // 4_000_000
        for number in range(int(block[-1]) + 1 if len(block) else 0):
            some = np.flatnonzero(block == number)
            count = steps[some]
            owner = np.repeat(some, count)
            first = np.repeat(np.cumsum(count) - count, count)
            t = (np.arange(len(owner)) - first) / np.maximum(1, steps[owner] - 1)
            self.plot(a[owner] + (b[owner] - a[owner]) * t[:, None], colours[owner], dot)

    def png(self, edges: bool) -> bytes:
        picture = self.colour.reshape(*self.size, 3)
        if edges:  # darken where the surface steps back, which gives the lines some relief
            depth = self.depth.reshape(self.size)
            known = np.where(np.isfinite(depth), depth, np.nan)
            step = np.zeros(self.size)
            for axis in (0, 1):
                for way in (1, -1):
                    with np.errstate(invalid="ignore"):
                        step = np.fmax(step, np.roll(known, way, axis) - known)
            picture = picture * (1 - 0.45 * np.clip(step / 0.6, 0, 1))[:, :, None]
        small = picture.reshape(HEIGHT, FINE, WIDTH, FINE, 3).mean(axis=(1, 3))
        pixels = (np.clip(small, 0, 1) * 255 + 0.5).astype(np.uint8)
        rows = np.hstack([np.zeros((HEIGHT, 1), np.uint8), pixels.reshape(HEIGHT, -1)]).tobytes()

        def chunk(name: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

        return (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6))
            + chunk(b"IEND", b"")
        )


def models(meshes: list[tuple[Mesh, str]], bed: np.ndarray, view: str, whole_bed: bool) -> bytes:
    """Draw (mesh, colour) pairs on the bed."""
    low = np.min([m.vertices.min(axis=0) for m, _ in meshes], axis=0)
    high = np.max([m.vertices.max(axis=0) for m, _ in meshes], axis=0)
    canvas = Canvas(view, *_frame(low, high, bed, whole_bed))
    if view != "bottom":
        canvas.bed(*bed)
    for mesh, colour in meshes:
        canvas.mesh(mesh, rgb(colour))
    return canvas.png(False)


def _frame(low, high, bed, whole_bed: bool) -> tuple[np.ndarray, np.ndarray]:
    low, high = np.minimum(low, [np.inf, np.inf, 0]), np.array(high, dtype=float)
    if whole_bed:
        return np.minimum(low, 0), np.maximum(high, [*bed, 0])
    return low - [2, 2, 0], high + [2, 2, 0]


def lines(
    t: Toolpath,
    bed: np.ndarray,
    view: str,
    whole_bed: bool,
    layers: tuple[int, int],
    filaments: list[str] | None = None,
) -> tuple[bytes, dict[str, str]]:
    """Draw the printed lines of layers (first, last), 0-based, coloured by line type, or with filaments (the
    colour of each slot, from slot 1) by the filament that prints them. Returns the picture and its key."""
    heights = np.array([*t.heights, 0.0])
    prints = (
        (t.kind > 0)
        & (t.push > 0)
        & t.direction[:, :2].any(axis=1)
        & (t.layer >= layers[0])
        & (t.layer <= layers[1])
    )
    prints &= np.isin(t.kind, [k for k, name in enumerate(t.kinds) if name not in ("Custom", "")])
    prints[0:1] = False
    rows = np.flatnonzero(prints)
    if not len(rows):
        return b"", {}
    starts, ends = t.ends[rows - 1].copy(), t.ends[rows].copy()
    starts[:, 2] = ends[:, 2] = heights[t.layer[rows]]
    if filaments is None:
        key = {t.kinds[k]: LINE_COLOURS.get(t.kinds[k], "#808080") for k in np.unique(t.kind[rows])}
        table = np.array([rgb(LINE_COLOURS.get(name, "#808080")) for name in t.kinds])
        colours = table[t.kind[rows]]
    else:
        used = np.unique(t.tool[rows])
        palette = [
            _colour(filaments[n]) if n < len(filaments) else "#808080" for n in range(int(used.max()) + 1)
        ]
        key = {f"filament {n + 1}": palette[n] for n in used}
        colours = np.array([rgb(c) for c in palette])[t.tool[rows]]
    run = ends[:, :2] - starts[:, :2]
    angle = np.abs(np.arctan2(run[:, 1], run[:, 0]))
    tone = 0.86 + 0.14 * np.abs(np.cos(angle - 0.6))
    colours = colours * tone[:, None]
    body = ends if whole_bed else ends[~np.isin(t.kind[rows], _named(t, "Skirt", "Prime tower"))]
    body = body if len(body) else ends
    canvas = Canvas(view, *_frame(body.min(axis=0), body.max(axis=0), bed, whole_bed))
    if view != "bottom":
        canvas.bed(*bed)
    canvas.lines(starts, ends, colours, 0.42)
    return canvas.png(True), key


def _colour(text: str) -> str:
    """#RRGGBB out of a slot's colour, which may carry alpha (#RRGGBBAA) or be missing."""
    return text[:7].upper() if len(text) >= 7 and text.startswith("#") else "#808080"


def _named(t: Toolpath, *names: str) -> list[int]:
    return [k for k, name in enumerate(t.kinds) if name in names]
