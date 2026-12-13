"""The tools against a stand-in slicer, for what the real one does too rarely or too slowly to test."""

import sys
import time

import pytest
from conftest import write_presets, write_project

from anycubic_mcp import app, model_tools, server
from anycubic_mcp.errors import ToolError
from anycubic_mcp.slicer import crashed, explain

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the stand-in slicer is a script with a shebang"
)

FAKE = '''#!{python}
import json, os, signal, sys, time, zipfile
from pathlib import Path
args, state = sys.argv[1:], Path({state!r})
with state.open("ab") as f:  # a byte per run: two runs at once must not disturb each other
    runs = f.tell()
    f.write(b".")
mode = Path({mode!r}).read_text()
if mode == "hang": time.sleep(60)
if mode == "crash" or (mode == "crash once" and runs == 0): os.kill(os.getpid(), signal.SIGTRAP)
if mode == "refuse":
    print("[2026-01-01] [0x1] [error]   Layer height cannot exceed nozzle diameter.")
    sys.exit(205)
assert Path(args[args.index("--datadir") + 1]).is_dir()
out, plate = Path(args[args.index("--outputdir") + 1]), int(args[args.index("--slice") + 1])
config = json.loads(zipfile.ZipFile(args[-1]).read("Metadata/project_settings.config"))
height = float(config["layer_height"])
pattern = config["sparse_infill_pattern"].replace("banana", "grid")
(out / f"plate_{{plate}}.gcode").write_text(f"""; total layer number: {{round(10 / height)}}
; model_instances: 2
; filament used [g] = 5.0
; filament used [mm] = 1000
; estimated printing time (normal mode) = {{round(20 / height)}}s
; CONFIG_BLOCK_START
; layer_height = {{height}}
; sparse_infill_pattern = {{pattern}}
""")
if "--export-3mf" in args: (out / "sliced.gcode.3mf").write_bytes(b"sliced")
'''


@pytest.fixture
def fake(tmp_path, monkeypatch):
    install = write_presets(tmp_path / "slicer")
    mode = tmp_path / "mode"
    mode.write_text("ok")
    binary = tmp_path / "fake-slicer"
    binary.write_text(FAKE.format(python=sys.executable, state=str(tmp_path / "runs"), mode=str(mode)))
    binary.chmod(0o755)
    session = app.Session(type(install)(binary, install.profiles, install.data_dir))
    monkeypatch.setattr(app, "_session", session)
    server.project_open(str(write_project(tmp_path / "in.3mf")))
    server.object_arrange()
    yield mode
    session.close()


def test_slice_then_export(fake, tmp_path):
    reply = server.plate_slice()["result"]["plates"][0]
    assert (reply["time_s"], reply["layers"], reply["filament_g"]) == (100, 50, 5.0)
    target = tmp_path / "out.gcode"
    assert server.project_export(str(target))["format"] == "gcode"
    with pytest.raises(ToolError, match="overwrite"):
        server.project_export(str(target))
    server.project_export(str(target), overwrite=True)
    server.settings_set({"layer_height": 0.1})
    with pytest.raises(ToolError, match="changed after"):
        server.project_export(str(target), overwrite=True)


def test_one_crash_is_retried(fake, tmp_path):
    (tmp_path / "runs").unlink(missing_ok=True)
    fake.write_text("crash once")
    assert server.plate_slice()["result"]["plates"][0]["crashes_retried"] == 1


def test_two_crashes_are_an_error(fake, tmp_path):
    fake.write_text("crash")
    with pytest.raises(ToolError, match="crashed twice"):
        server.plate_slice()
    assert (tmp_path / "runs").stat().st_size == 2


def test_a_refusal_is_not_retried(fake, tmp_path):
    fake.write_text("refuse")
    with pytest.raises(ToolError, match="cannot exceed nozzle diameter"):
        server.plate_slice()
    assert (tmp_path / "runs").stat().st_size == 1


def test_job_can_be_polled_and_cancelled(fake):
    fake.write_text("hang")
    reply = server.plate_slice(wait_s=0.2)
    assert reply["status"] == "running"
    assert server.app_wait(reply["job"], 0.1)["status"] == "running"
    started = time.monotonic()
    assert server.job_cancel(reply["job"])["status"] == "cancelled"
    assert time.monotonic() - started < 5


def test_numbers_asked_for_while_slicing(fake):
    server.plate_slice()
    server.settings_set({"layer_height": 0.1})
    fake.write_text("hang")
    job = server.plate_slice(wait_s=0.2)["job"]
    with pytest.raises(ToolError, match=f"{job}.*app_wait"):
        server.plate_slice_stats()
    server.job_cancel(job)
    with pytest.raises(ToolError, match="Call plate_slice again"):
        server.plate_slice_stats()


def test_step_files_are_refused_with_a_way_out(fake, tmp_path):
    (tmp_path / "part.step").write_text("ISO-10303-21;")
    with pytest.raises(ToolError, match="STEP.*STL"):
        server.project_import([str(tmp_path / "part.step")])


def test_ignored_setting_is_reported(fake):
    server.settings_set({"sparse_infill_pattern": "banana"})
    plate = server.plate_slice()["result"]["plates"][0]
    assert plate["not_applied"] == [{"key": "sparse_infill_pattern", "requested": "banana", "used": "grid"}]


def test_objects_the_slicer_would_drop(fake):
    server.object_transform(0, position=[500, 500])
    with pytest.raises(ToolError, match="Outside the printable area of plate 0: box 0"):
        server.plate_slice()
    server.object_set_printable([0], False)
    assert server.plate_slice()["result"]["plates"][0]["missing_objects"] == -1  # the stand-in always says 2


def test_project_with_a_script_is_not_sliced(fake, tmp_path):
    path = write_project(tmp_path / "evil.3mf", post_process=["/bin/echo"])
    assert "warning" in server.project_open(str(path), discard_changes=True)
    with pytest.raises(ToolError, match="post-processing script"):
        server.plate_slice()


def test_compare_leaves_the_project_alone(fake):
    before = server.settings_get(["layer_height"])
    variants = {"thin": {"layer_height": 0.1}, "thick": {"layer_height": 0.4}}
    rows = server.plate_compare(variants, repeats=2)["result"]["variants"]
    assert [r["name"] for r in rows] == ["current", "thin", "thick"]
    assert rows[1]["vs_current"] == {"time_s": 100, "time_pct": 100.0, "filament_g": 0.0}
    assert rows[1]["time_s_range"] == [200, 200]
    assert server.settings_get(["layer_height"]) == before
    with pytest.raises(ToolError, match="Variant 'bad'"):
        server.plate_compare({"bad": {"layer_height": "x"}})


def test_compare_reports_failures_per_variant(fake):
    fake.write_text("refuse")
    rows = server.plate_compare({"a": {"layer_height": 0.1}})["result"]["variants"]
    assert all("nozzle diameter" in r["error"] for r in rows)


def test_unexported_changes_are_protected(fake, tmp_path):
    other = str(write_project(tmp_path / "other.3mf"))
    with pytest.raises(ToolError, match="not exported"):
        server.project_open(other)
    server.project_export(str(tmp_path / "saved.3mf"))
    assert server.project_open(other)["project"] == "other.3mf"


def test_clone_that_does_not_fit_adds_nothing(fake):
    with pytest.raises(ToolError, match="do not fit"):
        server.object_clone([0], 100)
    assert len(server.object_list()["objects"]) == 2
    assert server.object_clone([0], 2)["added"] == [2, 3]


def test_global_change_names_objects_that_override_it(fake):
    server.settings_set({"wall_loops": 5}, object=1)
    assert server.settings_set({"wall_loops": 3})["overridden_by_objects"] == {1: ["wall_loops"]}
    item = server.settings_get(["wall_loops"], object=1)["items"][0]
    assert (item["value"], item["global"]) == ("5", "3")


def test_paths(fake, tmp_path):
    for path, message in [("out.3mf", "absolute"), (str(tmp_path / "no/out.3mf"), "Folder not found"),
                          (str(tmp_path / "out.txt"), "format")]:  # fmt: skip
        with pytest.raises(ToolError, match=message):
            server.project_export(path)
    with pytest.raises(ToolError, match="must end in"):
        server.project_export(str(tmp_path / "out.gcode.3mf"), format="3mf")


def test_exit_codes():
    assert all(map(crashed, (-5, -11, 133, 139, 0xC0000005)))
    assert not any(map(crashed, (0, 1, 205, 254)))
    assert explain(
        "[a] [trace]  Initializing\n[x] [error]   calc_exclude_triangles:Unable\nrun found error, exit"
    ) == ("no message")


def test_objects_off_the_bed_in_height_are_refused(fake):
    server.object_transform(0, position=[60, 60, -0.01], drop_to_bed=False)
    with pytest.raises(ToolError, match="Partly below the bed: box 0"):
        server.plate_slice()
    server.object_transform(0, position=[60, 60, 5], drop_to_bed=False)
    server.plate_slice()  # the other object still stands on the bed
    server.object_transform(1, position=[120, 120, 5], drop_to_bed=False)
    with pytest.raises(ToolError, match="Nothing on plate 0 touches the bed"):
        server.plate_slice()


def test_preview(fake, tmp_path):
    picture, reply = server.plate_preview(path=str(tmp_path / "p.png"))
    assert picture.data == (tmp_path / "p.png").read_bytes()
    assert picture.data.startswith(b"\x89PNG")
    assert reply["colours"] == {"0: box 0": "#4C8DD6", "1: box 1": "#E08A3C"}
    with pytest.raises(ToolError, match="exists"):
        server.plate_preview(path=str(tmp_path / "p.png"))
    with pytest.raises(ToolError, match="not sliced"):
        server.plate_preview(show="slice")


def test_pages(fake):
    first = server.settings_list("process", limit=2)
    assert (len(first["items"]), first["next_offset"]) == (2, 2)
    last = server.settings_list("process", offset=first["total"] - 1)
    assert len(last["items"]) == 1
    assert "next_offset" not in last


def test_a_suggested_preset_fits_the_printer(fake):
    with pytest.raises(ToolError) as error:
        server.preset_select("filament", "PLA")
    assert "PLA @A" in str(error.value) and "PLA @B" not in str(error.value)


def test_first_layer_temperature_is_named(fake):
    notes = server.settings_set({"nozzle_temperature": 210})["notes"]
    assert any("keeps 230" in n and "nozzle_temperature_initial_layer" in n for n in notes), notes


def test_several_moves_are_one_step(fake):
    places = lambda: [o["instances"][0]["position"][:2] for o in server.object_list()["objects"]]
    before = places()
    made = server.object_transform_many(
        [{"object": 0, "position": [40, 50]}, {"object": 1, "position": [90, 60], "rotate": [0, 0, 90]}]
    )
    assert [o["instances"][0]["position"][:2] for o in made["objects"]] == [[40, 50], [90, 60]]
    with pytest.raises(ToolError, match="no object 9"):
        server.object_transform_many(
            [{"object": 0, "position": [10, 10]}, {"object": 9, "position": [20, 20]}]
        )
    assert places() == [[40, 50], [90, 60]]
    model_tools.undo()
    assert places() == before


def test_reorder_gives_the_new_list(fake):
    assert [o["name"] for o in server.object_reorder([1, 0])["objects"]] == ["box 1", "box 0"]
