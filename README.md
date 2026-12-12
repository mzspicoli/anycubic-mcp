# anycubic-mcp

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
- Moves, turns, scales, mirrors, clones, arranges and auto-orients objects; cuts, splits, joins and simplifies them;
  adds basic shapes, holes, modifiers and support blockers.
- Sets layer heights by zone, brim ears, filaments and colours, plates with their own settings, and pauses or colour
  changes at a height. Every edit can be undone.
- Draws the plate, or the sliced lines up to any layer, as a picture.
- Slices in the background and reports normal, sport and silent time, grams, layers, and time per line type.
- Compares variants of the settings side by side.
- Exports G-code, `.gcode.3mf`, an editable `.3mf`, or STL.

It also catches what the slicer's command line gets wrong without a word: a nozzle temperature that is ignored
because a per-nozzle copy wins, an unknown infill pattern replaced by the default, an object outside the bed left
out of the print, a time in a multi-colour file that is not the total. See [docs/slicer-behaviour.md](docs/slicer-behaviour.md).

## Requirements

- Anycubic Slicer Next, installed and opened once. Developed with 2.0.0.3 on macOS (Apple Silicon). The Windows
  paths are in the code but **not tested**.
- [uv](https://docs.astral.sh/uv/), or Python 3.11 or newer.

## Install

```bash
git clone https://github.com/mzspicoli/anycubic-mcp
```

```bash
cd anycubic-mcp && uv sync
```

Register it in Claude Code (run this in the repository's folder):

```bash
claude mcp add --scope user anycubic-mcp -- uv run --directory "$PWD" anycubic-mcp
```

Any other MCP client:

```json
{
  "mcpServers": {
    "anycubic-mcp": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/this/repository", "anycubic-mcp"]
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
| `object_add_primitive`, `object_cut`, `object_split`, `object_assemble`, `object_simplify`, `object_mirror`, `object_rename` | The shape of objects |
| `object_set_height_ranges`, `object_set_variable_layer_height`, `object_set_brim_ears`, `object_set_filament` | What an object prints with |
| `part_add`, `part_change_type`, `part_delete`, `part_boolean` | Holes, modifiers, support blockers and enforcers |
| `settings_list`, `settings_get`, `settings_set` | Settings of the project, an object or a part |
| `preset_list`, `preset_select` | Presets installed on the computer, system and user |
| `filament_list`, `filament_add`, `filament_set_colour`, `filament_delete` | Filament slots |
| `plate_list`, `plate_add`, `plate_duplicate`, `plate_rename`, `plate_delete` | Plates |
| `plate_set_settings`, `plate_set_custom_gcode` | Plate type, print order; pauses and filament changes at a height |
| `plate_slice`, `plate_slice_stats`, `plate_preview` | Slicing, its numbers and its picture |
| `plate_compare` | Several variants side by side |
| `undo`, `redo` | The last 50 changes |

[docs/parity.md](docs/parity.md) compares them with OrcaSlicer's tools one by one.

## Your files are safe

- The project you open is copied. Your file is never written to, unless you export over it with
  `overwrite: true`.
- Each slicer run uses a throwaway configuration folder. The app's settings, presets and account are not
  touched; presets are only read.
- Projects that carry a post-processing script are not sliced, because slicing would run that program.
- `plate_set_custom_gcode` puts lines of your choice in the print. The slicer does not check them.
- The server sends nothing to a printer or over the network. **Look at the result in the app before you print it.**

## Limits

- **No window**: no painting (supports, seams, colours), no text or SVG, no measuring. Paint already in a project is
  kept, except on parts that are cut, joined or simplified. Those three need a closed mesh.
- `plate_preview` is this server's own drawing, not the app's. It shows where things are, not how they will look.
- **The slicer sometimes crashes**, mostly with tree supports. The server tries once more, but macOS may show its
  "quit unexpectedly" message each time. It is harmless: it is not your open app that crashed.
- **Tree supports vary from run to run.** The same project gave times and weights about 3% apart. Use `repeats` in
  `plate_compare` before trusting a small difference.
- Settings have no descriptions or ranges here. The words a setting takes were measured with version 2.0.0.3; with
  another version the server only warns. Bad numbers are refused by the slicer or show up in `not_applied` after
  slicing. For an object's own settings there is no such check.
- Times per line type are worked out from the moves. Against the app's table for a 9-hour print, large types were
  within 6%, supports 14% and gap infill 20% off. The total is the slicer's.
- `object_arrange` works with bounding boxes in rows on one plate. It does not see a prime tower.
- Filaments whose temperatures do not go together (PLA with PETG) are refused by the slicer on one plate.
- The plate pictures inside an exported 3MF are the ones the app saved last, so they can show an older arrangement.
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
uv run python evals/run.py      # ten questions put to Claude with these tools only
```

## Licence

[MIT](LICENSE). The slicer is a program of its own, with its own licence; none of it is included here.
