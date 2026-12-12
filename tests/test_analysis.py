import math

import pytest

from anycubic_mcp import analysis, editing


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
