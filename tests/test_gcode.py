import pytest

from anycubic_mcp import gcode
from anycubic_mcp.errors import ToolError

SAMPLE = """\
; HEADER_BLOCK_START
; total layer number: 2
; max_z_height: 0.40
; model_instances: 1
; HEADER_BLOCK_END
M83
M73 P0 R1 QuietR2 SportR1 ; NormalR60s
;LAYER_CHANGE
;Z:0.2
;TYPE:Outer wall
G1 X0 Y0 F600
G1 X100 Y0 E1 F600
G1 X0 Y0 F1200
;LAYER_CHANGE
;Z:0.4
;TYPE:Sparse infill
M73 P50 R0 ; NormalR20s
G1 X50 Y0 E1 F600
G2 X0 Y0 I-25 J0 E1
; filament used [mm] = 1000.00, 500.00
; filament used [g] = 3.00, 1.50
; estimated printing time (normal mode) = 1d 2h 3m 4s
; estimated printing time (silent mode) = 2m 0s
; estimated printing time (sport mode) = 50s
; CONFIG_BLOCK_START = begin
; layer_height = 0.2
; sparse_infill_pattern = grid
; CONFIG_BLOCK_END = end
"""


@pytest.fixture
def sample(tmp_path):
    path = tmp_path / "x.gcode"
    path.write_text(SAMPLE)
    return path


def test_summary(sample):
    result = gcode.summary(sample)
    assert result["time_s"] == 86400 + 2 * 3600 + 3 * 60 + 4
    assert (result["sport_time_s"], result["silent_time_s"]) == (50, 120)
    assert (result["filament_g"], result["filament_m"], result["layers"]) == (4.5, 1.5, 2)
    assert result["filaments"][1] == {"slot": 2, "g": 1.5, "m": 0.5}


def test_config(sample):
    assert gcode.config(sample) == {"layer_height": "0.2", "sparse_infill_pattern": "grid"}


def test_breakdown_is_scaled_to_the_progress_marks(sample):
    result = gcode.breakdown(sample)
    times = {f["type"]: f["time_s"] for f in result["features"]}
    # 40 s between the marks, split 10:5 between the wall and the way back; then 20 s of infill
    assert times == {"Outer wall": 27, "Travel": 13, "Sparse infill": 20}
    assert [round(x["time_s"]) for x in result["layers"]] == [40, 20]
    arc = next(f for f in result["features"] if f["type"] == "Sparse infill")
    assert arc["length_m"] == pytest.approx(0.05 + 0.0785, abs=0.01)


def test_unfinished_gcode_is_an_error(tmp_path):
    path = tmp_path / "cut.gcode"
    path.write_text("; total layer number: 2\nG1 X1\n")
    with pytest.raises(ToolError, match="incomplete"):
        gcode.summary(path)


def test_filament_changes_count_as_such(tmp_path):
    """At each change the slicer writes the time so far in the words it uses for the total at the end."""
    path = tmp_path / "x.gcode"
    path.write_text(
        "; total layer number: 1\nM83\nM73 P0 R2 ; NormalR100s\n;LAYER_CHANGE\n;Z:0.2\n;TYPE:Outer wall\n"
        "G1 X0 Y0 F600\nG1 X100 E1\n; estimated printing time (normal mode) = 20s = 20.000\nT1\n"
        "M73 P30 R1 ; NormalR70s\n; estimated printing time (normal mode) = 1m 0s = 60.000\nG1 X0 E1\n"
        "; total filament change = 1\n; estimated printing time (normal mode) = 1m 40s\n"
    )
    assert (gcode.summary(path)["time_s"], gcode.summary(path)["filament_changes"]) == (100, 1)
    result = gcode.breakdown(path)
    assert {f["type"]: f["time_s"] for f in result["features"]} == {"Outer wall": 60, "Filament change": 40}
    assert result["layers"][0]["time_s"] == 100


def test_grams_are_those_of_the_printed_lines(tmp_path):
    """Filament pulled back and pushed again is no extra material, and what the lines don't use was purged."""
    path = tmp_path / "x.gcode"
    path.write_text(
        "; total layer number: 1\nM83\n;LAYER_CHANGE\n;Z:0.2\n;TYPE:Outer wall\nG1 X0 Y0 F600\nG1 X100 E100\n"
        "G1 E-50\n;TYPE:Sparse infill\nG1 E50\nG1 X0 E100\nT1\n;TYPE:Outer wall\nG1 X100 E100\n"
        "; filament used [mm] = 250.00, 150.00\n; filament used [g] = 2.50, 3.00\n"
        "; total filament change = 1\n; estimated printing time (normal mode) = 1m 40s\n"
    )
    grams = {f["type"]: f["filament_g"] for f in gcode.breakdown(path)["features"]}
    assert grams == {"Outer wall": 3.0, "Sparse infill": 1.0, "Filament change": 1.5}
