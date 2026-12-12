# Handoff

Updated 2026-12-12.

## State

- Version 0.1.0 works over stdio with 22 tools. Nothing is published: no GitHub repository, no PyPI package, no
  licence file.
- 74 tests pass, 6 of them end to end with the installed slicer on macOS.
- Checked by hand with a real project of 4.9 million triangles:

| Configuration | Time | Filament | Layers |
|---|---|---|---|
| As saved in the project | 13h 2m 58s | 183.25 g | 977 |
| 0.2 mm layers, lightning infill, 5 top and 3 bottom layers | 9h 16m 22s | 126.42 g | 933 |

  The figures agree with the slicer run by hand. Tree supports make the same configuration vary by up to about 3 %
  between runs (see [slicer-behaviour.md](../slicer-behaviour.md)).

## Decisions waiting for the owner

1. Publish or not, and where. `pri-te-sh/anycubic-slicer-mcp` already covers much of the STL workflow; what is
   different here is editing an existing 3MF project. See [decisions.md](../decisions.md).
2. Licence. MIT is proposed; add `LICENSE` and the `license` field in `pyproject.toml` once decided.

## Not verified

- Opening an exported 3MF in the app's window, including whether it shows the changed settings as modified.
- Windows.
- STEP and OBJ import.
- Projects with several filaments on the real slicer (the unit tests cover them with made-up presets).
- The retry after a crash, with a real crash. It is tested with a fake slicer.

## Next steps

1. Open an exported project in the app and compare its settings with `settings_list`.
2. After the licence is decided: `LICENSE`, CI for the unit tests, then the repository.
3. Candidates for later are the rows marked "Not yet" in [parity.md](../parity.md).
