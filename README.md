# anycubic-mcp

[![tests](https://github.com/mzspicoli/anycubic-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/mzspicoli/anycubic-mcp/actions/workflows/tests.yml)
[![licence: MIT](https://img.shields.io/badge/licence-MIT-blue)](LICENSE)

Use Anycubic Slicer Next from Claude, or any other [MCP](https://modelcontextprotocol.io) client. Open your `.3mf`
project, ask for changes in plain words, compare a few settings, and get a sliced file back. The slicer's window
stays closed the whole time.

| The plate | The same plate, sliced, stopped at layer 70 |
|---|---|
| ![Four simple models on a print bed](docs/images/plate.png) | ![The printed lines of the first 70 layers](docs/images/slice.png) |

Both pictures come straight from the `plate_preview` tool.

This is an unofficial project. Anycubic has nothing to do with it.

## What you can ask

> Open ~/prints/desk-tray.3mf. Is it faster with 0.28 mm layers or with lightning infill?

For the plate in the pictures, the answer was:

| | Time | Filament | Layers |
|---|---|---|---|
| As it is (gyroid, 0.2 mm) | 2h 5m | 58.0 g | 260 |
| 0.28 mm layers | 1h 48m | 61.2 g | 186 |
| Lightning infill | 1h 28m | 44.8 g | 260 |

Some others that work:

- "Cut the statue at 60 mm and lay both halves flat."
- "Give the bracket five walls and leave everything else alone."
- "Pause at 12 mm so I can drop the magnets in."
- "Put the lid on a second plate, in green."
- "Why does this take nine hours? Where does the time go?"
- "Export the G-code next to the original."

## Install

You need Anycubic Slicer Next, installed and opened at least once so its presets exist, and
[uv](https://docs.astral.sh/uv/getting-started/installation/).

### Claude Code

```bash
claude mcp add --scope user anycubic-mcp -- uvx --from git+https://github.com/mzspicoli/anycubic-mcp anycubic-mcp
```

### Claude Desktop, Cursor and most others

Add this to the client's MCP configuration (`claude_desktop_config.json`, `~/.cursor/mcp.json`...):

```json
{
  "mcpServers": {
    "anycubic-mcp": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/mzspicoli/anycubic-mcp", "anycubic-mcp"]
    }
  }
}
```

If the client says it can't find `uvx`, run `which uvx` in a terminal and put the full path in `command`. Desktop apps
on macOS often don't see the same `PATH` as your shell.

### VS Code

In `.vscode/mcp.json`, with `servers` instead of `mcpServers`:

```json
{
  "servers": {
    "anycubic-mcp": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "git+https://github.com/mzspicoli/anycubic-mcp", "anycubic-mcp"]
    }
  }
}
```

### Check that it works

Ask your client: "What does anycubic-mcp say about my slicer?" It should call `app_state` and find the program and a
few hundred presets. If `slicer_found` is false, set `ANYCUBIC_SLICER_BIN`.

To get a newer version later, add `--refresh` after `uvx` once.

| Variable | What for |
|---|---|
| `ANYCUBIC_SLICER_BIN` | Path of the slicer's program, if it isn't in the usual place |
| `ANYCUBIC_SLICER_DATA` | The app's data folder, where your presets are |
| `ANYCUBIC_MCP_JOBS` | How many slices run at once. Default 2 |

## Tools

There are 51. The names follow the MCP server built into OrcaSlicer, so if you know that one you know most of these.

| | |
|---|---|
| Files | `project_open`, `project_import` (STL, OBJ, STEP), `project_export` (G-code, `.gcode.3mf`, `.3mf`, STL) |
| Placing things | `object_list`, `object_transform`, `object_arrange`, `object_auto_orient`, `object_clone`, `object_delete`, `object_mirror`, `object_rename`, `object_set_printable` |
| Changing shapes | `object_cut`, `object_split`, `object_assemble`, `object_simplify`, `object_add_primitive` |
| Checking a model | `object_analyze` (overhangs, walls too thin to print, loose pieces) |
| Holes, modifiers, support blockers | `part_add`, `part_change_type`, `part_delete`, `part_boolean` |
| Settings | `settings_list`, `settings_get`, `settings_set`, `preset_list`, `preset_select` |
| Per height | `object_set_height_ranges`, `object_set_variable_layer_height`, `plate_set_custom_gcode` (pauses, colour changes) |
| Brim | `object_set_brim_ears` |
| Colours | `filament_list`, `filament_add`, `filament_set_colour`, `filament_delete`, `object_set_filament` |
| Plates | `plate_list`, `plate_add`, `plate_duplicate`, `plate_rename`, `plate_delete`, `plate_set_settings` |
| Slicing | `plate_slice`, `plate_slice_stats`, `plate_compare`, `plate_preview` |
| The rest | `undo`, `redo`, `app_state`, `app_wait`, `job_cancel` |

[docs/parity.md](docs/parity.md) goes through OrcaSlicer's list one tool at a time and says what is missing here.

## Extra: a skill for finding the best settings

[skills/optimize-print](skills/optimize-print) teaches Claude to prepare a print: ask what the part is for, look for
overhangs and thin walls, slice a few variants, and show what each one costs. On a test plate with two lumpy stones it
went from 5h to 2h 45m with lightning infill and 0.28 mm layers.

It's optional, the server works without it. It comes with a [table of measured
changes](skills/optimize-print/references/settings.md) that may be worth a look anyway (gyroid was the slowest infill on
every shape I tried).

To install it in Claude Code:

```bash
git clone --depth 1 https://github.com/mzspicoli/anycubic-mcp /tmp/anycubic-mcp && mkdir -p ~/.claude/skills && cp -R /tmp/anycubic-mcp/skills/optimize-print ~/.claude/skills/
```

Then type `/optimize-print` or just ask for a faster print.

## What has been tested

Everything was developed on one machine: macOS on Apple Silicon, Anycubic Slicer Next 2.0.0.3, presets for the Kobra X
with a 0.4 mm nozzle.

| | |
|---|---|
| Tools that edit the model | Each has a test that slices the result with the real slicer and looks for the change in the G-code: is the hole there, did the wall count go up, does the pause sit at the right height |
| Automated tests | 117. 25 of them need the slicer installed, so GitHub runs the other 92, on Linux and macOS |
| A large model | A 4.9 million triangle project: opened, changed, compared, sliced, cut, simplified and exported |
| Exported projects | Opened in the app without trouble, with the changed settings marked as modified |
| Time per line type | Compared with the app's own table for a nine-hour print. Walls and infill were within 6%; supports were 14% off and gap infill 20% |
| Clients | Claude Code |

Not tested yet:

- Windows. The paths are in the code, but nobody has run it there.
- Other printers, apart from switching a project to the Kobra S1 and slicing it.
- STEP and OBJ files from real CAD programs.
- An actual print. The G-code comes from Anycubic's slicer, but open the result in the app and look at it before you
  send it to your printer.

If you try it on Windows or on another printer, an [issue](https://github.com/mzspicoli/anycubic-mcp/issues) saying how it
went would help, even if everything worked.

## What it does to your files

It copies the project when you open it and works on the copy. Your file only changes if you export over it and say
`overwrite`. The slicer runs with a throwaway settings folder each time, so the app's presets, preferences and account
stay as they were.

Nothing is sent to a printer, and the server itself makes no network connections.

A `.3mf` can carry a post-processing script that the slicer would run on your computer. Projects that have one are not
sliced. Custom G-code you add with `plate_set_custom_gcode` is a different matter: it goes into the print as written, and
nobody checks it.

## Things that will surprise you

- The slicer's command line sometimes crashes with tree supports. The server tries again, but macOS may pop up its
  "quit unexpectedly" message. The app you have open is fine.
- Slice the same project with tree supports twice and you can get times 2 to 3% apart. `plate_compare` has a
  `repeats` option for that.
- There is no painting (supports, seams, colours), no text and no SVG. Paint that is already in the project is kept,
  except on parts you cut, join or simplify.
- PLA and PETG can't share a plate. The slicer refuses the mix.
- A `.3mf` you export keeps the thumbnail the app saved last, so it may show the old arrangement. G-code has no
  thumbnail at all.

The slicer also gets a few things wrong without telling anyone. It ignores a nozzle temperature if a second, per-nozzle
copy of the setting exists, and it swaps an infill pattern it doesn't know for another. The server catches the cases I
found; they are written up in [docs/slicer-behaviour.md](docs/slicer-behaviour.md), which may be useful even if you
never install this.

## Is this the right one?

If you want to go from an STL to a running print, look at
[pri-te-sh/anycubic-slicer-mcp](https://github.com/pri-te-sh/anycubic-slicer-mcp). It can print and make calibration models;
this one can't. This one is for projects you already set up in the app and want to change without losing anything.

## Working on it

```bash
git clone https://github.com/mzspicoli/anycubic-mcp && cd anycubic-mcp
```

```bash
uv sync && uv run pytest
```

Tests that need the slicer are skipped when it isn't installed. `uv run python evals/run.py` puts ten questions to Claude
with only these tools available and checks the answers; it needs the `claude` command.

The design notes are in [docs/decisions.md](docs/decisions.md), and there is a write-up on
[controlling the printer](docs/printer-control.md), which isn't built.

## Licence

[MIT](LICENSE). Anycubic Slicer Next is a separate program with its own licence, and nothing from it is included here.
