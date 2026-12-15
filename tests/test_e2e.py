"""Over the MCP protocol, on stdio, with the installed slicer."""

import json
import zipfile

import pytest
from conftest import write_box_stl
from harness import PRINTER, needs_slicer, run

pytestmark = needs_slicer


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
        assert (await call("filament_list"))["filaments"][0]["colour"]
        await call("project_export", path=str(folder / "two.3mf"))

    run(scenario)
    return folder / "two.3mf"


def test_open_change_slice_export(project_file, tmp_path):
    original = project_file.read_bytes()

    async def scenario(call):
        assert (await call("project_open", path=str(project_file)))["objects"] == ["flat.stl", "tall.stl"]
        before = (await call("plate_slice"))["plates"][0]
        assert before["instances"] == 2
        assert before["not_applied"] == []

        reply = await call(
            "settings_set",
            values={"layer_height": 0.28, "sparse_infill_pattern": "lightning", "nozzle_temperature": 208},
        )
        assert reply["changed"]["nozzle_temperature_HS"] == ["208"]
        assert "changed after" in await call.refused("project_export", path=str(tmp_path / "old.gcode"))
        after = (await call("plate_slice"))["plates"][0]
        assert after["layers"] < before["layers"]
        assert after["time_s"] < before["time_s"]
        assert after["not_applied"] == []

        stats = await call("plate_slice_stats", include=["features", "layers"], limit=3)
        assert sum(f["time_s"] for f in stats["features"]) == pytest.approx(after["time_s"], rel=0.02)
        assert stats["layer_times"]["total"] == after["layers"]
        assert len(stats["layer_times"]["items"]) == 3

        for name in ("out.gcode", "out.gcode.3mf", "out.3mf", "out.stl"):
            assert (await call("project_export", path=str(tmp_path / name)))["bytes"] > 0

    run(scenario)
    assert project_file.read_bytes() == original
    assert "\nM104 S208" in (tmp_path / "out.gcode").read_text("utf-8")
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


def test_import_keeps_the_orientation_and_preview_shows_the_slice(tmp_path):
    long = write_box_stl(tmp_path / "long.stl", 150, 40, 20)
    tall = write_box_stl(tmp_path / "tall.stl", 30, 150, 10)

    async def scenario(call):
        made = await call("project_import", paths=[str(long), str(tall)], printer=PRINTER)
        assert made["sizes_mm"] == {"0": [150, 40, 20], "1": [30, 150, 10]}
        assert "outside_bed" not in made
        assert (await call("plate_slice"))["plates"][0]["instances"] == 2
        reply = await call.client.call_tool("plate_preview", {"show": "slice", "layer": 10, "view": "top"})
        assert not reply.is_error
        assert reply.content[0].mime_type == "image/png"
        assert "Outer wall" in json.loads(reply.content[1].text)["colours"]

    run(scenario)


def test_ignored_and_refused_settings(project_file):
    async def scenario(call):
        await call("project_open", path=str(project_file))
        refused = await call.refused("settings_set", values={"sparse_infill_pattern": "banana"})
        assert "does not take 'banana'" in refused and "lightning" in refused
        assert "0.4 mm" in await call.refused("settings_set", values={"layer_height": 0.9})
        assert "notes" not in await call("settings_set", values={"sparse_infill_pattern": "lightning"})
        assert (await call("plate_slice"))["plates"][0]["not_applied"] == []
        await call("settings_set", values={"outer_wall_line_width": 3})
        error = await call.refused("plate_slice", wait_s=50)
        assert "width" in error and "got error" not in error

    run(scenario)


def test_compare(project_file):
    async def scenario(call):
        await call("project_open", path=str(project_file))
        variants = {
            "thick": {"layer_height": 0.28},
            "one wall": {"wall_loops": 1},
            "broken": {"outer_wall_line_width": 3},
        }
        wrong = variants | {"typo": {"layer_height": 0.9}}
        assert "Variant 'typo'" in await call.refused("plate_compare", variants=wrong)
        rows = (await call("plate_compare", variants=variants))["variants"]
        assert [r["name"] for r in rows] == ["current", "thick", "one wall", "broken"]
        assert rows[1]["vs_current"]["time_s"] < 0
        assert rows[2]["vs_current"]["filament_g"] < 0
        assert "width" in rows[3]["error"]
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
        assert (await call("plate_slice"))["plates"][0]["not_applied"] == []

    run(scenario)


def test_import_says_what_does_not_fit(tmp_path):
    wide = write_box_stl(tmp_path / "wide.stl", 300, 290, 20)

    async def scenario(call):
        made = await call("project_import", paths=[str(wide)], printer=PRINTER)
        assert made["outside_bed"] == [0]
        assert (await call("object_list"))["objects"][0]["instances"][0]["outside_bed"] is True

    run(scenario)


def test_import_takes_a_preset_name_without_the_printer(tmp_path):
    cube = write_box_stl(tmp_path / "cube.stl", 20, 20, 20)

    async def scenario(call):
        await call("project_import", paths=[str(cube)], printer=PRINTER, filament="Anycubic PLA")
        selected = await call("preset_select", type="process", name="0.20mm Standard")
        assert selected["selected"]["filament"] == [f"Anycubic PLA @{PRINTER}"]
        assert selected["selected"]["process"] == f"0.20mm Standard @{PRINTER}"

    run(scenario)
