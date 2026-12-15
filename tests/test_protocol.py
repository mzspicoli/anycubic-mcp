"""The server at the level of the protocol: raw JSON-RPC over its standard input and output."""

import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest


class Wire:
    def __init__(self, **env):
        env = os.environ | {"SOME_API_TOKEN": "do-not-leak-me"} | env
        self.process = subprocess.Popen(
            [sys.executable, "-m", "anycubic_mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        self.seen = []
        self.watchdog = threading.Timer(60, self.process.kill)
        self.watchdog.start()

    def send(self, data):
        raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.process.stdin.write(raw + b"\n")
        self.process.stdin.flush()

    def read(self, id):
        while True:
            line = self.process.stdout.readline()
            assert line, "the server went away"
            message = json.loads(line)  # anything that is not JSON on stdout breaks clients
            assert message["jsonrpc"] == "2.0"
            self.seen.append(line.decode())
            if message.get("id") == id:
                return message

    def ask(self, id, method, params=None):
        self.send({"jsonrpc": "2.0", "id": id, "method": method} | ({"params": params} if params else {}))
        return self.read(id)

    def call(self, id, name, arguments):
        return self.ask(id, "tools/call", {"name": name, "arguments": arguments})

    def greet(self):
        made = self.ask(
            0,
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        )
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return made

    def close(self):
        self.watchdog.cancel()
        self.process.stdin.close()
        code = self.process.wait(20)
        self.process.stdout.close()
        self.process.stderr.close()
        return code


@pytest.fixture
def wire():
    w = Wire()
    made = w.greet()
    assert made["result"]["protocolVersion"] == "2025-06-18"
    assert made["result"]["serverInfo"]["name"] == "anycubic-mcp"
    assert "tools" in made["result"]["capabilities"]
    yield w
    w.watchdog.cancel()
    w.process.kill()


def refusal(reply):
    """The text of a tool error, however the SDK delivers it."""
    if "error" in reply:
        return reply["error"]["message"]
    assert reply["result"]["isError"], reply
    return reply["result"]["content"][0]["text"]


def test_tools_are_described(wire):
    tools = wire.ask(1, "tools/list")["result"]["tools"]
    assert len(tools) >= 50
    for tool in tools:
        assert re.fullmatch(r"[a-z][a-z0-9_]{2,60}", tool["name"])
        assert 40 < len(tool["description"]) < 1200, tool["name"]
        assert not re.search(r"ignore (all|previous)|<\w+>|https?://", tool["description"])
        assert tool["inputSchema"]["type"] == "object"
        assert tool["inputSchema"]["additionalProperties"] is False, tool["name"]
        hints = tool["annotations"]
        assert hints["openWorldHint"] is False
        assert {"readOnlyHint", "destructiveHint", "idempotentHint"} <= hints.keys()
        if "overwrite" in tool["inputSchema"]["properties"]:  # it can replace a file of the user's
            assert hints["destructiveHint"] is True, tool["name"]


def test_bad_requests_get_an_answer_and_do_not_stop_the_server(wire):
    assert wire.ask(1, "no/such/method")["error"]["code"] == -32601
    assert "nope" in refusal(wire.call(2, "nope", {}))
    assert refusal(wire.call(3, "", {}))
    assert "objects" in refusal(wire.call(4, "object_delete", {}))
    assert "objects" in refusal(wire.call(5, "object_delete", {"objects": None}))
    assert "objects" in refusal(wire.call(6, "object_delete", {"objects": ["x"]}))
    assert "greater than or equal to 0" in refusal(wire.call(7, "object_delete", {"objects": [-1]}))
    # plates is the right name: with the typo dropped, plate 0 would be sliced instead of 1.
    assert "plate" in refusal(wire.call(8, "plate_slice", {"plate": 1}))
    wire.send(b"{ this is not json")
    wire.send(b"[]")
    assert "File not found" in refusal(
        wire.call(9, "project_open", {"path": str(Path("/ação/プロジェクト.3mf").absolute())})
    )
    assert (
        "プロジェクト" in wire.seen[-1].encode().decode("unicode_escape", "ignore")
        or "プロジェクト" in wire.seen[-1]
    )
    assert refusal(wire.call(10, "settings_get", {"keys": ["x" * 5_000_000]}))
    assert "result" in wire.ask(11, "ping")


def test_many_at_once(wire):
    for id in range(100, 140):
        wire.send(
            {
                "jsonrpc": "2.0",
                "id": id,
                "method": "tools/call",
                "params": {"name": "app_state", "arguments": {}},
            }
        )
    got = set()
    while len(got) < 40:
        got.add(json.loads(wire.process.stdout.readline())["id"])
    assert got == set(range(100, 140))


def test_nothing_private_gets_out_and_it_ends_with_the_client(wire):
    wire.call(1, "app_state", {})
    wire.call(2, "project_open", {"path": "/etc/passwd"})
    wire.call(3, "project_open", {"path": "relative.3mf"})
    assert not any("do-not-leak-me" in line or "Traceback" in line for line in wire.seen)
    assert wire.close() == 0
