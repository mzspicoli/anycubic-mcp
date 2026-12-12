"""Make the project the evaluation questions are about, with the installed slicer's own presets.

uv run python evals/make_project.py folder"""

import sys
from pathlib import Path

from anycubic_3mf_mcp import app, server
from anycubic_3mf_mcp import model_tools as model


def main(folder: Path) -> None:
    printer = "Anycubic Kobra X 0.4 nozzle"
    seed = folder / "seed.stl"
    seed.write_text(
        "solid seed\n"
        + "".join(
            f"facet normal 0 0 0\nouter loop\nvertex {a}\nvertex {b}\nvertex {c}\nendloop\nendfacet\n"
            for a, b, c in (
                ("0 0 0", "0 9 0", "9 0 0"),
                ("0 0 0", "9 0 0", "0 0 9"),
                ("0 0 0", "0 0 9", "0 9 0"),
                ("9 0 0", "0 9 0", "0 0 9"),
            )
        )
        + "endsolid seed\n"
    )
    server.project_import([str(seed)], printer=printer, wait_s=50)
    server.settings_set({"layer_height": 0.2, "wall_loops": 2, "sparse_infill_density": "25%"})
    model.filament_set_colour(1, "#C0C0C0")
    model.filament_add("#1B5E20")
    model.plate_add("Lid")
    model.plate_rename(0, "Body")
    model.object_add_primitive("cube", [70, 50, 18], "tray", 0, [80, 80])
    model.object_add_primitive("cylinder", [30, 60], "column", 0, [180, 80])
    model.object_add_primitive("cone", [40, 35], "funnel", 0, [80, 180])
    model.object_add_primitive("disc", [90, 4], "cover", 1, [130, 130])
    model.object_add_primitive("torus", [40, 8], "ring", 1, [40, 40])
    server.object_delete([0])
    names = [o["name"] for o in server.object_list()["objects"]]
    tray, column, funnel, _, ring = (names.index(n) for n in ("tray", "column", "funnel", "cover", "ring"))
    model.part_add(tray, "negative", "cube", [60, 40, 18], [80, 80, 12], "pocket")
    server.settings_set({"wall_loops": 5}, object=column)
    server.object_set_printable([funnel], False)
    model.object_set_filament([ring], 2)
    model.object_set_height_ranges(column, [{"min_z": 20, "max_z": 30, "settings": {"layer_height": 0.1}}])
    model.plate_set_settings(1, {"curr_bed_type": "High Temp Plate"})
    server.project_export(str(folder / "workshop.3mf"), overwrite=True)
    seed.unlink()


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve()
    target.mkdir(parents=True, exist_ok=True)
    try:
        main(target)
        print(target / "workshop.3mf", flush=True)
    finally:
        app.session().close()
