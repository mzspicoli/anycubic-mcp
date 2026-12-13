import math

import pytest

from anycubic_mcp import analysis, editing, gcode


def analyze(p, shape, size, rotate=None, **options):
    index = editing.add_primitive(p, shape, size, None, 0, None)
    if rotate:
        p.transform(p.object(index), 0, "relative", None, None, rotate, None, None, True)
    return analysis.analyze(p, p.object(index), 0)


def test_box(open_project):
    found = analyze(open_project(), "cube", [30, 20, 10])
    assert (found["closed"], found["pieces"], found["size"]) == (True, 1, [30, 20, 10])
    assert (found["volume_cm3"], found["bed_contact_cm2"]) == (6, 6)
    assert [row["area_cm2"] for row in found["overhangs"]] == [0, 0, 0]
    assert [row["percent"] for row in found["thin"]] == [0, 0]


def test_overhang_is_measured_from_the_bed(open_project):
    # A cone on its tip, 30 mm in radius and 21 high: its side slopes 35 degrees.
    found = analyze(open_project(), "cone", [60, 21], rotate=[180, 0, 0])
    areas = {row["below_degrees"]: row["area_cm2"] for row in found["overhangs"]}
    assert areas[15] == areas[30] == 0
    assert areas[45] == pytest.approx(math.pi * 30 * math.hypot(30, 21) / 100, rel=0.01)


@pytest.mark.parametrize("width, expected", [(0.3, [100, 100]), (0.6, [0, 100]), (0.84, [0, 0]), (2, [0, 0])])
def test_thin_wall(open_project, width, expected):
    found = analyze(open_project(), "cube", [40, width, 10])
    assert [row["narrower_than_mm"] for row in found["thin"]] == [0.42, 0.84]
    assert [row["percent"] for row in found["thin"]] == expected


def test_negative_part_makes_a_ceiling(open_project):
    p = open_project()
    index = editing.add_primitive(p, "cube", [30, 30, 30], None, 0, None)
    x, y = p.describe()[index]["instances"][0]["position"][:2]
    editing.add_part(p, p.object(index), "negative", "cube", [40, 10, 10], [x, y, 15], "tunnel")
    found = analysis.analyze(p, p.object(index), 0)
    assert found["volume_cm3"] == 24
    assert found["overhangs"][0] == {"below_degrees": 15, "area_cm2": 3, "z": [20, 20]}


def test_open_mesh_is_reported(open_project):
    p = open_project()
    obj = p.object(0)
    mesh = p.mesh(p.parts(obj)[0])
    mesh.triangles = mesh.triangles[2:]
    found = analysis.analyze(p, obj, 0)
    assert not found["closed"] and "repair" in found["warning"]
    assert "thin" not in found and found["size"] == [30, 20, 10]


def hook(p):
    """A post with an arm, and a block that hangs from the end of the arm 10 mm above the bed."""
    index = editing.add_primitive(p, "cube", [10, 10, 30], None, 0, [50, 50])
    editing.add_part(p, p.object(index), "part", "cube", [40, 10, 5], [65, 50, 22.5], "arm")
    editing.add_part(p, p.object(index), "part", "cube", [5, 4, 10], [80, 50, 15], "block")
    return p.object(index)


def test_part_that_starts_in_the_air(open_project):
    p = open_project()
    found = analysis.analyze(p, hook(p), 0)["starts_in_air"]
    assert found["count"] == 1 and "supported" not in found
    (row,) = found["largest"]
    assert row["z"] == pytest.approx(10, abs=0.2)
    assert row["area_mm2"] == pytest.approx(20, abs=0.1)
    assert row["position"] == pytest.approx([80, 50], abs=0.1)


def test_ceiling_between_walls_does_not_start_in_the_air(open_project):
    p = open_project()
    index = editing.add_primitive(p, "cube", [30, 30, 30], None, 0, None)
    x, y = p.describe()[index]["instances"][0]["position"][:2]
    editing.add_part(p, p.object(index), "negative", "cube", [40, 10, 10], [x, y, 15], "tunnel")
    found = analysis.analyze(p, p.object(index), 0)
    assert found["starts_in_air"] == {"count": 0}


@pytest.mark.parametrize(
    "kind, z, x, expected",
    [
        ("Support interface", 9.8, 80, 1),
        ("Support", 9.8, 80, 1),
        ("Outer wall", 9.8, 80, 0),
        ("Support", 5, 80, 0),
        ("Support", 9.8, 70, 0),
        ("Support", 12, 80, 0),
    ],
)
def test_support_that_reaches_the_part(open_project, tmp_path, kind, z, x, expected):
    path = tmp_path / "plate.gcode"
    lines = "".join(f"G1 X{x + side} Y40 Z{z} F3000\nG1 X{x + side} Y60 E1\n" for side in (-1, 1))
    path.write_text(f"M83\n;LAYER_CHANGE\n;Z:{z}\n;TYPE:{kind}\n{lines}", encoding="utf-8")
    p = open_project()
    found = analysis.analyze(p, hook(p), 0, lambda: gcode.toolpath(path))["starts_in_air"]
    assert (found["count"], found["supported"]) == (1, expected)
    assert found["largest"][0]["supported"] is bool(expected)


def test_raft_leaves_support_out(open_project, tmp_path):
    """A raft lifts the print, so its heights are not those of the model."""
    path = tmp_path / "plate.gcode"
    path.write_text(
        "M83\n;LAYER_CHANGE\n;Z:11.8\n;TYPE:Support\nG1 X80 Y40 Z11.8\nG1 X80 Y60 E1\n", encoding="utf-8"
    )
    p = open_project()
    obj = hook(p)
    p.settings.config["raft_layers"] = "8"
    found = analysis.analyze(p, obj, 0, lambda: gcode.toolpath(path))["starts_in_air"]
    assert found["count"] == 1 and "supported" not in found and "supported" not in found["largest"][0]


def test_support_under_one_end_does_not_hold_a_long_part(open_project, tmp_path):
    """What went wrong on a real model: a beam counted as held because a branch touched its tip."""
    p = open_project()
    index = editing.add_primitive(p, "cube", [10, 10, 30], None, 0, [50, 50])
    editing.add_part(p, p.object(index), "part", "cube", [60, 10, 5], [75, 50, 22.5], "arm")
    editing.add_part(p, p.object(index), "part", "cube", [40, 4, 10], [80, 50, 15], "beam")
    path = tmp_path / "plate.gcode"
    for length, held in ((2, False), (40, True)):
        path.write_text(
            f"M83\n;LAYER_CHANGE\n;Z:9.8\n;TYPE:Support\nG1 X60 Y50 Z9.8 F3000\nG1 X{60 + length} Y50 E1\n",
            encoding="utf-8",
        )
        found = analysis.analyze(p, p.object(index), 0, lambda: gcode.toolpath(path))["starts_in_air"]
        assert found["largest"][0]["supported"] is held, length
