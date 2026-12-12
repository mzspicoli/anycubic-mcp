"""Over the MCP protocol, on stdio, with the installed slicer."""

import json
import sys
import zipfile

import anyio
import pytest
from conftest import write_box_stl
from mcp import Client, StdioServerParameters

from anycubic_3mf_mcp.install import Install

pytestmark = [
    pytest.mark.slicer,
    pytest.mark.skipif(not Install.locate().binary.is_file(), reason="Anycubic Slicer Next is not installed"),
]
PRINTER = "Anycubic Kobra X 0.4 nozzle"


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


@pytest.fixture(scope="module")
def project_file(tmp_path_factory):
    """A project made from two STL files, as a user would have one."""
    folder = tmp_path_factory.mktemp("models")
    flat, tall = (
        write_box_stl(folder / "flat.stl", 30, 20, 10),
        write_box_stl(folder / "tall.stl", 10, 20, 40),
    )

    async def scenario(call):
        assert (await call("app_state"))["slicer_found"]
        made = await call("project_import", paths=[str(flat), str(tall)], printer=PRINTER)
        assert made["printer"] == PRINTER
        assert made["added"] == [0, 1]
        assert made["modified"] == {}
        await call("project_export", path=str(folder / "two.3mf"))

    run(scenario)
    return folder / "two.3mf"


def test_open_change_slice_export(project_file, tmp_path):
    original = project_file.read_bytes()

    async def scenario(call):
        assert (await call("project_open", path=str(project_file)))["objects"] == ["flat.stl", "tall.stl"]
        before = (await call("plate_slice"))["plates"][0]
        assert before["instances"] == 2
        assert "not_applied" not in before

        reply = await call(
            "settings_set",
            values={"layer_height": 0.28, "sparse_infill_pattern": "lightning", "nozzle_temperature": 208},
        )
        assert reply["changed"]["nozzle_temperature_HS"] == ["208"]
        assert "changed after" in await call.refused("project_export", path=str(tmp_path / "old.gcode"))
        after = (await call("plate_slice"))["plates"][0]
        assert after["layers"] < before["layers"]
        assert after["time_s"] < before["time_s"]
        assert "not_applied" not in after

        stats = await call("plate_slice_stats", include=["features", "layers"], limit=3)
        assert sum(f["time_s"] for f in stats["features"]) == pytest.approx(after["time_s"], rel=0.02)
        assert stats["layer_times"]["total"] == after["layers"]
        assert len(stats["layer_times"]["items"]) == 3

        for name in ("out.gcode", "out.gcode.3mf", "out.3mf", "out.stl"):
            assert (await call("project_export", path=str(tmp_path / name)))["bytes"] > 0

    run(scenario)
    assert project_file.read_bytes() == original
    assert "\nM104 S208" in (tmp_path / "out.gcode").read_text()
    with zipfile.ZipFile(tmp_path / "out.gcode.3mf") as z:
        assert "Metadata/plate_1.gcode" in z.namelist()
    with zipfile.ZipFile(tmp_path / "out.3mf") as z:
        config = json.loads(z.read("Metadata/project_settings.config"))
    assert config["layer_height"] == "0.28"
    assert config["different_settings_to_system"][0] == "layer_height;sparse_infill_pattern"


def test_scene_edits_are_what_the_slicer_prints(project_file, tmp_path):
    async def scenario(call):
        await call("project_open", path=str(project_file))
        await call("object_delete", objects=[1])
        moved = await call("object_transform", object=0, rotate=[0, 90, 0], scale=1.5)
        assert moved["instances"][0]["size"] == [15, 30, 45]
        assert (await call("object_clone", objects=[0], count=3))["object_count"] == 4
        await call("settings_set", values={"sparse_infill_density": "0%"}, object=2)
        plate = (await call("plate_slice"))["plates"][0]
        assert plate["instances"] == 4
        assert plate["max_z"] == pytest.approx(45, abs=0.2)
        await call("project_export", path=str(tmp_path / "scene.3mf"))
        assert len((await call("object_list"))["objects"]) == 4

        turned = await call("object_auto_orient", objects=[0])
        assert turned["turned"] == [0]
        assert turned["objects"][0]["instances"][0]["size"][2] == pytest.approx(15, abs=0.01)
        assert turned["objects"][1]["instances"][0]["size"][2] == pytest.approx(45, abs=0.01)

        # The slicer's own reading of the scene must match ours.
        await call("object_arrange")
        await call("project_export", path=str(tmp_path / "again.3mf"), overwrite=True)
        again = await call("project_open", path=str(tmp_path / "again.3mf"))
        assert len(again["objects"]) == 4
        assert (await call("plate_slice"))["plates"][0]["instances"] == 4

    run(scenario)


def test_add_models_to_an_open_project(project_file, tmp_path):
    cube = write_box_stl(tmp_path / "cube.stl", 12, 12, 12)

    async def scenario(call):
        await call("project_open", path=str(project_file))
        added = await call("project_import", paths=[str(cube), str(project_file)])
        assert added["added"] == [2, 3, 4]
        await call("object_arrange")
        sizes = [o["instances"][0]["size"] for o in (await call("object_list"))["objects"]]
        assert sizes[2] == [12, 12, 12]
        assert sorted(sizes[0]) == sorted(sizes[3]) == [10, 20, 30]
        assert (await call("plate_slice"))["plates"][0]["instances"] == 5

    run(scenario)


def test_ignored_and_refused_settings(project_file):
    async def scenario(call):
        await call("project_open", path=str(project_file))
        reply = await call("settings_set", values={"sparse_infill_pattern": "banana"})
        assert "banana" in reply["notes"][0]
        plate = (await call("plate_slice"))["plates"][0]
        assert [n["key"] for n in plate["not_applied"]] == ["sparse_infill_pattern"]
        await call("settings_set", values={"sparse_infill_pattern": None, "layer_height": 0.9})
        assert "nozzle diameter" in await call.refused("plate_slice", wait_s=50)

    run(scenario)


def test_compare(project_file):
    async def scenario(call):
        await call("project_open", path=str(project_file))
        variants = {
            "thick": {"layer_height": 0.28},
            "one wall": {"wall_loops": 1},
            "broken": {"layer_height": 0.9},
        }
        rows = (await call("plate_compare", variants=variants))["variants"]
        assert [r["name"] for r in rows] == ["current", "thick", "one wall", "broken"]
        assert rows[1]["vs_current"]["time_s"] < 0
        assert rows[2]["vs_current"]["filament_g"] < 0
        assert "nozzle diameter" in rows[3]["error"]
        assert (await call("app_state"))["project"]["unsaved_changes"] is False

    run(scenario)


def test_every_preset_choice_slices(project_file):
    async def scenario(call):
        await call("project_open", path=str(project_file))
        assert "Anycubic PLA @Anycubic Kobra X 0.4 nozzle" in [
            p["name"] for p in (await call("preset_list", type="filament", query="PLA"))["items"]
        ]
        await call("preset_select", type="filament", name="Anycubic PETG @Anycubic Kobra X 0.4 nozzle")
        await call("plate_slice")
        chosen = await call("preset_select", type="printer", name="Anycubic Kobra S1 0.4 nozzle")
        assert "Kobra S1" in chosen["selected"]["process"]
        assert "not_applied" not in (await call("plate_slice"))["plates"][0]

    run(scenario)
