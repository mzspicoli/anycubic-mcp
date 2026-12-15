# anycubic-mcp

[![tests](https://github.com/mzspicoli/anycubic-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/mzspicoli/anycubic-mcp/actions/workflows/tests.yml)
[![licence: MIT](https://img.shields.io/badge/licence-MIT-blue)](LICENSE)

Use Anycubic Slicer Next from Claude, or any other [MCP](https://modelcontextprotocol.io) client. Open your `.3mf`
project, ask for changes in plain words, compare a few settings, and get a sliced file back. The slicer's window
stays closed the whole time.

![Two cats printed in one piece, next to a large purge tower, and the same cats split by colour](docs/images/two-colours.png)

Two small cats, two colours. In one piece, 20 of the 29.4 g are purge and prime tower. Claude measured that through this
server, cut the hats and pompoms off with [a script that comes with the skill](#extra-a-skill-for-finding-the-best-settings),
and set the plate up to print one colour after the other. You press the parts together afterwards. The times and weights
are the slicer's estimates.

This is an unofficial project. Anycubic has nothing to do with it.

## Why I made this

I print on a Kobra X as a hobby and don't have much time to tune every print. I wanted to just ask things like "is
this faster with thicker layers?" or "why does this take nine hours?" and get the answer from the slicer itself instead
of a guess.

Anycubic Slicer Next can run from the command line, and that's what this server uses: it runs the slicer you already
have. The tool names copy the MCP server in OrcaSlicer's nightly builds, so if you've used that one, most of this will
look familiar. No OrcaSlicer code is in here.

I'm still a beginner at 3D printing. The skill in this repo is the list of do's and don'ts I wish I'd had at the start.
If something breaks, or one of the tips is wrong, please open an issue.

## What you can ask

> Open ~/prints/desk-tray.3mf. Is it faster with 0.28 mm layers or with lightning infill?

| The plate | The same plate, sliced, stopped at layer 70 |
|---|---|
| ![Four simple models on a print bed](docs/images/plate.png) | ![The printed lines of the first 70 layers](docs/images/slice.png) |

Both pictures come straight from the `plate_preview` tool. For that plate, the answer was:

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
- "How much of this filament is purge?"
- "Export the G-code next to the original."

If you also run [Spoolman](https://github.com/Donkie/Spoolman), its MCP server works next to this one. Claude can check
which spools you have and use the temperatures, flow and retraction you saved there for that filament in the project.

## Install

You need Anycubic Slicer Next, installed and opened at least once so its presets exist, and
[uv](https://docs.astral.sh/uv/getting-started/installation/). The commands below also use git. Without it, put
`https://github.com/mzspicoli/anycubic-mcp/archive/refs/heads/main.zip` in place of
`git+https://github.com/mzspicoli/anycubic-mcp`.

### Claude Code

```bash
claude mcp add --scope user anycubic-mcp "--" uvx --from git+https://github.com/mzspicoli/anycubic-mcp anycubic-mcp
```

Keep the quotes around `"--"`. PowerShell drops a bare `--`, and the command then fails with "unknown option '--from'".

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

Claude Desktop keeps the file in `%APPDATA%\Claude` on Windows and in `~/Library/Application Support/Claude` on macOS.

If the client says it can't find `uvx`, run `which uvx` in a terminal (`where.exe uvx` on Windows) and put the full path
in `command`. In JSON, each `\` of a Windows path is written twice. Desktop apps on macOS often don't see the same
`PATH` as your shell.

<details>
<summary>VS Code</summary>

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

</details>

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

There are 54. The names follow the MCP server built into OrcaSlicer, so if you know that one you know most of these.

| | |
|---|---|
| Files | `project_open`, `project_import` (STL, OBJ, 3MF), `project_export` (G-code, `.gcode.3mf`, `.3mf`, STL) |
| Placing things | `object_list`, `object_transform`, `object_transform_many`, `object_arrange`, `object_auto_orient`, `object_clone`, `object_delete`, `object_mirror`, `object_rename`, `object_reorder`, `object_set_printable` |
| Changing shapes | `object_cut`, `object_split`, `object_assemble`, `object_simplify`, `object_add_primitive` |
| Checking a model | `object_analyze` (overhangs, parts that start in the air, walls too thin to print, loose pieces) |
| Parts, holes, modifiers, support blockers | `part_add`, `part_transform`, `part_change_type`, `part_delete`, `part_boolean` |
| Settings | `settings_list`, `settings_get`, `settings_set`, `preset_list`, `preset_select` |
| Per height | `object_set_height_ranges`, `object_set_variable_layer_height`, `plate_set_custom_gcode` (pauses, colour changes) |
| Brim | `object_set_brim_ears` |
| Colours | `filament_list`, `filament_add`, `filament_set_colour`, `filament_delete`, `object_set_filament` |
| Plates | `plate_list`, `plate_add`, `plate_duplicate`, `plate_rename`, `plate_delete`, `plate_set_settings` |
| Slicing | `plate_slice`, `plate_slice_stats`, `plate_compare`, `plate_preview` |
| The rest | `undo`, `redo`, `app_state`, `app_wait`, `job_cancel` |

[docs/orcaslicer.md](docs/orcaslicer.md) has the differences.

## Extra: a skill for finding the best settings

[skills/optimize-print](skills/optimize-print) teaches Claude to prepare a print: look for overhangs and thin walls, slice
a few variants and show what each one costs. On a plate with two lumpy stones it went from 5h to 2h 45m, with lightning
infill and 0.28 mm layers. The server works without it.

It also has [a script](skills/optimize-print/scripts/split_by_colour.py) that cuts a painted model where the colours meet
and adds pegs, as with the cats above. [How that works](skills/optimize-print/references/colours.md), and when it isn't
worth it.

```bash
git clone --depth 1 https://github.com/mzspicoli/anycubic-mcp /tmp/anycubic-mcp && mkdir -p ~/.claude/skills && cp -R /tmp/anycubic-mcp/skills/optimize-print ~/.claude/skills/
```

In PowerShell:

```powershell
git clone --depth 1 https://github.com/mzspicoli/anycubic-mcp $env:TEMP\anycubic-mcp
mkdir -Force $HOME\.claude\skills
Copy-Item -Recurse -Force $env:TEMP\anycubic-mcp\skills\optimize-print $HOME\.claude\skills
```

Then type `/optimize-print` in Claude Code, or just ask for a faster print. Its
[table of measured changes](skills/optimize-print/references/settings.md) may be worth a look on its own.

## What has been tested

Developed on macOS (Apple Silicon) with Anycubic Slicer Next 2.0.0.3 and the Kobra X presets for a 0.4 mm nozzle.

Also tested on Windows 11 (26H2, on an ARM computer, where the slicer and Python run as x64 programs) with Anycubic
Slicer Next 2.0.0.7: the whole test suite, a project for a Kobra 3 from STL to G-code, cancelling, closing the client
during a slice, files in OneDrive, and folders with spaces, accents and Japanese names.

Every tool that changes the model has a test that slices the result with the real slicer and looks for the change in the
G-code. The tests that don't need the slicer also run on GitHub, on Linux, macOS and Windows. The largest project I
tried has 4.9 million triangles. Exported projects open in the app, with the changed settings marked as modified.

Not tested yet: the slicer on a Windows computer with an Intel or AMD processor, other printers (apart from slicing for
a Kobra S1 and a Kobra 3), OBJ files from real CAD programs, and an actual print. Open the result in the app and look at
it before you send it to your printer.

If you try it somewhere else, [tell me how it went](https://github.com/mzspicoli/anycubic-mcp/issues), even if everything
worked.

## Your files

The server works on a copy of the project. Your file only changes if you export over it and say `overwrite`. The app's
presets, preferences and account stay as they were. Nothing is sent to a printer, and the server makes no network
connections.

Projects with a post-processing script are not sliced, because the slicer would run that script on your computer. Custom
G-code you add yourself goes into the print as written, and nobody checks it.

## Good to know

- The slicer's command line sometimes crashes with tree supports. The server tries again, but macOS may show its "quit
  unexpectedly" message. The app you have open is fine.
- Tree supports also make times vary by 2 to 3% between identical runs. `plate_compare` has `repeats` for that.
- There is no painting, text or SVG. Paint already in a project is kept, except on parts you cut, join or simplify.
- STEP files don't work: the slicer's command line can't read them. Export an STL from the app or your CAD program.
- On Windows, the slicer can't open a model whose path is longer than about 260 characters.
- PLA and PETG can't share a plate. The slicer refuses the mix.
- An exported `.3mf` keeps the thumbnail the app saved last. G-code has none.
- The time per line type is an estimate. Against the app's own table, walls and infill were within 6%, supports 14% off.

The slicer gets some things wrong without saying so, like swapping an infill pattern it doesn't know for another. The
server catches the cases I found, and [docs/slicer-behaviour.md](docs/slicer-behaviour.md) explains them.

## Similar projects

If you want to go from an STL to a running print, look at
[pri-te-sh/anycubic-slicer-mcp](https://github.com/pri-te-sh/anycubic-slicer-mcp). It can print and make calibration models;
this one can't. This one is for projects you already set up in the app and want to change without losing anything.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Changes are listed in the [changelog](CHANGELOG.md).

## Licence

[MIT](LICENSE). Anycubic Slicer Next is a separate program with its own licence, and nothing from it is included here.

The picture of the cats shows "Merry Mittens the Kitten" by bsheets5353, cut in parts. That picture is under the model's
licence, CC BY-NC, and not MIT.
