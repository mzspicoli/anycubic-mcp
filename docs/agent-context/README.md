# Context for agents

| File | Holds |
|---|---|
| [handoff.md](handoff.md) | Where the work stands and what is next |
| [../slicer-behaviour.md](../slicer-behaviour.md) | Measured behaviour of the slicer's command line |
| [../decisions.md](../decisions.md) | Why things are as they are; neighbouring projects |
| [../parity.md](../parity.md) | OrcaSlicer's tools and what is possible here |
| [../reference/](../reference/) | The slicer's `--help` and the first prototypes (in Portuguese), kept unchanged |

## Code map (`src/anycubic_3mf_mcp/`)

| Module | Job |
|---|---|
| `server.py` | The tools, the session (one open project, its slices) and the checks around a slice |
| `project.py` | The 3MF: scene, transforms, arrange, merge, writing |
| `settings.py` | Reading and changing settings, switching presets, the list of changes the app reads |
| `presets.py` | Presets on disk: inheritance, compatibility, nozzle copies |
| `slicer.py` | Running the program: crash retry, cancel, errors |
| `gcode.py` | Numbers out of G-code |
| `mesh.py`, `archive.py` | Fast mesh reading, STL writing, ZIP rewriting without recompression |
| `jobs.py` | Background jobs |
| `install.py` | Where the app and its data are |
