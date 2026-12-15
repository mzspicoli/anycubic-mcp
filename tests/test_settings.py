import sys
from pathlib import Path

import pytest

from anycubic_mcp.errors import ToolError
from anycubic_mcp.install import Install
from anycubic_mcp.settings import same


@pytest.fixture
def settings(open_project):
    return open_project().settings


@pytest.mark.parametrize(
    ("a", "b", "equal"),
    [("0.20", "0.2", True), (["205"], "205", True), ("a,b", ["a", "b"], True), ("15%", "15", False),
     ("grid", "gyroid", False), ('"x"', "x", True), ("1,2", "1", False)],
)  # fmt: skip
def test_same(a, b, equal):
    assert same(a, b) is equal


def test_set_and_go_back_to_the_preset(settings):
    reply = settings.write({"layer_height": 0.28, "enable_support": True}, "process")
    assert reply["changed"] == {"layer_height": "0.28", "enable_support": "1"}
    assert settings.modified("process") == ["enable_support", "layer_height"]
    assert settings.read(["layer_height"])["items"] == [
        {"key": "layer_height", "type": "process", "value": "0.28", "preset_value": "0.2"}
    ]
    settings.write({"layer_height": None}, None)
    assert settings.config["different_settings_to_system"] == ["enable_support", "", ""]


def test_filament_change_reaches_the_copies_the_slicer_uses(settings):
    changed = settings.write({"nozzle_temperature": 200}, "filament")["changed"]
    assert changed == {k: ["200"] for k in
                       ("nozzle_temperature", "nozzle_temperature_HS", "nozzle_temperature_BRASS")}  # fmt: skip
    changed = settings.write({"nozzle_temperature": 201, "nozzle_temperature_HS": 202}, None)["changed"]
    assert changed["nozzle_temperature_HS"] == ["202"]
    assert "nozzle_temperature_HS" in settings.config["different_settings_to_system"][1]
    settings.write({"nozzle_temperature": None}, None)
    assert (settings.config["nozzle_temperature"], settings.config["nozzle_temperature_HS"]) == (
        ["205"],
        ["205"],
    )
    assert settings.config["different_settings_to_system"] == ["", "", ""]


def test_filament_slots(open_project):
    settings = open_project(
        filament_settings_id=["PLA @A", "PETG @A"], nozzle_temperature=["205", "245"],
        nozzle_temperature_HS=["205", "245"], nozzle_temperature_BRASS=["220", "240"], filament_type=["PLA", "PETG"],
    ).settings  # fmt: skip
    settings.write({"nozzle_temperature": 250}, None, slot=2)
    assert settings.config["nozzle_temperature_HS"] == ["205", "250"]
    assert settings.modified("filament", 1) == []
    assert "nozzle_temperature" in settings.modified("filament", 2)
    with pytest.raises(ToolError, match="no filament slot 3"):
        settings.write({"nozzle_temperature": 250}, None, slot=3)


def test_lists(settings):
    settings.write({"machine_max_speed_x": {"index": 1, "value": 250}}, None)
    assert settings.config["machine_max_speed_x"] == ["500", "250"]
    settings.write({"machine_max_speed_x": 300}, None)
    assert settings.config["machine_max_speed_x"] == ["300", "300"]
    for bad in ([1], {"index": 2, "value": 1}, {"index": 0}):
        with pytest.raises(ToolError):
            settings.write({"machine_max_speed_x": bad}, None)


@pytest.mark.parametrize(
    ("values", "kind", "message"),
    [
        ({"layer_hieght": 0.2}, None, "Similar: layer_height"),
        ({"layer_height": 0.2}, "filament", "is a process setting"),
        ({"layer_height": "abc"}, None, "takes a number"),
        ({"sparse_infill_pattern": "grid\nM104 S300"}, None, "line breaks"),
        ({"post_process": ["/bin/sh"]}, None, "runs programs"),
        ({"layer_height": [0.2]}, None, "one value"),
        ({"curr_bed_type": None}, None, "no preset value"),
        ({}, None, "empty"),
    ],
)
def test_refusals_change_nothing(settings, values, kind, message):
    before = dict(settings.config)
    with pytest.raises(ToolError, match=message):
        settings.write({"wall_loops": 9} | values if values else values, kind)
    assert settings.config == before


def test_unseen_choice_is_accepted_with_a_note(settings):
    assert "gyroid" in settings.write({"sparse_infill_pattern": "lightning"}, None)["notes"][0]
    assert "notes" not in settings.write({"sparse_infill_pattern": "gyroid"}, None)


def test_select_asks_what_to_do_with_changes(settings):
    settings.write({"wall_loops": 6}, None)
    with pytest.raises(ToolError, match="wall_loops"):
        settings.select("process", "Fine @A")
    assert settings.select("process", "Fine @A", changes="transfer")["kept"] == {"process": ["wall_loops"]}
    assert (settings.config["layer_height"], settings.config["wall_loops"]) == ("0.12", "6")
    settings.select("process", "Normal @A", changes="discard")
    assert (settings.config["layer_height"], settings.config["wall_loops"]) == ("0.2", "2")
    assert settings.config["different_settings_to_system"] == ["", "", ""]


def test_select_user_preset_records_its_parent(settings):
    settings.select("process", "My walls")
    assert settings.config["wall_loops"] == "4"
    assert settings.config["inherits_group"] == ["Normal @A", "", ""]
    assert settings.config["different_settings_to_system"] == ["wall_loops", "", ""]
    assert settings.modified("process") == []


def test_select_printer_brings_fitting_presets(settings):
    selected = settings.select("printer", "Printer B 0.4")["selected"]
    assert selected == {"printer": "Printer B 0.4", "process": "Normal @B", "filament": ["PLA @B"]}
    assert settings.config["printable_height"] == "300"
    assert settings.config["nozzle_temperature"] == ["220"]  # the copy for this printer's brass nozzle
    assert settings.modified("filament") == []
    with pytest.raises(ToolError, match="does not fit"):
        settings.select("process", "Fine @A")


def test_presets(store):
    assert store.resolve("filament", "Warm PLA")["nozzle_temperature_HS"] == ["230"]
    names = [r["name"] for r in store.list("filament", "Printer A 0.4", "", None)]
    assert names == ["PETG @A", "PLA @A", "Plain PLA @A", "Warm PLA"]
    assert [r["name"] for r in store.list("process", "Printer A 0.4", "", "user")] == ["My walls"]
    with pytest.raises(ToolError, match="Similar: Normal @A"):
        store.get("process", "normal")


def test_a_name_without_the_printer_suffix(settings, store):
    assert store.get("process", "Normal", "Printer A 0.4").name == "Normal @A"
    assert store.get("process", "Normal", "Printer B 0.4").name == "Normal @B"
    with pytest.raises(ToolError, match="Similar: Normal @A"):
        store.get("process", "Normal")  # no printer: the full name is needed
    assert settings.select("filament", "PETG", changes="discard")["selected"]["filament"] == ["PETG @A"]


def test_only_the_selection_leaves_the_app_configuration(install):
    assert install.selection() == {"user_folder": "42", "printer": "Printer A 0.4"}


def test_copies_of_the_previous_filament_do_not_survive(settings):
    settings.select("filament", "Plain PLA @A")
    names = ("nozzle_temperature", "nozzle_temperature_HS", "nozzle_temperature_BRASS")
    assert [settings.config[k] for k in names] == [["199"]] * 3
    settings.select("filament", "PETG @A")
    assert settings.config["nozzle_temperature"] == ["245"]
    assert settings.modified("filament") == []


def test_the_checksum_the_app_adds_on_windows(install):
    with open(install.data_dir / "AnycubicSlicerNext.conf", "a") as conf:
        conf.write("\n# MD5 checksum 0123456789ABCDEF0123456789ABCDEF\n")
    assert install.selection() == {"user_folder": "42", "printer": "Printer A 0.4"}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_version_of_a_windows_program(tmp_path):
    python = Path(sys._base_executable)
    assert Install(python, tmp_path, tmp_path).version.startswith("{}.{}.".format(*sys.version_info))
    assert Install(tmp_path / "none.exe", tmp_path, tmp_path).version is None
