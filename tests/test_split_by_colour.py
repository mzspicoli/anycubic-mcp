"""The script that comes with the optimize-print skill: it is run as a person would, in a process of its own."""

import re
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
from conftest import FACES, box, write_box_stl

from anycubic_mcp import mesh

SCRIPT = Path(__file__).parents[1] / "skills/optimize-print/scripts/split_by_colour.py"
MIDDLE = ["--point", "0", "0", "0", "--normal", "0", "0", "1"]


def run(*args):
    done = subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, check=False
    )
    return done.returncode, done.stdout + done.stderr


def load(path):
    data = np.frombuffer(
        path.read_bytes()[84:], np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    )
    corners = data["v"].astype(float).reshape(-1, 3)
    return mesh.weld(mesh.Mesh(corners, np.arange(len(corners)).reshape(-1, 3)))


def volume(shape):
    a, b, c = shape.vertices[shape.triangles].transpose(1, 0, 2)
    return float((a * np.cross(b, c)).sum() / 6)


@pytest.fixture
def painted(tmp_path):
    """A 20 x 20 x 30 column, moved on the plate, whose upper half is painted with filament 3 and one divided face."""
    ring = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    corners = [(x, y, z) for z in range(0, 31, 5) for x, y in ring]
    corners += [(0, 0, 0), (0, 0, 30)]
    faces = []
    for level in range(6):
        for i in range(4):
            a, b = level * 4 + i, level * 4 + (i + 1) % 4
            code = "0C" if level >= 3 else ""
            faces += [(a, b, b + 4, code), (a, b + 4, a + 4, code)]
    faces += [((i + 1) % 4, i, 28, "") for i in range(4)] + [
        (24 + i, 24 + (i + 1) % 4, 29, "0C") for i in range(4)
    ]
    faces[-1] = (*faces[-1][:3], "0C0C3")
    points = "".join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in corners)
    triangles = "".join(
        f'<triangle v1="{a}" v2="{b}" v3="{c}"' + (f' paint_color="{code}"' if code else "") + "/>"
        for a, b, c, code in faces
    )
    path = tmp_path / "painted column.3mf"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "3D/3dmodel.model",
            '<model><resources><object id="2"><components><component p:path="/3D/Objects/a.model" objectid="1"/>'
            '</components></object></resources><build><item objectid="2" transform="1 0 0 0 1 0 0 0 1 100 50 0"/>'
            "</build></model>",
        )
        archive.writestr(
            "3D/Objects/a.model",
            f'<model><object id="1"><mesh><vertices>{points}</vertices><triangles>{triangles}</triangles></mesh>'
            "</object></model>",
        )
    return path


def test_border_found_where_the_paint_changes(painted):
    code, said = run("borders", painted)
    assert code == 0, said
    assert "divided by the paint: 1" in said
    (line,) = [line for line in said.splitlines() if line.startswith("0-3 |")]
    _, _, centre, normal, off, _ = line.split(" | ")
    assert np.allclose([float(x) for x in re.findall(r"-?[\d.]+", centre)], [100, 50, 15])
    assert np.allclose([float(x) for x in re.findall(r"-?[\d.]+", normal)], [0, 0, 1], atol=1e-6)
    assert off == "0.00 / 0.00"


def test_parts_fit_with_the_gap_asked_for(painted, tmp_path):
    out = tmp_path / "parts"
    code, said = run(
        "cut", painted, "--point", 100, 50, 15, "--normal", 0, 0, 1, "--clearance", 0.2, "--size", 6,
        "--height", 4, "--names", "stem", "hat", "--out", out,
    )  # fmt: skip
    assert code == 0, said
    assert "nothing in the way" in said
    assert "WARNING" not in said
    stem, hat = load(out / "stem.stl"), load(out / "hat.stl")
    assert mesh.open_edges(stem) == mesh.open_edges(hat) == 0
    assert np.allclose(stem.vertices.max(axis=0), [110, 60, 19], atol=0.01)  # 15 and a peg of 4
    assert np.allclose(hat.vertices.min(axis=0), [90, 40, 15], atol=0.01)
    assert volume(hat) == pytest.approx(20 * 20 * 15 - 6.4 * 6.4 * 4.4, rel=0.002)
    bed = load(out / "bed_hat.stl")
    assert np.allclose(bed.vertices.min(axis=0), 0, atol=1e-4)
    flat = bed.vertices[bed.triangles][:, :, 2].max(axis=1) < 1e-4  # the face of the cut, around the hole
    assert flat.any()


def test_top_is_turned_to_lie_on_its_cut(tmp_path):
    model = write_box_stl(tmp_path / "box.stl", 20, 20, 30)
    code, said = run("cut", model, "--point", 5, 0, 0, "--normal", 1, 0, 0, "--out", tmp_path / "o")
    assert code == 0, said
    assert np.allclose(load(tmp_path / "o/bed_top.stl").vertices.max(axis=0)[2], 5, atol=0.01)


def test_no_peg_keeps_the_volume(tmp_path):
    model = write_box_stl(tmp_path / "box.stl", 20, 20, 30)
    assert run("cut", model, *MIDDLE, "--peg", "none", "--out", tmp_path / "o")[0] == 0
    total = sum(volume(load(tmp_path / f"o/{name}.stl")) for name in ("base", "top"))
    assert total == pytest.approx(12000, rel=0.001)


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        (["--point", "0", "0", "99", "--normal", "0", "0", "1"], "does not go through"),
        (["--point", "0", "0", "0", "--normal", "0", "0", "0"], "no direction"),
        ([*MIDDLE, "--size", "30"], "smaller --size"),
        ([*MIDDLE, "--height", "14.5"], "smaller --height"),
        ([*MIDDLE, "--size", "-1"], "above 0"),
        ([*MIDDLE, "--names", "a", "a"], "choose others"),
        ([*MIDDLE, "--names", "Body", "body"], "choose others"),
        ([*MIDDLE, "--names", "a/b", "c"], "not a path"),
        (["--point", "nan", "0", "0", "--normal", "0", "0", "1"], "ordinary numbers"),
    ],
)
def test_refusals_write_nothing(tmp_path, extra, reason):
    model = write_box_stl(tmp_path / "box.stl", 20, 20, 30)
    code, said = run("cut", model, *extra, "--out", tmp_path / "o")
    assert code == 1
    assert reason in said
    assert not (tmp_path / "o").exists()


def test_model_is_never_replaced(tmp_path):
    model = write_box_stl(tmp_path / "base.stl", 20, 20, 30)
    before = model.read_bytes()
    code, said = run("cut", model, *MIDDLE, "--out", tmp_path)
    assert code == 1
    assert "choose others" in said
    assert model.read_bytes() == before


@pytest.mark.parametrize("name", ["missing.stl", "broken.3mf", "open.stl"])
def test_bad_files_are_named(tmp_path, name):
    path = tmp_path / name
    if name == "broken.3mf":
        path.write_text("not a zip")
    if name == "open.stl":
        lines = write_box_stl(path, 20, 20, 30).read_text().split("facet normal 0 0 0")
        path.write_text("facet normal 0 0 0".join(lines[:-1]) + "endsolid box\n")
    code, said = run("cut", path, *MIDDLE, "--out", tmp_path / "o")
    assert code == 1
    assert name in said
    assert "Traceback" not in said


def scene(path, transform="1 0 0 0 1 0 0 0 1 100 50 15", other=None):
    """A 20 x 20 x 30 box as a project, with a second box on its side that is a part of the given kind."""
    names = {"1": "normal_part", "2": other} if other else {"1": "normal_part"}
    points = "".join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in box(20, 20, 30))
    faces = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in FACES)
    mesh_of = f"<mesh><vertices>{points}</vertices><triangles>{faces}</triangles></mesh>"
    meshes = "".join(f'<object id="{i}">{mesh_of}</object>' for i in names)
    parts = "".join(
        f'<component objectid="{i}" transform="1 0 0 0 1 0 0 0 1 {30 * n} 0 0"/>' for n, i in enumerate(names)
    )
    kinds = "".join(f'<part id="{i}" subtype="{kind}"></part>' for i, kind in names.items())
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "3D/3dmodel.model",
            f'<model><resources>{meshes}<object id="9"><components>{parts}</components></object></resources>'
            f'<build><item objectid="9" transform="{transform}"/></build></model>',
        )
        archive.writestr(
            "Metadata/model_settings.config", f'<config><object id="9">{kinds}</object></config>'
        )
    return path


CENTRE = ["--point", "100", "50", "15", "--normal", "0", "0", "1"]


def test_mirrored_object(tmp_path):
    model = scene(tmp_path / "m.3mf", "-1 0 0 0 1 0 0 0 1 100 50 15")
    code, said = run("cut", model, *CENTRE, "--peg", "none", "--out", tmp_path / "o")
    assert code == 0, said
    assert volume(load(tmp_path / "o/top.stl")) == pytest.approx(6000, rel=0.001)


@pytest.mark.parametrize("kind", ["modifier_part", "support_blocker", "support_enforcer"])
def test_parts_that_are_not_plastic_are_left_out(tmp_path, kind):
    model = scene(tmp_path / "m.3mf", other=kind)
    code, said = run("cut", model, *CENTRE, "--peg", "none", "--out", tmp_path / "o")
    assert code == 0, said
    total = sum(volume(load(tmp_path / f"o/{name}.stl")) for name in ("base", "top"))
    assert total == pytest.approx(12000, rel=0.001)


def test_object_with_a_hole_part_is_refused(tmp_path):
    code, said = run(
        "cut", scene(tmp_path / "m.3mf", other="negative_part"), *CENTRE, "--out", tmp_path / "o"
    )
    assert code == 1
    assert "part_boolean" in said


def test_existing_files_are_replaced_only_when_told(tmp_path):
    model = write_box_stl(tmp_path / "box.stl", 20, 20, 30)
    (tmp_path / "bed_top.stl").write_text("mine")
    code, said = run("cut", model, *MIDDLE, "--out", tmp_path)
    assert code == 1
    assert "bed_top.stl" in said
    assert (tmp_path / "bed_top.stl").read_text() == "mine"
    assert not (tmp_path / "base.stl").exists()
    assert run("cut", model, *MIDDLE, "--out", tmp_path, "--overwrite")[0] == 0
    assert (tmp_path / "bed_top.stl").stat().st_size > 84


def test_out_that_is_a_file(tmp_path):
    model = write_box_stl(tmp_path / "box.stl", 20, 20, 30)
    code, said = run("cut", model, *MIDDLE, "--out", model)
    assert code == 1
    assert "--out must be a folder" in said
