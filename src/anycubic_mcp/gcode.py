"""Read the numbers out of G-code written by Anycubic Slicer Next."""

from __future__ import annotations

import itertools
import math
import mmap
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .errors import ToolError

_HEAD, _TAIL = 64 << 10, 1 << 20
_DURATION = re.compile(r"(\d+)([dhms])")
_NUMBER = re.compile(r"-?(\d+\.?\d*|\.\d+)$")
_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def seconds(text: str) -> int:
    return sum(int(n) * _SECONDS[u] for n, u in _DURATION.findall(text))


def _ends(path: Path) -> tuple[str, str]:
    with open(path, "rb") as f:
        head = f.read(_HEAD)
        f.seek(max(0, path.stat().st_size - _TAIL))
        return head.decode("utf-8", "replace"), f.read().decode("utf-8", "replace")


def summary(path: Path) -> dict[str, Any]:
    """Times, filament and layers as the slicer states them in the file."""
    head, tail = _ends(path)

    def find(pattern: str, text: str = tail) -> str | None:
        # The last one: at every filament change the slicer writes the time so far in the same words.
        found = re.findall(pattern, text, re.MULTILINE)
        return found[-1].strip() if found else None

    normal = find(r"^; estimated printing time \(normal mode\) = (.*)$")
    layers = find(r"^; total layer number: (\d+)", head)
    if not normal or not layers:
        raise ToolError("The slicer wrote G-code without its usual estimates; it may be incomplete.")
    result: dict[str, Any] = {"time": normal, "time_s": seconds(normal)}
    for mode in ("sport", "silent"):
        if text := find(rf"^; estimated printing time \({mode} mode\) = (.*)$"):
            result[f"{mode}_time"], result[f"{mode}_time_s"] = text, seconds(text)
    grams = [float(v) for v in (find(r"^; filament used \[g\] = (.*)$") or "0").split(",")]
    metres = [float(v) / 1000 for v in (find(r"^; filament used \[mm\] = (.*)$") or "0").split(",")]
    result |= {"filament_g": round(sum(grams), 2), "filament_m": round(sum(metres), 2), "layers": int(layers)}
    if len(grams) > 1:
        result["filaments"] = [
            {"slot": i + 1, "g": g, "m": round(m, 2)}
            for i, (g, m) in enumerate(zip(grams, metres, strict=False))
        ]
    if changes := int(find(r"^; total filament change = (\d+)$") or 0):
        result["filament_changes"] = changes
    result = _filament_use(path) | result
    if height := find(r"^; max_z_height: ([\d.]+)", head):
        result["max_z"] = float(height)
    if count := find(r"^; model_instances: (\d+)", head):
        result["instances"] = int(count)
    return result


MOST_STRETCHES = 20
_EVENT = re.compile(rb"^(?:T(\d+)|EXCLUDE_OBJECT_(START|END)(?: NAME=(\S+))?)", re.MULTILINE)


def _filament_use(path: Path) -> dict[str, Any]:
    """Which filament prints what, in order. The slicer states no changes when objects print one by one, and leaves
    the purge between two of them out of its weights."""
    order: list[dict[str, Any]] = []
    objects: dict[str, set[int]] = {}
    between: list[tuple[int, int]] = []  # changes from one object to another
    slot, current, last, pending = None, None, None, None
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        for event in _EVENT.finditer(data):
            if event[1] is not None:
                new = int(event[1]) + 1
                if new == slot:
                    continue
                if slot is not None:
                    pending = (slot, new)
                slot = new
                order.append({"slot": slot, "objects": []})
                name = current
            elif event[2] == b"END":
                current = None
                continue
            else:
                name = current = (event[3] or b"").decode("utf-8", "replace")
                if pending and last not in (None, name):
                    between.append(pending)
                pending, last = None, name
            if name and slot is not None:
                objects.setdefault(name, set()).add(slot)
                if name not in order[-1]["objects"]:
                    order[-1]["objects"].append(name)
    if len(order) < 2:
        return {}
    result: dict[str, Any] = {"filament_changes": len(order) - 1, "filament_order": order[:MOST_STRETCHES]}
    result["object_filaments"] = {name: sorted(slots) for name, slots in objects.items()}
    used = config(path)
    if between and used.get("print_sequence") == "by object":
        try:
            flush = [float(v) for v in used["flush_volumes_matrix"].split(",")]
            density = [float(v) for v in used["filament_density"].split(",")]
            share = float(used["flush_multiplier"]) / 1000
            purge = sum(flush[(a - 1) * len(density) + b - 1] * density[b - 1] * share for a, b in between)
            result["purge_between_objects_g"] = round(purge, 2)
        except (KeyError, ValueError, IndexError):
            pass
    return result


def config(path: Path) -> dict[str, str]:
    """The settings the slicer says it used."""
    tail = _ends(path)[1]
    start = tail.find("; CONFIG_BLOCK_START")
    return dict(re.findall(r"^; ([a-z]\w*) = (.*?)\r?$", tail[max(start, 0) :], re.MULTILINE))


@dataclass
class Toolpath:
    """Every move of a G-code file, one row each."""

    ends: np.ndarray  # (n, 3): where each move ends; it starts where the one before ended
    length: np.ndarray  # mm along the path, or of filament for a move that only pushes or pulls it
    speed: np.ndarray  # nominal, mm/s
    acceleration: np.ndarray
    corner: np.ndarray  # how much the speed along an axis may jump at a corner, mm/s
    direction: np.ndarray  # (n, 4): share of the speed on X, Y, Z and E
    push: np.ndarray  # mm of filament
    kind: np.ndarray  # index into kinds
    layer: np.ndarray  # -1 before the first
    tool: np.ndarray  # filament slot, 0-based
    kinds: list[str]
    heights: list[float]  # Z of each layer
    marks: list[tuple[int, float]]  # (moves so far, seconds left as the slicer says)


TRAVEL = "Travel"
IDLE = "Filament change"  # time the slicer counts where the file has no moves
_SO_FAR = re.compile(r"; estimated printing time \(normal mode\) = .* = ([\d.]+)$")


def toolpath(path: Path) -> Toolpath:
    ends, length, speeds, accelerations, corners, directions = [], [], [], [], [], []
    pushes, kinds, layers, tools, marks, heights = [], [], [], [], [], []
    names: dict[str, int] = {TRAVEL: 0}
    x = y = z = e_last = 0.0
    speed, printing, travelling, corner = 60.0, 5000.0, 5000.0, 10.0
    most = [500.0, 500.0, 20.0, 100.0]
    kind, layer, tool, relative = 0, -1, 0, False
    with open(path, encoding="utf-8", errors="replace") as lines:
        for line in lines:
            first = line[0]
            if first == ";":
                if line.startswith(";TYPE:"):
                    kind = names.setdefault(line[6:].strip(), len(names))
                elif line.startswith(";LAYER_CHANGE"):
                    layer += 1
                    heights.append(0.0)
                elif line.startswith(";Z:") and heights:
                    heights[-1] = float(line[3:])
                elif marks and (so_far := _SO_FAR.match(line.rstrip())):
                    marks.append((len(length), marks[0][1] - float(so_far[1])))
                continue
            code = line[:3]
            if code in ("G1 ", "G0 ", "G2 ", "G3 "):
                nx, ny, nz, e, i, j = x, y, z, None, 0.0, 0.0
                for word in line.split(";", 1)[0].split()[1:]:
                    letter, number = word[0], word[1:]
                    if letter == "X":
                        nx = float(number)
                    elif letter == "Y":
                        ny = float(number)
                    elif letter == "Z":
                        nz = float(number)
                    elif letter == "E":
                        e = float(number)
                    elif letter == "F":
                        speed = float(number) / 60 or speed
                    elif letter == "I":
                        i = float(number)
                    elif letter == "J":
                        j = float(number)
                push = 0.0
                if e is not None:
                    push = e if relative else e - e_last
                    e_last = e
                dx, dy, dz = nx - x, ny - y, nz - z
                far = math.sqrt(dx * dx + dy * dy + dz * dz)
                if code in ("G2 ", "G3 "):
                    far = math.hypot(_arc(x, y, nx, ny, i, j, code == "G2 "), dz)
                x, y, z = nx, ny, nz
                prints = push > 0 and far > 0
                if far:
                    way = (dx / far, dy / far, dz / far, push / far)
                elif push:
                    far, way = abs(push), (0.0, 0.0, 0.0, math.copysign(1.0, push))
                else:
                    continue
                limit = speed
                for share, top in zip(way, most, strict=True):
                    if share and abs(share) * limit > top:
                        limit = top / abs(share)
                ends.append((nx, ny, nz))
                length.append(far)
                speeds.append(limit)
                accelerations.append(printing if prints else travelling)
                corners.append(corner)
                directions.append(way)
                pushes.append(push)
                # Pushing and pulling filament on the spot counts for the line type, as in the app.
                kinds.append(0 if not prints and (dx or dy or dz) else kind)
                layers.append(layer)
                tools.append(tool)
            elif first == "T" and (change := re.match(r"T(\d+)", line)):
                tool = int(change[1])
            elif code == "M73" and (mark := re.search(r"NormalR([\d.]+)s", line)):
                marks.append((len(length), float(mark[1])))
            elif code == "M20":
                words = {
                    w[0]: float(w[1:]) for w in line.split(";", 1)[0].split()[1:] if _NUMBER.match(w[1:])
                }
                if line.startswith("M204"):
                    both = words.get("S")
                    printing = both or words.get("P", printing)
                    travelling = both or words.get("T", travelling)
                elif line.startswith("M203"):
                    most = [words.get(axis) or top for axis, top in zip("XYZE", most, strict=True)]
                elif line.startswith("M205"):
                    corner = words.get("X") or corner
            elif line.startswith("SET_VELOCITY_LIMIT"):
                if found := re.search(r"SQUARE_CORNER_VELOCITY=([\d.]+)", line):
                    corner = float(found[1]) or corner
            elif code == "M83":
                relative = True
            elif code == "M82":
                relative = False
            elif code == "G92" and (reset := re.search(r"E([-\d.]+)", line)):
                e_last = float(reset[1])
    return Toolpath(
        np.array(ends, dtype=float).reshape(-1, 3),
        np.array(length, dtype=float),
        np.array(speeds, dtype=float),
        np.array(accelerations, dtype=float),
        np.array(corners, dtype=float),
        np.array(directions, dtype=float).reshape(-1, 4),
        np.array(pushes, dtype=float),
        np.array(kinds, dtype=int),
        np.array(layers, dtype=int),
        np.array(tools, dtype=int),
        list(names),
        heights,
        marks,
    )


def _durations(t: Toolpath) -> np.ndarray:
    """Seconds of each move, speeding up and slowing down within the acceleration and corner limits."""
    n = len(t.length)
    if not n:
        return np.zeros(0)
    slower = np.minimum(t.speed[:-1], t.speed[1:])
    jump = np.abs(t.direction[1:, :3] - t.direction[:-1, :3]).max(axis=1) * slower
    corner = t.corner[1:]
    through = slower * np.where(jump > corner, corner / np.maximum(jump, 1e-12), 1.0)
    ends = np.concatenate([[0.0], through**2, [0.0]]).tolist()  # squared speed between moves
    gain = (2 * t.acceleration * t.length).tolist()
    for i in range(n - 1, -1, -1):
        ends[i] = min(ends[i], ends[i + 1] + gain[i])
    for i in range(n):
        ends[i + 1] = min(ends[i + 1], ends[i] + gain[i])
    square = np.array(ends)
    start, stop = square[:-1], square[1:]
    peak = np.minimum(t.speed**2, (start + stop) / 2 + t.acceleration * t.length)
    peak = np.maximum(peak, np.maximum(start, stop))
    top = np.sqrt(peak)
    steady = np.maximum(0.0, t.length - (2 * peak - start - stop) / (2 * t.acceleration))
    return (2 * top - np.sqrt(start) - np.sqrt(stop)) / t.acceleration + steady / np.maximum(top, 1e-9)


def breakdown(path: Path) -> dict[str, Any]:
    """Time and filament per line type, and time per layer.

    The moves are timed with their acceleration, then each stretch between two progress marks (M73, which
    carry the slicer's own remaining seconds) is scaled to the time the slicer gives it."""
    t = toolpath(path)
    seconds_ = _durations(t)
    so_far = np.concatenate([[0.0], np.cumsum(seconds_)])
    marks = [*t.marks, (len(seconds_), 0.0)]
    idle = 0.0
    waits = []
    for (a, left), (b, then) in itertools.pairwise(marks):
        if so_far[b] > so_far[a] and left > then:
            seconds_[a:b] *= (left - then) / (so_far[b] - so_far[a])
        elif a == b and 0 < a < len(t.layer) and left > then:
            waits.append((t.layer[a - 1], left - then))
            idle += left - then
    prints = t.kind > 0
    count = len(t.kinds)
    time_ = np.bincount(t.kind, seconds_, count)
    far = np.bincount(t.kind, np.where(t.direction[:, :3].any(axis=1), t.length, 0), count)
    # Filament pulled back and pushed again on the spot is no extra material, so only lines count.
    lines = prints & (t.push > 0) & t.direction[:, :3].any(axis=1)
    stated = summary(path)
    slots = stated.get("filaments") or [{"g": stated["filament_g"], "m": stated["filament_m"]}]
    per_mm = np.array([s["g"] / s["m"] / 1000 if s["m"] else 0.0 for s in slots])
    tool = np.minimum(t.tool[lines], len(slots) - 1)
    grams = np.bincount(t.kind[lines], t.push[lines] * per_mm[tool], count)
    inside = t.layer >= 0
    per_layer = np.bincount(t.layer[inside], seconds_[inside], len(t.heights))
    for layer, wait in waits:
        if layer >= 0:
            per_layer[layer] += wait
    total = time_.sum() + idle or 1.0
    purged = max(0.0, stated["filament_g"] - float(grams.sum())) if "filament_changes" in stated else 0.0
    if "purge_between_objects_g" in stated:
        if all(len(slots) == 1 for slots in stated["object_filaments"].values()):
            purged = 0.0  # no change the slicer weighs
        purged += stated["purge_between_objects_g"]
    rows = [
        (t.kinds[k], float(time_[k]), float(far[k]), float(grams[k])) for k in range(count) if time_[k] > 0
    ]
    if idle or purged:
        rows.append((IDLE, idle, 0.0, purged))
    return {
        "features": [
            {
                "type": name,
                "time_s": round(time),
                "share_pct": round(float(100 * time / total), 1),
                "length_m": round(length / 1000, 2),
                "filament_g": round(weight, 2),
            }
            for name, time, length, weight in sorted(rows, key=lambda row: -row[1])
        ],
        "layers": [
            {"layer": n + 1, "z": z, "time_s": round(float(per_layer[n]), 1)} for n, z in enumerate(t.heights)
        ],
        "scaled_to_slicer_time": len(t.marks) > 1,
    }


def _arc(x: float, y: float, nx: float, ny: float, i: float, j: float, clockwise: bool) -> float:
    radius = math.hypot(i, j)
    if not radius:
        return math.hypot(nx - x, ny - y)
    start = math.atan2(-j, -i)
    end = math.atan2(ny - y - j, nx - x - i)
    angle = (start - end if clockwise else end - start) % (2 * math.pi)
    return radius * (angle or 2 * math.pi)
