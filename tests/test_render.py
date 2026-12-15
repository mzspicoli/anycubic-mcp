import struct
import zlib

import numpy as np
from conftest import FACES, box

from anycubic_mcp import gcode, render
from anycubic_mcp.mesh import Mesh


def pixels(png):
    width, height = struct.unpack(">II", png[16:24])
    start = png.index(b"IDAT")
    size = struct.unpack(">I", png[start - 4 : start])[0]
    raw = np.frombuffer(zlib.decompress(png[start + 4 : start + 4 + size]), np.uint8)
    return raw.reshape(height, 1 + width * 3)[:, 1:].reshape(height, width, 3).astype(int)


def at(picture, x, y, bed=200):
    """The colour at a place of the bed in a view from the top of the whole bed."""
    scale = min(render.WIDTH, render.HEIGHT) * 0.92 / bed
    column = render.WIDTH / 2 + (x - bed / 2) * scale
    return picture[int(render.HEIGHT / 2 - (y - bed / 2) * scale), int(column)]


def test_models_are_drawn_where_they_stand_and_the_highest_hides_the_rest():
    def cube(x, y, size):
        return Mesh(np.array(box(size, size, size), dtype=float) + [x, y, size / 2], np.array(FACES))

    things = [(cube(50, 150, 20), "#0000FF"), (cube(50, 150, 10), "#00FF00"), (cube(150, 50, 20), "#FF0000")]
    picture = pixels(render.models(things, np.array([200, 200]), "top", True))
    assert at(picture, 50, 150).argmax() == 2  # the small cube is inside the large one
    assert at(picture, 150, 50).argmax() == 0
    assert at(picture, 105, 105).min() > 180  # the bed


def test_lines_of_the_chosen_layers(tmp_path):
    path = tmp_path / "x.gcode"
    path.write_text(
        "M83\n;LAYER_CHANGE\n;Z:0.2\n;TYPE:Support\nG1 X20 Y50 F6000\nG1 X180 Y50 E9\n"
        ";LAYER_CHANGE\n;Z:0.4\n;TYPE:Outer wall\nG1 X20 Y150\nG1 X180 Y150 E9\n"
    )
    t, bed = gcode.toolpath(path), np.array([200, 200])
    png, key = render.lines(t, bed, "top", True, (0, 1))
    both = pixels(png)
    assert set(key) == {"Support", "Outer wall"}
    assert at(both, 103, 50).argmax() == 1  # green
    assert at(both, 103, 150).argmax() == 0  # orange
    png, key = render.lines(t, bed, "top", True, (0, 0))
    assert set(key) == {"Support"}
    assert at(pixels(png), 103, 150).min() > 180


def test_lines_in_the_colour_of_their_filament(tmp_path):
    path = tmp_path / "x.gcode"
    path.write_text(
        "M83\n;LAYER_CHANGE\n;Z:0.2\n;TYPE:Outer wall\nT0\nG1 X20 Y50 F6000\nG1 X180 Y50 E9\n"
        "T1\nG1 X20 Y150\nG1 X180 Y150 E9\n"
    )
    t, bed = gcode.toolpath(path), np.array([200, 200])
    png, key = render.lines(t, bed, "top", True, (0, 0), ["#FF0000FF", "#0000FF", "#00FF00"])
    assert key == {"filament 1": "#FF0000", "filament 2": "#0000FF"}
    picture = pixels(png)
    assert at(picture, 103, 50).argmax() == 0
    assert at(picture, 103, 150).argmax() == 2
