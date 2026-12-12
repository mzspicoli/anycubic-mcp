# anycubic-3mf-mcp

An [MCP](https://modelcontextprotocol.io) server that lets an AI agent open, change, slice and compare
**Anycubic Slicer Next** projects without the app's window. It drives the slicer you already have through its
command line, and follows the tool names of OrcaSlicer's built-in MCP server where that makes sense.

> Unofficial. Not affiliated with Anycubic or OrcaSlicer.

```
You:    How much time does nativity.3mf lose if I go to 0.2 mm layers and lightning infill?
Agent:  project_open → plate_compare → "current" 13h, "light" 9h 20m, 55 g less filament
You:    Do it, and save it next to the original.
Agent:  settings_set → project_export nativity_light.3mf
```

## What it does

- Opens a 3MF project with its own settings, or starts one from STL, OBJ or STEP files.
- Reads and changes print, filament and printer settings, for the project or for one object, and switches presets.
- Moves, turns, scales, clones, deletes, arranges and auto-orients objects.
- Slices in the background and reports normal, sport and silent time, grams, layers, and time per line type.
- Compares variants of the settings side by side.
- Exports G-code, `.gcode.3mf`, an editable `.3mf`, or STL.

It also catches what the slicer's command line gets wrong without a word: a nozzle temperature that is ignored
because a per-nozzle copy wins, an unknown infill pattern replaced by the default, an object outside the bed left
out of the print. See [docs/slicer-behaviour.md](docs/slicer-behaviour.md).

## Requirements

- Anycubic Slicer Next, installed and opened once. Developed with 2.0.0.3 on macOS (Apple Silicon). The Windows
  paths are in the code but **not tested**.
- [uv](https://docs.astral.sh/uv/), or Python 3.11 or newer.

## Install

From a copy of this repository:

```bash
uv sync
```

Register it in Claude Code (run this in the repository's folder):

```bash
claude mcp add --scope user anycubic-3mf -- uv run --directory "$PWD" anycubic-3mf-mcp
```

Any other MCP client:

```json
{
  "mcpServers": {
    "anycubic-3mf": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/this/repository", "anycubic-3mf-mcp"]
    }
  }
}
```

| Environment variable | Meaning |
|---|---|
| `ANYCUBIC_SLICER_BIN` | The slicer's program file, if it is not in the usual place |
| `ANYCUBIC_SLICER_DATA` | The app's data folder, where presets are read from |
| `ANYCUBIC_MCP_JOBS` | Slices to run at the same time (default 2) |

## Tools

| Tool | What it does |
|---|---|
| `app_state`, `app_wait`, `job_cancel` | State of the server; wait for or stop a background job |
| `project_open`, `project_import`, `project_export` | Open a project, add models or start one from them, write files |
| `object_list`, `object_transform`, `object_clone`, `object_delete`, `object_set_printable` | The scene |
| `object_arrange`, `object_auto_orient` | Layout on the plate |
| `settings_list`, `settings_get`, `settings_set` | Settings of the project or of an object |
| `preset_list`, `preset_select` | Presets installed on the computer, system and user |
| `plate_list`, `plate_slice`, `plate_slice_stats` | Slicing and its numbers |
| `plate_compare` | Several variants side by side |

[docs/parity.md](docs/parity.md) compares them with OrcaSlicer's tools one by one.

## Your files are safe

- The project you open is copied. Your file is never written to, unless you export over it with
  `overwrite: true`.
- Each slicer run uses a throwaway configuration folder. The app's settings, presets and account are not
  touched; presets are only read.
- Projects that carry a post-processing script are not sliced, because slicing would run that program.
- The server sends nothing to a printer or over the network. **Look at the result in the app before you print it.**

## Limits

- **No window, so no pictures**, no painting (supports, seams, colours), no cutting, no measuring. Paint already
  in a project is kept.
- **The slicer sometimes crashes**, mostly with tree supports. The server tries once more, but macOS may show its
  "quit unexpectedly" message each time. It is harmless: it is not your open app that crashed.
- **Tree supports vary from run to run.** The same project gave times and weights about 3% apart. Use `repeats` in
  `plate_compare` before trusting a small difference.
- Settings have no descriptions or ranges here. The slicer refuses some bad values; others show up in
  `not_applied` after slicing. For an object's own settings there is no such check.
- `object_arrange` works with bounding boxes in rows on one plate. It does not see a prime tower.
- Multi-colour projects can be opened, changed and sliced; filament slots cannot be added or removed.
- G-code made by the command line holds no preview picture for the printer's screen.
- Estimates are the slicer's. The window can show slightly different numbers for the same project.

## Related projects

[pri-te-sh/anycubic-slicer-mcp](https://github.com/pri-te-sh/anycubic-slicer-mcp) is broader: previews,
calibration, planning and printing, for model files rather than projects. If you want to go from an STL to the
printer, start there. [docs/decisions.md](docs/decisions.md) has the comparison.

## Development

```bash
uv run pytest -m "not slicer"   # no slicer needed
uv run pytest                   # with the installed slicer, over the MCP protocol
```

## Licence

Not decided yet. Until a licence file is added, all rights are reserved.
