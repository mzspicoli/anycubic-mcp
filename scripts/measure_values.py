"""Measure which words the installed slicer accepts for each setting that takes a word.

    uv run python scripts/measure_values.py project.3mf

The project is any one saved by the slicer. Every candidate word is put in every such setting at once, the slicer
is asked to write the settings back (--export-settings, no slicing), and a word it keeps is accepted. One it
does not know comes back as the setting's default. The result goes to src/anycubic_3mf_mcp/values.json."""

import json
import re
import subprocess
import sys
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from anycubic_3mf_mcp import archive
from anycubic_3mf_mcp.install import Install
from anycubic_3mf_mcp.presets import PresetStore
from anycubic_3mf_mcp.project import PROJECT_SETTINGS
from anycubic_3mf_mcp.settings import Settings

OUT = Path(__file__).parent.parent / "src/anycubic_3mf_mcp/values.json"
NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)%?")
WORDS = """
none all default auto disabled enabled limited aligned aligned_back back random nearest disabled_fuzzy
external allwalls hole classic perlin billow ridgedmulti voronoi ripple displacement extrusion combined
monotonic monotonicline rectilinear alignedrectilinear zig-zag zigzag crosszag lockedzag grid line cubic
triangles tri-hexagon adaptivecubic quartercubic supportcubic lightning honeycomb 3dhoneycomb
lateral-honeycomb lateral-lattice 2dhoneycomb 2dlattice crosshatch tpmsd tpmsfk gyroid concentric
hilbertcurve archimedeanchords octagramspiral top topmost solid inner-outer-inner_wall ccw cw regular
even_odd close_holes rectilinear-grid organic snug hollow tree_slim tree_strong tree_hybrid
rectilinear_interlaced interlaced normal(auto) tree(auto) normal(manual) tree(manual)
ensure_critical_only ensure_moderate ensure_all external_bridge_only internal_bridge_only apply_to_all
everywhere topbottom nowhere no_brim outer_only inner_only outer_and_inner auto_brim brim_ears painted
perobject as_obj_list corexy i3 hbot delta arachne partiallybridge sacrificiallayer rectangle cone rib
type1 type2 hardened_steel stainless_steel brass tungsten_carbide undefine marlin klipper reprapfirmware
marlin2
""".split()  # noqa: SIM905
WORDS += ["inner wall/outer wall", "outer wall/inner wall", "inner-outer-inner wall", "by layer", "by object"]
WORDS += ["no ironing", "Auto Lift", "Normal Lift", "Slope Lift", "Spiral Lift"]
WORDS += ["All Surfaces", "Top Only", "Bottom Only", "Top and Bottom"]
WORDS += ["Cool Plate", "Engineering Plate", "High Temp Plate", "Textured PEI Plate", "Textured Cool Plate"]
WORDS += ["Supertack Plate", "Default Plate"]
SKIP = re.compile(
    r"gcode|version|name|_id|colour|color|thumbnail|host|template|parameters|printer|format|vendor|area|offset|points|volume|map_mode"
)
UNKNOWN = "banana"


def main(project: Path) -> None:
    install = Install.locate()
    store = PresetStore(install)
    with zipfile.ZipFile(project) as z:
        config = json.loads(z.read(PROJECT_SETTINGS))
    settings = Settings(config, store)

    def words(key):
        value = config[key]
        seen = set(store.seen_values.get(key, ())) | set(value if isinstance(value, list) else [value])
        return {v for v in seen if isinstance(v, str) and v and v != "nil" and not NUMBER.fullmatch(v)}

    keys = [k for k in config if settings.kind_of(k) and not SKIP.search(k)]
    keys = [
        k for k in keys if words(k) and all(re.fullmatch(r"[\w(). /-]+", w) and len(w) < 30 for w in words(k))
    ]
    candidates = sorted({*WORDS, *(w for k in keys for w in words(k))})

    def ask(word: str, chosen: list[str] = keys) -> dict[str, str]:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / "data").mkdir()
            trial = {k: [word] * len(config[k]) if isinstance(config[k], list) else word for k in chosen}
            archive.rewrite(project, base / "in.3mf", {PROJECT_SETTINGS: json.dumps(config | trial).encode()})
            done = subprocess.run(
                [install.binary, "--datadir", base / "data", "--export-settings", base / "out.json", base / "in.3mf"],
                check=False, capture_output=True, cwd=base,
            )  # fmt: skip
            if done.returncode:  # the slicer refuses some words altogether: find whose fault it is
                if len(chosen) == 1:
                    return {chosen[0]: ""}
                half = len(chosen) // 2
                return ask(word, chosen[:half]) | ask(word, chosen[half:])
            made = json.loads((base / "out.json").read_text())
        return {k: ([*v, ""][0] if isinstance(v := made.get(k, ""), list) else v) for k in chosen}

    with ThreadPoolExecutor(6) as pool:
        answers = dict(zip([UNKNOWN, *candidates], pool.map(ask, [UNKNOWN, *candidates]), strict=True))
    fallback = answers.pop(UNKNOWN)
    table = {}
    for key in sorted(keys):
        if fallback[key] == UNKNOWN:
            continue  # free text
        kept = sorted(w for w, a in answers.items() if a[key] == w)
        others = {w: a[key] for w, a in answers.items() if a[key] and a[key] not in (w, fallback[key])}
        if kept:
            table[key] = {
                "values": kept,
                "fallback": fallback[key],
                **({"aliases": others} if others else {}),
            }
    OUT.write_text(json.dumps({"slicer": config.get("app_version"), "settings": table}, indent=1) + "\n")
    print(f"{len(table)} settings, {len(candidates)} words tried")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
