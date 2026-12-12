# Context for agents

| File | Holds |
|---|---|
| [handoff.md](handoff.md) | Where the work stands and what is next |
| [../slicer-behaviour.md](../slicer-behaviour.md) | Measured behaviour of the slicer's command line |
| [../decisions.md](../decisions.md) | Why things are as they are; neighbouring projects |
| [../parity.md](../parity.md) | OrcaSlicer's tools and what is possible here |
| [../printer-control.md](../printer-control.md) | Printing, rack and camera: what is possible, not built |
| [audit-findings.md](audit-findings.md) | Review of the server against two MCP checklists |
| [../reference/](../reference/) | The slicer's `--help`, as printed by 2.0.0.3 |

## Code map (`src/anycubic_mcp/`)

| Module | Job |
|---|---|
| `app.py` | The session (one open project, its slices), `tool()` and the argument types shared by the tools |
| `server.py` | Tools for projects, settings, slicing and comparing; the checks around a slice |
| `model_tools.py` | Tools that edit objects, parts, filaments and plates |
| `analysis.py` | Overhangs, thin walls, loose pieces (`object_analyze`) |
| `build.py`, `solids.py` | Those edits; cutting, joining and simplifying with Manifold |
| `extras.py` | Height ranges, layer profiles, brim ears and layer G-code, which the 3MF keeps by object number |
| `project.py` | The 3MF: scene, transforms, arrange, merge, writing |
| `settings.py`, `values.json` | Settings, presets, filament slots; the words each setting accepts, measured |
| `presets.py` | Presets on disk: inheritance, compatibility, nozzle copies |
| `slicer.py` | Running the program: crash retry, cancel, errors |
| `gcode.py`, `render.py` | Numbers out of G-code; pictures |
| `mesh.py`, `archive.py` | Fast mesh reading, STL writing, ZIP rewriting without recompression |
| `jobs.py` | Background jobs |
| `install.py` | Where the app and its data are |
