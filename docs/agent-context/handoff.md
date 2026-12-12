# Handoff

Updated 2026-12-12.

## State

- Version 0.1.0 works over stdio with 50 tools. The code is public at
  [mzspicoli/anycubic-mcp](https://github.com/mzspicoli/anycubic-mcp). No PyPI package and no licence file yet.
- 107 tests pass, 23 of them with the installed slicer on macOS. Every tool that edits the model has a test that
  reads its effect in the G-code.
- A first test session by the owner on a real project found seven defects, all fixed (orientation of imports, words the
  slicer does not know, layer height, times per line type, first-layer temperature, preset suggestions, lists of
  changed settings). The app opens exported projects and shows the changed settings as modified.
- Checked by hand with a real project of 4.9 million triangles:

| Configuration | Time | Filament | Layers |
|---|---|---|---|
| As saved in the project | 13h 2m 58s | 183.25 g | 977 |
| 0.2 mm layers, lightning infill, 5 top and 3 bottom layers | 9h 16m 22s | 126.42 g | 933 |

  The figures agree with the slicer run by hand. Tree supports make the same configuration vary by up to about 3 %
  between runs (see [slicer-behaviour.md](../slicer-behaviour.md)).

## Decisions waiting for the owner

1. PyPI: publish the package or not. `anycubic-mcp` was free there on 2026-12-12.
2. Licence. MIT is proposed; add `LICENSE` and the `license` field in `pyproject.toml` once decided.

3. Printer control: [printer-control.md](../printer-control.md). LAN mode or cloud, and an OK before any physical test.

## Not verified

- Windows.
- STEP and OBJ import with real files.
- Cutting, joining and simplifying on a real model of millions of triangles.
- The evaluation questions in `evals/`, put to Claude.

## Next steps

1. Second test session by the owner, with the new tools.
2. After the licence is decided: `LICENSE` and CI for the unit tests.
3. Candidates: plate pictures drawn anew in exported files (the printer's screen shows them), position and size of
   each part in `object_list`, calibration models, and the rows marked "Not yet" in [parity.md](../parity.md).
