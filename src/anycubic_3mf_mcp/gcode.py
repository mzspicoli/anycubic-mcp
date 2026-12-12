"""Read the numbers out of G-code written by Anycubic Slicer Next."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from .errors import ToolError

_HEAD, _TAIL = 64 << 10, 1 << 20
_DURATION = re.compile(r"(\d+)([dhms])")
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
        match = re.search(pattern, text, re.MULTILINE)
        return match[1].strip() if match else None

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
    if height := find(r"^; max_z_height: ([\d.]+)", head):
        result["max_z"] = float(height)
    if count := find(r"^; model_instances: (\d+)", head):
        result["instances"] = int(count)
    return result


def config(path: Path) -> dict[str, str]:
    """The settings the slicer says it used."""
    tail = _ends(path)[1]
    start = tail.find("; CONFIG_BLOCK_START")
    return dict(re.findall(r"^; ([a-z]\w*) = (.*?)\r?$", tail[max(start, 0) :], re.MULTILINE))


def breakdown(path: Path) -> dict[str, Any]:
    """Time per line type and per layer.

    Move durations at their nominal speed ignore acceleration, so between two progress marks (M73, which
    carry the slicer's own remaining seconds) they are scaled to the time the slicer gives that stretch."""
    feature_time: dict[str, float] = defaultdict(float)
    feature_length: dict[str, float] = defaultdict(float)
    layers: list[dict[str, float]] = []
    pending: dict[tuple[str, int], float] = defaultdict(float)
    kind, speed, x, y, z, e_last, relative = "Custom", 60.0, 0.0, 0.0, 0.0, 0.0, False
    remaining: float | None = None
    marks = 0

    def settle(elapsed: float | None) -> None:
        nominal = sum(pending.values())
        scale = elapsed / nominal if elapsed and nominal else 1.0
        for (name, layer), t in pending.items():
            feature_time[name] += t * scale
            if layer >= 0:
                layers[layer]["time_s"] += t * scale
        pending.clear()

    with open(path, encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if line[0] == ";":
                if line.startswith(";TYPE:"):
                    kind = line[6:].strip()
                elif line.startswith(";LAYER_CHANGE"):
                    layers.append({"time_s": 0.0, "z": 0.0})
                elif line.startswith(";Z:") and layers:
                    layers[-1]["z"] = float(line[3:])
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
                length = math.hypot(nx - x, ny - y, nz - z)
                if code in ("G2 ", "G3 "):
                    length = math.hypot(_arc(x, y, nx, ny, i, j, code == "G2 "), nz - z)
                push = 0.0
                if e is not None:
                    push = e if relative else e - e_last
                    e_last = e
                name = kind if push > 0 and length else "Travel and retraction"
                pending[name, len(layers) - 1] += (length or abs(push)) / speed
                feature_length[name] += length
                x, y, z = nx, ny, nz
            elif code == "M73" and (mark := re.search(r"NormalR([\d.]+)s", line)):
                left = float(mark[1])
                settle(remaining - left if remaining is not None else None)
                remaining = left
                marks += 1
            elif code == "M83":
                relative = True
            elif code == "M82":
                relative = False
            elif code == "G92" and (reset := re.search(r"E([-\d.]+)", line)):
                e_last = float(reset[1])
    settle(remaining if remaining else None)
    total = sum(feature_time.values()) or 1.0
    return {
        "features": [
            {
                "type": name,
                "time_s": round(t),
                "share_pct": round(100 * t / total, 1),
                "length_m": round(feature_length[name] / 1000, 2),
            }
            for name, t in sorted(feature_time.items(), key=lambda p: -p[1])
        ],
        "layers": [
            {"layer": n + 1, "z": layer["z"], "time_s": round(layer["time_s"], 1)}
            for n, layer in enumerate(layers)
        ],
        "scaled_to_slicer_time": marks > 1,
    }


def _arc(x: float, y: float, nx: float, ny: float, i: float, j: float, clockwise: bool) -> float:
    radius = math.hypot(i, j)
    if not radius:
        return math.hypot(nx - x, ny - y)
    start = math.atan2(-j, -i)
    end = math.atan2(ny - y - j, nx - x - i)
    angle = (start - end if clockwise else end - start) % (2 * math.pi)
    return radius * (angle or 2 * math.pi)
