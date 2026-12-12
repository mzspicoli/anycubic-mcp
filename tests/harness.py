"""A client of the server over stdio, and a reader of the G-code it makes."""

import json
import math
import re
import sys
from collections import namedtuple

import anyio
import pytest
from mcp import Client, StdioServerParameters

from anycubic_3mf_mcp.install import Install

PRINTER = "Anycubic Kobra X 0.4 nozzle"
needs_slicer = [
    pytest.mark.slicer,
    pytest.mark.skipif(not Install.locate().binary.is_file(), reason="Anycubic Slicer Next is not installed"),
]


class Session:
    def __init__(self, client):
        self.client = client

    async def __call__(self, tool, **arguments):
        reply = await self.client.call_tool(tool, arguments)
        text = "".join(c.text for c in reply.content)
        assert not reply.is_error, f"{tool}: {text}"
        data = json.loads(text)
        while data.get("status") == "running" and "job" in data:
            data = await self("app_wait", job=data["job"], timeout_s=50)
        return data.get("result", data) if "job" in data else data

    async def refused(self, tool, **arguments):
        reply = await self.client.call_tool(tool, arguments)
        assert reply.is_error, reply.content[0].text
        return reply.content[0].text


def run(scenario):
    async def main():
        server = StdioServerParameters(command=sys.executable, args=["-m", "anycubic_3mf_mcp"])
        async with Client(server) as client:
            await scenario(Session(client))

    try:
        anyio.run(main)
    except BaseExceptionGroup as group:  # show the assertion, not the task groups around it
        error = group
        while isinstance(error, BaseExceptionGroup):
            error = error.exceptions[0]
        raise error from None


Move = namedtuple("Move", "x y z e type tool")


def moves(text):
    """Every printing move, in short pieces: where it ends, filament pushed, line type and filament slot (1-based)."""
    x = y = z = 0.0
    kind, tool, found = "", 1, []
    for line in text.splitlines():
        if line.startswith(";TYPE:"):
            kind = line[6:].strip()
        elif line.startswith(";Z:"):
            z = float(line[3:])
        elif change := re.match(r"T(\d+)", line):
            tool = int(change[1]) + 1
        elif re.match(r"G[123] ", line):
            words = {
                w[0]: float(w[1:])
                for w in line.split(";")[0].split()[1:]
                if re.fullmatch(r"[XYEZ]-?[\d.]+", w)
            }
            old = (x, y)
            x, y = words.get("X", x), words.get("Y", y)
            if words.get("E", 0) > 0 and (x, y) != old:
                n = max(1, round(math.dist(old, (x, y))))  # about 1 mm each, to see what lies inside a zone
                for k in range(1, n + 1):
                    at = [a + (b - a) * k / n for a, b in zip(old, (x, y), strict=True)]
                    found.append(Move(*at, z, words["E"] / n, kind, tool))
    return [m for m in found if m.type and m.type != "Custom"]


def grams(found, kind=None, where=lambda m: True):
    return sum(m.e for m in found if (kind is None or m.type == kind) and where(m))


def heights(text):
    z = [float(v) for v in re.findall(r"^;Z:([\d.]+)", text, re.MULTILINE)]
    return [round(b - a, 3) for a, b in zip([0, *z], z, strict=False)]
