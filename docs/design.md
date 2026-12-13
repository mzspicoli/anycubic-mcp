# Design

## Code map

Everything is in `src/anycubic_mcp/`.

| Module | Job |
|---|---|
| `server.py` | Tools for projects, settings, slicing and comparing |
| `model_tools.py` | Tools that change objects, parts, filaments and plates |
| `app.py` | The open project and its slices; what all tools share |
| `project.py` | The 3MF: scene, placement, reading and writing |
| `editing.py`, `solids.py` | Changes to the model; cutting and joining solids |
| `sidecars.py` | Height ranges, layer heights, brim ears and layer G-code, which a 3MF keeps in files of their own |
| `analysis.py` | Overhangs, parts that start in the air, thin walls, loose pieces |
| `settings.py`, `values.json` | Settings, and the words each one accepts |
| `presets.py`, `install.py` | Presets on disk; where the slicer is |
| `slicer.py`, `jobs.py` | Running the slicer, retrying, cancelling; background jobs |
| `gcode.py`, `render.py` | Numbers and pictures out of G-code |
| `mesh.py`, `archive.py` | Fast mesh and ZIP handling |

## Why it works this way

**It runs the slicer's command line.** OrcaSlicer's own MCP server lives inside OrcaSlicer's window. Porting it would
mean maintaining a fork of Anycubic's slicer, whose published source doesn't match the app people have installed.

**One project is open at a time, as a copy.** The tools can then be named and used like OrcaSlicer's. Slices run on
snapshots, so you can keep editing while one is running.

**Meshes are copied, not rewritten.** A project can hold 400 MB of mesh XML. Parts of the ZIP that didn't change are
copied without being recompressed.

**What the slicer gets wrong in silence is checked.** It replaces values it doesn't know and leaves out objects that
are off the bed, all with exit code 0. The settings written in the G-code are compared with the ones asked for, and the
differences come back as `not_applied`. [slicer-behaviour.md](slicer-behaviour.md) lists the cases.

**Post-processing scripts are refused.** A 3MF can name a program for the slicer to run. Opening a downloaded file
shouldn't be enough to run it.

**Pictures are drawn here, with numpy.** That works without the app open and can show any layer.

**No AGPL code.** Nothing was copied from OrcaSlicer or its derivatives. Profiles are read from the installed app and
never included.

## Dependencies

`mcp` is the official SDK. `numpy` and `lxml` handle meshes and XML (the standard library's parser loses namespace
declarations the slicer needs). `manifold3d` cuts, joins and simplifies closed meshes.
