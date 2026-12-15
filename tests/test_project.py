import json
import zipfile

import numpy as np
import pytest
from conftest import write_project

from anycubic_mcp import archive, editing, solids
from anycubic_mcp.errors import ToolError
from anycubic_mcp.mesh import primitive, read_meshes, write_stl
from anycubic_mcp.project import Project, filament_of, is_project, metadata, signed_volume


def placed(project, index, instance=0):
    return project.describe()[index]["instances"][instance]


def test_reads_the_scene(open_project):
    rows = open_project().describe(detail=True)
    assert [r["name"] for r in rows] == ["box 0", "box 1"]
    assert rows[0]["instances"][0] == {
        "index": 0, "plate": 0, "printable": True, "size": [30, 20, 10], "position": [100, 100, 0],
    }  # fmt: skip
    assert rows[0]["parts"] == [
        {
            "index": 0,
            "name": "box 0",
            "type": "part",
            "size": [30, 20, 10],
            "triangles": 12,
            "volume_cm3": 6.0,
            "open_edges": 0,
        }
    ]


def test_transform_turns_about_the_centre_and_lands_on_the_bed(open_project):
    p = open_project()
    p.transform(p.object(0), rotate=[0, 90, 0])
    assert placed(p, 0) | {"size": [10, 20, 30], "position": [100, 100, 0]} == placed(p, 0)
    p.transform(p.object(0), position=[50, 60], scale=2)
    assert placed(p, 0)["size"] == [20, 40, 60]
    assert placed(p, 0)["position"] == [50, 60, 0]
    p.transform(p.object(0), mode="absolute", rotate=[0, 0, 0], scale=1)
    assert placed(p, 0)["size"] == [30, 20, 10]
    p.transform(p.object(0), translate=[1, 2, 3], drop_to_bed=False)
    assert placed(p, 0)["position"] == [51, 62, 3]


def test_rotation_order_and_direction(open_project):
    p = open_project(boxes=((30, 20, 10),))
    obj = p.object(0)
    p.transform(obj, rotate=[90, 0, 90])
    # +Y goes to +Z with the turn about X; +X goes to +Y with the turn about Z
    linear = np.array([float(v) for v in obj.instances[0].item.get("transform").split()]).reshape(4, 3)[:3]
    assert np.allclose(linear, [[0, 1, 0], [0, 0, 1], [1, 0, 0]], atol=1e-9)


def test_size_keeps_proportions_with_one_value(open_project):
    p = open_project()
    p.transform(p.object(0), size=[60, None, None])
    assert placed(p, 0)["size"] == [60, 40, 20]
    p.transform(p.object(0), size=[30, 40, None])
    assert placed(p, 0)["size"] == [30, 40, 20]


@pytest.mark.parametrize("bad", [{"scale": 0}, {"scale": [1, -1, 1]}, {"size": [None] * 3}, {"rotate": [1, 2]},
                                 {"scale": 2, "size": [1, 1, 1]}, {"instance": 3}])  # fmt: skip
def test_transform_refuses_nonsense(open_project, bad):
    p = open_project()
    with pytest.raises(ToolError):
        p.transform(p.object(0), **bad)
    assert p.revision == 0


def test_clone_arrange_delete(open_project):
    p = open_project()
    assert p.clone([0], 3) == [2, 3, 4]
    assert p.arrange(0, 5, False) == 5
    boxes = [p.bounds(o, i) for o in p.objects() for i in o.instances]
    for n, a in enumerate(boxes):
        assert not p.outside_bed(a, 0)
        for b in boxes[n + 1 :]:
            gap = np.maximum(a[0, :2] - b[1, :2], b[0, :2] - a[1, :2]).max()
            assert gap >= 5 - 1e-6
    assert p.delete([0, 2]) == ["box 0", "box 0 (2)"]
    assert [r["name"] for r in p.describe()] == ["box 1", "box 0 (3)", "box 0 (4)"]
    assert len(p.plates[0].findall("model_instance")) == 3


def test_arrange_turns_boxes_when_that_is_the_only_way(open_project):
    p = open_project(boxes=((60, 190, 5),) * 3 + ((190, 12, 5),))
    with pytest.raises(ToolError, match="do not fit"):
        p.arrange(0, 2, False)
    assert p.revision == 0
    p = open_project(boxes=((20, 180, 5), (180, 20, 5)))
    with pytest.raises(ToolError, match="do not fit"):
        p.arrange(0, 2, False)
    p.arrange(0, 2, True)
    assert placed(p, 0)["size"] == [180, 20, 5]


def test_arrange_names_a_spacing_that_fits(open_project):
    p = open_project(boxes=((98, 180, 5),) * 2)
    with pytest.raises(ToolError, match="They fit with spacing 4"):
        p.arrange(0, 10, False)
    assert p.revision == 0
    p.arrange(0, 4, False)
    p = open_project(boxes=((99.5, 180, 5),) * 2)
    with pytest.raises(ToolError, match="Remove some"):
        p.arrange(0, 10, False)


def test_plates_sit_side_by_side(open_project):
    p = open_project(boxes=((10, 10, 10),) * 3, plates=3)
    assert [placed(p, n)["plate"] for n in range(3)] == [0, 1, 2]
    assert placed(p, 1)["position"] == [100, 100, 0]
    assert p.plate_shift(1).tolist() == [240, 0]
    assert p.plate_shift(2).tolist() == [0, -240]


def test_outside_bed_is_reported(open_project):
    p = open_project()
    p.transform(p.object(0), position=[190, 100])
    assert placed(p, 0)["outside_bed"] is True
    p.transform(p.object(1), size=[None, None, 250])
    assert placed(p, 1)["outside_bed"] is True


def test_written_project_reads_back_and_drops_old_gcode(open_project, store, tmp_path):
    p = open_project()
    p.transform(p.object(0), position=[40, 50])
    p.settings.write({"layer_height": 0.28}, None)
    p.set_object_overrides(p.object(1), {"wall_loops": 5})
    target = tmp_path / "out.3mf"
    p.write(target)
    assert is_project(target)
    with zipfile.ZipFile(target) as z:
        assert z.testzip() is None
        assert "Metadata/plate_1.gcode" not in z.namelist()
        assert b"xmlns:BambuStudio" in z.read("3D/3dmodel.model")
        config = json.loads(z.read("Metadata/project_settings.config"))
    assert config["layer_height"] == "0.28"
    assert config["different_settings_to_system"] == ["layer_height", "", ""]
    folder = tmp_path / "again"
    folder.mkdir()
    again = Project(target, folder, store)
    assert again.describe() == p.describe()
    assert again.describe()[1]["overrides"] == {"wall_loops": "5"}


def test_object_overrides_can_be_removed_and_are_checked(open_project):
    p = open_project()
    p.set_object_overrides(p.object(0), {"wall_loops": 5})
    p.set_object_overrides(p.object(0), {"wall_loops": None})
    assert p.object_overrides(p.object(0)) == {}
    with pytest.raises(ToolError, match="not a process setting"):
        p.set_object_overrides(p.object(0), {"nozzle_temperature": 200})


def test_merge_gives_new_ids(open_project):
    p, other = open_project(), open_project(boxes=((5, 6, 7),))
    other.object(0).settings.find("metadata[@key='extruder']").set("value", "3")
    assert p.merge(other, 0) == [2]
    assert placed(p, 2)["size"] == [5, 6, 7]
    assert p.object(2).settings.find("metadata[@key='extruder']").get("value") == "1"
    ids = [o.id for o in p.objects()]
    assert len(set(ids)) == 3
    with zipfile.ZipFile(p.file) as z:
        added = [n for n in z.namelist() if n.startswith("3D/Objects/import_")]
        assert len(added) == 1
        assert added[0].encode() in z.read("3D/_rels/3dmodel.model.rels")


def test_orientations_are_applied_relative_to_the_current_one(open_project):
    p = open_project()
    wanted = p.orientations()
    wanted[1, 0] = np.array([[0.0, 0, 1], [0, 1, 0], [-1, 0, 0]])
    assert p.apply_orientations(wanted, [0, 1]) == [1]
    assert placed(p, 1) | {"size": [40, 10, 10], "position": [100, 100, 0]} == placed(p, 1)


def test_plain_3mf_is_not_a_project(tmp_path):
    path = tmp_path / "plain.3mf"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
    assert not is_project(path)
    (tmp_path / "junk.3mf").write_text("no")
    with pytest.raises(ToolError, match="not a valid 3MF"):
        is_project(tmp_path / "junk.3mf")


def test_rewrite_keeps_compressed_members_as_they_are(tmp_path):
    source, target = tmp_path / "a.zip", tmp_path / "b.zip"
    with open(source, "wb") as raw:  # unseekable output makes zipfile write data descriptors
        raw.seekable = None

        class Stream:
            write, flush = raw.write, raw.flush

        with zipfile.ZipFile(Stream(), "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("big", b"x" * 100_000)
            z.writestr("edit", b"old")
            z.writestr("gone", b"gone")
            z.writestr("ção.txt", b"name")
    archive.rewrite(source, target, {"edit": b"new", "more": b"1"}, lambda n: n == "gone")
    with zipfile.ZipFile(target) as z:
        assert z.testzip() is None
        assert sorted(z.namelist()) == ["big", "edit", "more", "ção.txt"]
        assert z.read("big") == b"x" * 100_000
        assert z.read("edit") == b"new"
    assert not list(tmp_path.glob(".tmp-*"))


def test_mesh_reader_copes_with_extra_attributes_and_exponents():
    data = (
        b'<object id="7"><mesh><vertices><vertex x="1e1" y="-2.5E-1" z="0"/><vertex x="1" y="2" z="3" q="9"/>'
        b'</vertices><triangles><triangle v1="0" v2="1" v3="0" paint_color="4"/></triangles></mesh></object>'
    )
    mesh = read_meshes(data)["7"]
    assert mesh.vertices.tolist() == [[10, -0.25, 0], [1, 2, 3]]
    assert mesh.triangles.tolist() == [[0, 1, 0]]


def test_stl_holds_placed_geometry(open_project, tmp_path):
    p = open_project(boxes=((30, 20, 10),))
    path = tmp_path / "out.stl"
    assert write_stl(path, p.placed_meshes(p.object(0))) == 12
    data = path.read_bytes()
    assert len(data) == 84 + 50 * 12
    rows = np.frombuffer(data[84:], np.dtype([("n", "<f4", 3), ("p", "<f4", (3, 3)), ("a", "<u2")]))
    assert rows["p"].reshape(-1, 3).min(axis=0).tolist() == [85, 90, 0]
    centre = np.array([100, 100, 5])
    assert (np.einsum("ij,ij->i", rows["n"], rows["p"].mean(axis=1) - centre) > 0).all()  # normals point out


def test_source_file_is_never_written(tmp_path, store):
    source = write_project(tmp_path / "mine.3mf")
    before = source.read_bytes()
    folder = tmp_path / "w"
    folder.mkdir()
    p = Project(source, folder, store)
    p.settings.write({"layer_height": "0.1"}, None)
    p.write(tmp_path / "other.3mf")
    assert source.read_bytes() == before


def test_turns_the_slicer_made_on_import_are_undone(open_project):
    p = open_project(boxes=((30, 20, 10), (10, 10, 40)))
    obj = p.objects()[0]
    p.transform(obj, rotate=[0, 0, 90], position=[60, 70])
    assert p.unturn()
    low, high = p.bounds(p.objects()[0], p.objects()[0].instances[0])
    assert (high - low).tolist() == pytest.approx([30, 20, 10])
    assert ((low + high) / 2)[:2].tolist() == pytest.approx([60, 70])
    assert low[2] == pytest.approx(0)
    assert not p.unturn()


def test_extras_follow_their_object_when_numbers_shift(open_project, store, tmp_path):
    """The slicer numbers objects in these files by their place in the list, so deleting one moves the others."""
    p = open_project(boxes=((10, 10, 10), (20, 20, 20), (30, 30, 30)))
    editing.set_height_ranges(p, p.objects()[2], [{"min_z": 5, "max_z": 10, "settings": {"wall_loops": 5}}])
    editing.set_ears(p, p.objects()[2], 0, [{"position": [100, 100], "radius": 4}])
    p.delete([0])
    p.write(tmp_path / "out.3mf")
    with zipfile.ZipFile(tmp_path / "out.3mf") as z:
        ranges = z.read("Metadata/layer_config_ranges.xml").decode()
        ears = z.read("Metadata/brim_ear_points.txt").decode()
    assert '<object id="2">' in ranges and "wall_loops" in ranges
    assert "\nobject_id=2|" in ears
    (tmp_path / "again").mkdir()
    again = Project(tmp_path / "out.3mf", tmp_path / "again", store)
    assert "height_ranges" not in again.describe()[0]
    assert again.describe()[1]["height_ranges"][0]["settings"]["wall_loops"] == "5"


def test_undo_gives_back_every_kind_of_edit(open_project):
    p = open_project()
    before = [p.describe(), p.settings.config["layer_height"], p.filaments_on(0)]
    editing.add_primitive(p, "cube", [5, 5, 5], None, 0, [20, 20])
    p.settings.write({"layer_height": 0.12}, None)
    p.touch()
    editing.add_plate(p, "two")
    for _ in range(3):
        p.undo()
    assert [p.describe(), p.settings.config["layer_height"], p.filaments_on(0)] == before
    with pytest.raises(ToolError, match="nothing to undo"):
        p.undo()
    for _ in range(3):
        p.redo()
    assert (len(p.objects()), p.settings.config["layer_height"], len(p.plates)) == (3, "0.12", 2)


def joined_copies(p):
    """One object whose two parts share a mesh, and with it the number the 3MF gives a part."""
    p.clone([0], 1)
    p.set_filament([0, 2], 2)
    editing.assemble(p, [0, 2], "pair")
    return next(o for o in p.objects() if o.name == "pair")


def test_parts_that_share_a_mesh_have_settings_of_their_own(open_project):
    p = open_project(filament_colour=["#FFFFFF", "#000000"], filament_settings_id=["PLA @A", "PLA @A"])
    pair = joined_copies(p)
    assert len({part.id for part in p.parts(pair)}) == 1
    p.set_filament([pair.index], 1, part=0)
    assert [filament_of(part.settings) for part in p.parts(pair)] == [1, 2]
    p.set_filament([pair.index], 1)
    assert [metadata(part.settings, "extruder") for part in p.parts(pair)] == [None, None]


def test_one_of_two_parts_that_share_a_mesh_can_be_deleted(open_project):
    p = open_project(filament_colour=["#FFFFFF", "#000000"], filament_settings_id=["PLA @A", "PLA @A"])
    pair = joined_copies(p)
    p.set_filament([pair.index], 1, part=0)
    editing.delete_part(p, pair, 1)
    assert [filament_of(part.settings) for part in p.parts(p.object(pair.index))] == [1]


def test_copies_the_file_describes_once_get_settings_each(open_project):
    p = open_project(filament_colour=["#FFFFFF", "#000000"], filament_settings_id=["PLA @A", "PLA @A"])
    pair = joined_copies(p)
    pair.settings.remove(pair.settings.findall("part")[1])
    p.set_filament([pair.index], 1, part=1)
    assert [filament_of(part.settings) for part in p.parts(pair)] == [2, 1]


def test_reorder(open_project, store, tmp_path):
    p = open_project(boxes=((10, 10, 10), (20, 20, 20), (30, 30, 30)))
    p.extras.ranges[p.object(0).id] = []
    before = {o.name: p.bounds(o, o.instances[0]) for o in p.objects()}
    p.reorder([2, 0, 1])
    p.write(tmp_path / "out.3mf")
    (tmp_path / "again").mkdir()
    read = Project(tmp_path / "out.3mf", tmp_path / "again", store)
    assert [o.name for o in read.objects()] == ["box 2", "box 0", "box 1"]
    for obj in read.objects():
        assert np.allclose(read.bounds(obj, obj.instances[0]), before[obj.name])
    p.undo()
    assert [o.name for o in p.objects()] == ["box 0", "box 1", "box 2"]


@pytest.mark.parametrize("order", [[0], [0, 0], [0, 1, 2], [0, 5]])
def test_reorder_wants_every_object_once(open_project, order):
    p = open_project()
    with pytest.raises(ToolError, match="once"):
        p.reorder(order)
    assert p.revision == 0


@pytest.mark.parametrize("normal", [[0, 0, 1], [0, 0, -2], [1, 0, 0], [0, -1, 0], [0, 1, 1], [3, 2, -4]])
def test_cut_follows_the_plane(normal):
    """The library's own cut tilts the plane with x64 Python on Windows for ARM."""
    cube = primitive("cube", [20, 20, 20])
    for distance in (-4.0, 0.0, 2.0):
        front, back = solids.cut(cube, "cube", np.array(normal, dtype=float), distance)
        assert (front.vertices @ normal).min() == pytest.approx(distance, abs=1e-6)
        assert (back.vertices @ normal).max() == pytest.approx(distance, abs=1e-6)
        assert signed_volume(front) + signed_volume(back) == pytest.approx(8000)
