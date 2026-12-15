"""Every tool that edits the model, proved by the G-code the installed slicer makes from it."""

import itertools
import json
import zipfile

import pytest
from conftest import write_box_stl
from harness import PRINTER, grams, heights, moves, needs_slicer, run

pytestmark = needs_slicer


@pytest.fixture(scope="module")
def cube(tmp_path_factory):
    """One 20 mm cube in the middle of the bed."""
    folder = tmp_path_factory.mktemp("cube")
    stl = write_box_stl(folder / "cube.stl", 20, 20, 20)

    async def scenario(call):
        await call("project_import", paths=[str(stl)], printer=PRINTER)
        await call("object_transform", object=0, position=[130, 130])
        await call("settings_set", values={"brim_type": "no_brim", "skirt_loops": 0})
        await call("project_export", path=str(folder / "cube.3mf"))

    run(scenario)
    return folder / "cube.3mf"


class Bench:
    """A project open in the server, sliced on demand."""

    def __init__(self, call, folder):
        self.call, self.folder, self.count = call, folder, 0

    async def slice(self, plate=0):
        reply = (await self.call("plate_slice", plates=plate))["plates"][0]
        assert reply["not_applied"] == []
        assert "missing_objects" not in reply
        self.count += 1
        path = self.folder / f"{self.count}.gcode"
        await self.call("project_export", path=str(path), plate=plate)
        return reply, path.read_text("utf-8")


def bench(cube, folder, steps):
    async def scenario(call):
        await call("project_open", path=str(cube))
        await steps(call, Bench(call, folder))

    run(scenario)


def span(found, axis):
    values = [getattr(m, axis) for m in found]
    return [min(values), max(values)]


def test_primitives(cube, tmp_path):
    cases = {
        "cube": ([10, 12, 8], [10, 12, 8], 960),
        "cylinder": ([14, 10], [14, 14, 10], 1539),
        "sphere": ([16], [16, 16, 16], 2145),
        "cone": ([16, 12], [16, 16, 12], 804),
        "disc": ([18, 2], [18, 18, 2], 509),
        "torus": ([12, 6], [24, 24, 6], 1599),
    }

    async def steps(call, b):
        await call("settings_set", values={"sparse_infill_density": "100%"})
        for shape, (size, box, volume) in cases.items():
            made = await call("object_add_primitive", shape=shape, size=size, name=f"my {shape}")
            assert made["instances"][0]["size"] == pytest.approx(box, abs=0.03)
            await call("object_set_printable", objects=[0], printable=False)
            reply, text = await b.slice()
            found = moves(text)
            assert span(found, "x") == pytest.approx([130 - box[0] / 2, 130 + box[0] / 2], abs=0.6)
            assert reply["max_z"] == pytest.approx(box[2], abs=0.2)
            # Filament of 1.75 mm: the plastic pushed is the volume of the shape.
            assert grams(found) * 2.405 == pytest.approx(volume, rel=0.12), shape
            await call("object_delete", objects=[1])

    bench(cube, tmp_path, steps)


def test_rename_and_mirror(cube, tmp_path):
    async def steps(call, b):
        # A tower on the left of a base: mirrored along X it must print on the right.
        await call("object_transform", object=0, size=[30, 20, 4])
        await call(
            "part_add", object=0, type="part", shape="cube", size=[5, 20, 20], position=[117.5, 130, 10]
        )
        await call("object_rename", object=0, name="Peça grande")
        await call("object_rename", object=0, part=1, name="tower")
        _, text = await b.slice()
        assert span([m for m in moves(text) if m.z > 6], "x")[1] < 121
        await call("object_mirror", objects=[0], axis="x")
        _, text = await b.slice()
        assert span([m for m in moves(text) if m.z > 6], "x")[0] > 139
        row = (await call("object_list"))["objects"][0]
        assert (row["name"], row["parts"][1]["name"]) == ("Peça grande", "tower")
        assert "cannot" in await call.refused("object_rename", object=0, name="a/b")
        await call("project_export", path=str(tmp_path / "named.3mf"))
        assert (await call("project_open", path=str(tmp_path / "named.3mf")))["objects"] == ["Peça grande"]
        await b.slice()

    bench(cube, tmp_path, steps)


def test_height_ranges(cube, tmp_path):
    async def steps(call, b):
        before = moves((await b.slice())[1])
        ranges = [
            {"min_z": 5, "max_z": 10, "settings": {"layer_height": 0.1}},
            {"min_z": 10, "max_z": 15, "settings": {"wall_loops": 6}},
        ]
        await call("object_set_height_ranges", object=0, ranges=ranges)
        _, text = await b.slice()
        steps_ = heights(text)
        assert (len(steps_), steps_.count(0.1)) == (125, 50)
        walls = lambda found, low, high: grams(found, "Inner wall", lambda m: low < m.z < high)
        after = moves(text)
        assert walls(after, 11, 14) > 3 * walls(before, 11, 14)
        assert walls(after, 16, 19) == pytest.approx(walls(before, 16, 19), rel=0.02)
        overlapping = [{"min_z": 0, "max_z": 6}, {"min_z": 5, "max_z": 9}]
        assert "overlap" in await call.refused("object_set_height_ranges", object=0, ranges=overlapping)
        await call("object_set_height_ranges", object=0, ranges=[])
        assert len(heights((await b.slice())[1])) == 100

    bench(cube, tmp_path, steps)


def test_variable_layer_height(cube, tmp_path):
    async def steps(call, b):
        await call("object_add_primitive", shape="sphere", size=[30])
        await call("object_delete", objects=[0])
        made = await call("object_set_variable_layer_height", object=0, action="adaptive", quality=0.2)
        assert made["layer_height_profile"]["min_height"] < 0.12
        _, text = await b.slice()
        rows = heights(text)
        middle, top = rows[len(rows) // 2], rows[-3]
        assert middle > 0.2 and top < 0.12
        assert sum(rows) == pytest.approx(30, abs=0.1)
        await call(
            "object_set_variable_layer_height", object=0, action="custom", points=[[0, 0.2], [30, 0.1]]
        )
        rows = heights((await b.slice())[1])
        assert rows[2] > 0.19 and rows[-2] < 0.11
        # Turned on its side the profile no longer fits, so it goes; a wrong one would be ignored in silence.
        row = await call("object_transform", object=0, size=[20, 20, 20])
        assert "layer_height_profile" not in row
        await call("object_set_variable_layer_height", object=0, action="custom", points=[[0, 0.1]])
        await call("object_set_variable_layer_height", object=0, action="reset")
        assert len(heights((await b.slice())[1])) == 100

    bench(cube, tmp_path, steps)


def test_brim_ears(cube, tmp_path):
    async def steps(call, b):
        assert not grams(moves((await b.slice())[1]), "Brim")
        await call("object_transform", object=0, rotate=[0, 0, 90], position=[100, 100])
        ears = [{"position": [110, 110], "radius": 6}, {"position": [90, 90]}]
        assert (await call("object_set_brim_ears", object=0, points=ears))["brim_type"] == "painted"
        brim = [m for m in moves((await b.slice())[1]) if m.type == "Brim"]
        corners = {(m.x > 100, m.y > 100) for m in brim if abs(m.x - 100) > 10.5 and abs(m.y - 100) > 10.5}
        assert corners == {(True, True), (False, False)}
        assert max(m.x for m in brim) == pytest.approx(116, abs=1.5)  # arcs: only their ends are seen
        assert min(m.x for m in brim) == pytest.approx(85, abs=1.5)
        await call("object_set_brim_ears", object=0, points=[])
        assert not grams(moves((await b.slice())[1]), "Brim")

    bench(cube, tmp_path, steps)


def test_part_types(cube, tmp_path):
    async def steps(call, b):
        plain = moves((await b.slice())[1])
        inside = lambda m: abs(m.x - 130) < 3.5 and abs(m.y - 130) < 3.5 and 8 < m.z < 12
        shape = {"shape": "cube", "size": [10, 10, 10], "position": [130, 130, 10]}

        await call("part_add", object=0, type="modifier", settings={"sparse_infill_density": "80%"}, **shape)
        dense = moves((await b.slice())[1])
        assert grams(dense, where=inside) > 3 * grams(plain, where=inside)
        await call("settings_set", values={"sparse_infill_density": "15%"}, object=0, part=1)
        assert grams(moves((await b.slice())[1]), where=inside) < 2 * grams(plain, where=inside)

        await call("part_change_type", object=0, part=1, type="negative")
        assert grams(moves((await b.slice())[1]), where=inside) == 0

        await call("part_change_type", object=0, part=1, type="part")
        assert grams(moves((await b.slice())[1])) == pytest.approx(grams(plain), rel=0.1)

        await call("part_delete", object=0, part=1)
        assert "only solid part" in await call.refused("part_change_type", object=0, part=0, type="negative")
        assert grams(moves((await b.slice())[1])) == pytest.approx(grams(plain), rel=0.01)
        assert "only solid part" in await call.refused("part_delete", object=0, part=0)

    bench(cube, tmp_path, steps)


def test_support_blocker_and_enforcer(cube, tmp_path):
    async def steps(call, b):
        # A wide plate on the cube: its overhang needs support all around.
        await call(
            "part_add", object=0, type="part", shape="cube", size=[60, 20, 3], position=[130, 130, 21.5]
        )
        await call("settings_set", values={"enable_support": True, "support_type": "normal(auto)"})

        def sides(text):
            found = [m for m in moves(text) if m.type.startswith("Support") and m.z < 19]
            return grams(found, where=lambda m: m.x < 120), grams(found, where=lambda m: m.x > 140)

        left, right = sides((await b.slice())[1])
        assert left > 0 and right > 0
        zone = {"shape": "cube", "size": [22, 24, 4], "position": [110, 130, 19]}
        await call("part_add", object=0, type="support_blocker", **zone)
        left, right = sides((await b.slice())[1])
        assert left == 0 and right > 0
        await call("part_change_type", object=0, part=2, type="support_enforcer")
        await call("settings_set", values={"support_type": "normal(manual)"})
        left, right = sides((await b.slice())[1])
        assert left > 0 and right == 0

    bench(cube, tmp_path, steps)


def test_assemble_boolean_split(cube, tmp_path):
    async def steps(call, b):
        one = grams(moves((await b.slice())[1]))
        await call("object_add_primitive", shape="cube", size=[10, 10, 10], position=[170, 130])
        joined = await call("object_assemble", objects=[0, 1], name="pair")
        assert (joined["object"], joined["parts"], joined["object_count"]) == (0, 2, 1)
        reply, text = await b.slice()
        assert reply["instances"] == 1
        assert span(moves(text), "x") == pytest.approx([120, 175], abs=0.6)

        # Fused into one mesh, then taken apart again into two objects.
        assert (await call("part_boolean", object=0, operation="union"))["parts"] == 1
        assert (await call("object_split", object=0, into="parts"))["parts"] == 2
        await call("part_boolean", object=0, operation="union")
        assert (await call("object_split", object=0))["objects"] == [0, 1]
        reply, text = await b.slice()
        assert reply["instances"] == 2
        assert span(moves(text), "x") == pytest.approx([120, 175], abs=0.6)
        assert "nothing to split" in await call.refused("object_split", object=0)

        # A hole made for good: the same as a negative part, but in the mesh.
        await call("object_delete", objects=[1])
        await call(
            "part_add", object=0, type="negative", shape="cylinder", size=[12, 40], position=[130, 130, 10]
        )
        await call("part_boolean", object=0, operation="difference")
        row = (await call("object_list", detail=True))["objects"][0]
        assert [p["open_edges"] for p in row["parts"]] == [0]
        assert row["parts"][0]["volume_cm3"] == pytest.approx(8 - 2.262, abs=0.01)
        found = moves((await b.slice())[1])
        assert grams(found, where=lambda m: (m.x - 130) ** 2 + (m.y - 130) ** 2 < 5**2) == 0
        assert grams(found) != pytest.approx(one, rel=0.01)

    bench(cube, tmp_path, steps)


def test_cut(cube, tmp_path):
    async def steps(call, b):
        assert "does not pass" in await call.refused("object_cut", object=0, z=30)
        pieces = (await call("object_cut", object=0, z=12))["pieces"]
        assert pieces == {"upper": 0, "lower": 1}
        sizes = [o["instances"][0]["size"] for o in (await call("object_list"))["objects"]]
        assert sizes == [[20, 20, 8], [20, 20, 12]]
        await call("object_arrange")
        reply, _ = await b.slice()
        assert (reply["instances"], reply["max_z"]) == (2, 12)
        await call("undo")
        await call("undo")
        assert len((await call("object_list"))["objects"]) == 1
        # Along the diagonal, keeping the upper half, which then lies on the cut.
        await call("object_cut", object=0, point=[130, 130, 10], normal=[0, 1, 1], keep="upper")
        row = (await call("object_list", detail=True))["objects"][0]
        assert row["instances"][0]["size"] == pytest.approx([20, 28.284, 14.142], abs=0.01)
        assert row["parts"][0]["volume_cm3"] == pytest.approx(4, abs=0.001)
        assert (await b.slice())[0]["max_z"] == pytest.approx(14.142, abs=0.2)

    bench(cube, tmp_path, steps)


def test_simplify(cube, tmp_path):
    async def steps(call, b):
        await call("object_add_primitive", shape="sphere", size=[30])
        await call("object_delete", objects=[0])
        before = grams(moves((await b.slice())[1]))
        made = await call("object_simplify", object=0, tolerance=0.05)
        assert made["triangles_after"] < made["triangles_before"] / 2
        assert grams(moves((await b.slice())[1])) == pytest.approx(before, rel=0.02)

    bench(cube, tmp_path, steps)


def test_filament_slots(cube, tmp_path):
    async def steps(call, b):
        await call("object_add_primitive", shape="cube", size=[20, 20, 20], position=[170, 130])
        await call("filament_set_colour", filament_slot=1, colour="#ff0000")
        silk = "Anycubic PLA Silk @Anycubic Kobra X 0.4 nozzle"
        assert (await call("filament_add", colour="#00FF00"))["filament_slot"] == 2
        assert (await call("filament_add", colour="#0000FF", preset=silk))["filament_slots"] == 3
        rows = (await call("filament_list"))["filaments"]
        assert [r["colour"] for r in rows] == ["#FF0000", "#00FF00", "#0000FF"]
        assert rows[2]["preset"] == silk

        await call("object_set_filament", objects=[1], filament_slot=2)
        reply, text = await b.slice()
        body = [m for m in moves(text) if m.type not in ("Prime tower", "Skirt")]
        assert {m.tool for m in body if m.x < 145 and 115 < m.y < 145} == {1}
        assert {m.tool for m in body if m.x > 155 and 115 < m.y < 145} == {2}
        assert [f["g"] > 0 for f in reply["filaments"]] == [True, True, False]
        assert reply["filament_changes"] > 50
        features = (await call("plate_slice_stats"))["features"]
        assert sum(f["time_s"] for f in features) == pytest.approx(reply["time_s"], rel=0.01)
        assert next(f for f in features if f["type"] == "Filament change")["time_s"] > reply["time_s"] / 4
        assert sum(f["filament_g"] for f in features) == pytest.approx(reply["filament_g"], abs=0.1)
        infill = sum(m.e for m in moves(text) if m.type == "Sparse infill") * 2.405 * 1.24 / 1000
        assert next(f for f in features if f["type"] == "Sparse infill")["filament_g"] == pytest.approx(
            infill, rel=0.02
        )

        # Slot 1 goes: what used it takes slot 2, which becomes 1; the silk one becomes 2.
        await call("object_set_filament", objects=[1], filament_slot=3)
        assert (await call("filament_delete", filament_slot=1))["filament_slots"] == 2
        rows = (await call("filament_list"))["filaments"]
        assert [(r["colour"], r["objects"]) for r in rows] == [("#00FF00", [0]), ("#0000FF", [1])]
        _, text = await b.slice()
        body = [m for m in moves(text) if m.x > 155 and 115 < m.y < 145 and m.type == "Outer wall"]
        assert {m.tool for m in body} == {2}

    bench(cube, tmp_path, steps)


def test_filament_of_a_part_and_a_range(cube, tmp_path):
    async def steps(call, b):
        await call("filament_add", colour="#00FF00")
        await call(
            "part_add", object=0, type="part", shape="cube", size=[10, 10, 5], position=[130, 130, 22.5]
        )
        await call("object_set_filament", objects=[0], part=1, filament_slot=2)
        on_cube = lambda m: 119 < m.x < 141 and 119 < m.y < 141
        body = [m for m in moves((await b.slice())[1]) if on_cube(m)]
        assert {m.tool for m in body if m.z < 19.9} == {1}
        assert {m.tool for m in body if m.z > 20.5} == {2}
        await call("part_delete", object=0, part=1)
        await call(
            "object_set_height_ranges", object=0, ranges=[{"min_z": 5, "max_z": 8, "filament_slot": 2}]
        )
        body = [m for m in moves((await b.slice())[1]) if on_cube(m) and m.type != "Prime tower"]
        assert {m.tool for m in body if 5.3 < m.z < 7.9} == {2}
        assert {m.tool for m in body if m.z < 4.9 or m.z > 8.3} == {1}

    bench(cube, tmp_path, steps)


def test_a_shorter_part_in_the_colour_shown(cube, tmp_path):
    async def steps(call, b):
        # A raised letter's way: the part beside the cube is cut to half its height on the same base.
        await call("filament_add", colour="#2040E0")
        await call(
            "part_add", object=0, type="part", shape="cube", size=[10, 20, 20], position=[145, 130, 10]
        )
        await call("object_set_filament", objects=[0], part=1, filament_slot=2)
        made = await call("part_transform", object=0, part=1, scale=[1, 1, 0.5])
        assert made["size"] == pytest.approx([10, 20, 10])
        assert made["object"]["instances"][0]["size"] == pytest.approx([30, 20, 20])
        found = [m for m in moves((await b.slice())[1]) if m.type != "Prime tower" and 119 < m.y < 141]
        side = [m for m in found if m.x > 141]
        assert side and max(m.z for m in side) == pytest.approx(10, abs=0.3)
        assert {m.tool for m in side} == {2}
        assert max(m.z for m in found) == pytest.approx(20, abs=0.3)
        reply = await call.client.call_tool("plate_preview", {"show": "slice", "colour_by": "filament"})
        assert not reply.is_error, reply.content[0].text
        key = json.loads(reply.content[1].text)["colours"]
        assert key["filament 2"] == "#2040E0" and "filament 1" in key
        await call("undo")
        assert (await call("object_list", detail=True))["objects"][0]["parts"][1]["size"] == [10, 20, 20]

    bench(cube, tmp_path, steps)


def test_layer_gcode(cube, tmp_path):
    async def steps(call, b):
        await call("filament_add", colour="#00FF00")
        await b.slice()
        add = [
            {"type": "pause", "z": 5, "message": "nut"},
            {"type": "custom", "layer": 50, "gcode": "M117 HALF\nM117 WAY"},
            {"type": "change_filament", "z": 15, "filament_slot": 2},
        ]
        reply = await call("plate_set_custom_gcode", add=add)
        assert [c["z"] for c in reply["layer_gcode"]] == [5, 10, 15]
        assert "message" in reply["note"]
        _, text = await b.slice()

        def at(marker):
            return text[: text.index(marker)].rsplit("\n;Z:", 1)[1].split("\n")[0]

        assert at(";PAUSE_PRINT") == "5"
        assert at("\nM117 HALF\nM117 WAY\n") == "10"
        body = [m for m in moves(text) if 119 < m.x < 141 and 119 < m.y < 141]
        assert {m.tool for m in body if m.z < 14.9} == {1}
        assert {m.tool for m in body if m.z > 15.1} == {2}
        assert "already an entry" in await call.refused(
            "plate_set_custom_gcode", add=[{"type": "pause", "z": 5}]
        )
        await call("plate_set_custom_gcode", remove=[{"z": 5}])
        assert ";PAUSE_PRINT" not in (await b.slice())[1]
        await call("plate_set_custom_gcode", clear=True)
        assert "M117 HALF" not in (await b.slice())[1]

    bench(cube, tmp_path, steps)


def test_plates(cube, tmp_path):
    async def steps(call, b):
        await call("object_add_primitive", shape="cylinder", size=[10, 30], name="post", position=[60, 60])
        assert (await call("plate_add", name="Second"))["plate"] == 1
        moved = await call("object_transform", object=1, plate=1)
        assert (moved["instances"][0]["plate"], moved["instances"][0]["position"]) == (1, [60, 60, 0])
        first, second = await b.slice(0), await b.slice(1)
        assert (first[0]["max_z"], second[0]["max_z"]) == (20, 30)

        # Enough plates to change the grid they sit on: everything must stay put on its own plate.
        assert (await call("plate_duplicate", plate=1))["objects"] == [2]
        await call("plate_add")
        assert (await call("plate_add"))["plates"] == 5
        await call("plate_rename", plate=2, name="Copy")
        for plate, (x, z) in {0: (130, 20), 1: (60, 30), 2: (60, 30)}.items():
            reply, text = await b.slice(plate)
            assert reply["max_z"] == z
            assert sum(span(moves(text), "x")) / 2 == pytest.approx(x, abs=0.3)
        rows = (await call("plate_list"))["plates"]
        assert [(r["name"], r["objects"]) for r in rows] == [
            ("", [0]), ("Second", [1]), ("Copy", [2]), ("", []), ("", []),
        ]  # fmt: skip

        assert "holds post" in await call.refused("plate_delete", plate=1)
        assert (await call("plate_delete", plate=1, delete_objects=True))["deleted_objects"] == ["post"]
        reply, text = await b.slice(1)
        assert reply["max_z"] == 30
        assert sum(span(moves(text), "x")) / 2 == pytest.approx(60, abs=0.3)
        path = tmp_path / "plates.3mf"
        await call("project_export", path=str(path))
        assert 'value="Copy"' in zipfile.ZipFile(path).read("Metadata/model_settings.config").decode()
        await call("project_open", path=str(path))  # a project with named plates slices as well
        assert len((await call("plate_slice", plates="all"))["plates"]) == 2

    bench(cube, tmp_path, steps)


def test_plate_settings(cube, tmp_path):
    async def steps(call, b):
        await call("object_transform", object=0, position=[60, 130])
        await call("object_add_primitive", shape="cube", size=[20, 20, 20], position=[200, 130])
        await call("filament_add", colour="#00FF00")
        await call("plate_set_settings", plate=0, values={"curr_bed_type": "Cool Plate"})
        _, text = await b.slice()
        assert "\n; curr_bed_type = Cool Plate" in text
        await call(
            "plate_set_settings", plate=0, values={"print_sequence": "by object", "curr_bed_type": None}
        )
        found = moves((await b.slice())[1])
        first = [m.x < 130 for m in found]
        assert sum(a != b_ for a, b_ in itertools.pairwise(first)) == 1  # one object, then the other
        await call("plate_set_settings", plate=0, values={"spiral_mode": True})
        assert not grams(moves((await b.slice())[1]), "Sparse infill")
        await call("plate_set_settings", plate=0, values={"spiral_mode": None, "print_sequence": None})
        assert (await call("plate_list"))["plates"][0]["settings"] == {}
        await call("object_set_filament", objects=[1], filament_slot=2)
        for order in ([1, 2], [2, 1]):
            await call("plate_set_settings", plate=0, values={"first_layer_print_sequence": order})
            found = [
                m
                for m in moves((await b.slice())[1])
                if m.z < 0.25 and m.type in ("Bottom surface", "Outer wall")
            ]
            assert found[0].tool == order[0]

    bench(cube, tmp_path, steps)


def test_undo_and_redo(cube, tmp_path):
    async def steps(call, b):
        first = (await b.slice())[0]
        await call("settings_set", values={"wall_loops": 5})
        await call("object_clone", objects=[0], count=2)
        await call("object_cut", object=0, z=10)
        assert (await call("undo")) == {"undo_depth": 2, "redo_depth": 1}
        await call("undo")
        await call("undo")
        # Back where it was: the first slice is valid again and can be exported.
        await call("project_export", path=str(tmp_path / "first.gcode"))
        assert (await call("plate_slice_stats"))["time_s"] == first["time_s"]
        assert "nothing to undo" in await call.refused("undo")
        for _ in range(3):
            await call("redo")
        assert len((await call("object_list"))["objects"]) == 4
        await call("object_arrange")
        assert (await b.slice())[0]["instances"] == 4

    bench(cube, tmp_path, steps)


def test_analysis_agrees_with_the_slicer(cube, tmp_path):
    async def steps(call, b):
        await call("object_add_primitive", shape="cone", size=[60, 21], position=[130, 130])
        await call("object_delete", objects=[0])
        await call("object_transform", object=0, rotate=[180, 0, 0])
        await call("object_cut", object=0, z=5, keep="upper")  # a foot to stand on
        found = await call("object_analyze", object=0)
        assert [row["area_cm2"] > 0 for row in found["overhangs"]] == [False, False, True]
        await call("settings_set", values={"enable_support": True, "support_type": "normal(auto)"})
        for threshold, expected in ((30, False), (45, True)):
            await call("settings_set", values={"support_threshold_angle": threshold})
            lines = {m.type for m in moves((await b.slice())[1])}
            assert ("Support" in lines) is expected, threshold

    bench(cube, tmp_path, steps)


def test_parts_that_start_in_the_air_and_their_support(cube, tmp_path):
    """Supports from the bed only leave out what hangs over the object itself."""

    async def steps(call, b):
        await call("object_add_primitive", shape="cube", size=[60, 40, 4], position=[130, 130])
        await call("object_delete", objects=[0])
        for size, position in (
            ([10, 10, 30], [110, 130, 15]),
            ([40, 10, 5], [125, 130, 27.5]),
            ([6, 6, 10], [142, 130, 20]),
        ):
            await call("part_add", object=0, type="part", shape="cube", size=size, position=position)
        found = (await call("object_analyze", object=0))["starts_in_air"]
        assert found["count"] == 1 and "supported" not in found
        assert found["largest"][0]["z"] == pytest.approx(15, abs=0.2)
        await call("settings_set", values={"enable_support": True, "support_type": "normal(auto)"})
        for bed_only, expected in ((True, 0), (False, 1)):
            await call("settings_set", values={"support_on_build_plate_only": bed_only})
            await b.slice()
            found = (await call("object_analyze", object=0))["starts_in_air"]
            assert found["supported"] == expected, bed_only

    bench(cube, tmp_path, steps)


def test_wall_thinner_than_a_line_is_not_printed(cube, tmp_path):
    async def steps(call, b):
        await call("object_add_primitive", shape="cube", size=[60, 0.3, 10], position=[130, 60])
        assert [r["percent"] for r in (await call("object_analyze", object=1))["thin"]] == [100, 100]
        refusal = await call.refused("plate_slice", plates=0)  # nothing of the wall would be printed
        assert "first layer" in refusal
        await call("object_add_primitive", shape="cube", size=[60, 1.2, 10], position=[130, 100])
        await call("object_assemble", objects=[1, 2])
        assert [r["percent"] for r in (await call("object_analyze", object=1))["thin"]] == [20, 20]
        printed = [m for m in moves((await b.slice())[1]) if m.type == "Outer wall"]
        assert not [m for m in printed if m.y < 70]
        assert [m for m in printed if 90 < m.y < 110]

    bench(cube, tmp_path, steps)


def test_object_standing_on_a_point(cube, tmp_path):
    """The slicer gives up without a reason, so the server looks for one."""

    async def steps(call, b):
        await call("object_add_primitive", shape="cone", size=[20, 20], position=[170, 130], name="top")
        await call("object_transform", object=1, rotate=[180, 0, 0])
        message = await call.refused("plate_slice", wait_s=50)
        assert "'top'" in message and "first layer" in message and "Errors" not in message
        compared = await call("plate_compare", variants={"walls": {"wall_loops": 3}})
        assert all("'top'" in row["error"] for row in compared["variants"])

    bench(cube, tmp_path, steps)


def test_split_keeps_the_names_of_parts(cube, tmp_path):
    async def steps(call, b):
        await call("object_add_primitive", shape="cube", size=[10, 10, 10], position=[170, 130], name="lid")
        await call("object_rename", object=0, name="box")
        await call("object_assemble", objects=[0, 1], name="pair")
        await call("object_split", object=0)
        assert [o["name"] for o in (await call("object_list"))["objects"]] == ["box", "lid"]

    bench(cube, tmp_path, steps)


def test_filament_of_parts_that_are_copies(cube, tmp_path):
    async def steps(call, b):
        await call("filament_add", colour="#00FF00")
        await call("object_clone", objects=[0], arrange=False)
        places = [{"object": 0, "position": [90, 130]}, {"object": 1, "position": [170, 130]}]
        await call("object_transform_many", moves=places)
        pair = (await call("object_assemble", objects=[0, 1]))["object"]
        await call("object_set_filament", objects=[pair], part=0, filament_slot=2)
        reply, text = await b.slice()
        body = [m for m in moves(text) if m.type == "Outer wall"]
        assert {m.tool for m in body if m.x < 110} == {2}
        assert {m.tool for m in body if m.x > 150} == {1}
        assert list(reply["object_filaments"].values()) == [[1, 2]]
        await call("object_set_filament", objects=[pair], filament_slot=2)
        assert {m.tool for m in moves((await b.slice())[1])} == {2}

    bench(cube, tmp_path, steps)


def test_order_and_purge_one_object_after_another(cube, tmp_path):
    async def steps(call, b):
        await call("filament_add", colour="#00FF00")
        await call("object_clone", objects=[0], arrange=False)
        places = [{"object": 0, "position": [60, 60]}, {"object": 1, "position": [200, 200]}]
        await call("object_transform_many", moves=places)
        await call("object_set_filament", objects=[1], filament_slot=2)
        await call("settings_set", values={"print_sequence": "by object", "enable_prime_tower": 0})
        first = lambda text: next(m for m in moves(text) if m.type == "Outer wall").x
        reply, text = await b.slice()
        assert first(text) < 100
        assert [row["slot"] for row in reply["filament_order"]] == [1, 2]
        assert (reply["filament_changes"], reply["purge_between_objects_g"] > 0.1) == (1, True)
        await call("object_reorder", order=[1, 0])
        reply, text = await b.slice()
        assert first(text) > 160
        assert [row["slot"] for row in reply["filament_order"]] == [2, 1]

    bench(cube, tmp_path, steps)
