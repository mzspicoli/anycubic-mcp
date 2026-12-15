# Compared with OrcaSlicer's MCP server

OrcaSlicer's nightly builds have an MCP server that drives the program's window. Tools here have the same names when
they do the same job. This page lists the differences, against the nightly of December 2026.

## Same name, different reach

| Tool | Difference here |
|---|---|
| `project_open` | 3MF projects only, no G-code |
| `project_import` | STL, OBJ and 3MF, no STEP and no ZIP archives. With `new_project` it replaces `project_new` |
| `project_export` | G-code, `.gcode.3mf`, `.3mf` and STL. Also replaces `project_save` |
| `object_transform` | Also centres, drops to the bed and scales to a size. Moves objects; `part_transform` moves, turns and resizes one part |
| `object_delete` | Whole objects. `part_delete` removes parts |
| `object_arrange` | Rows on one plate, by bounding box. It doesn't see a prime tower |
| `object_set_variable_layer_height` | Adaptive, custom or reset. No smoothing |
| `object_cut`, `object_simplify`, `part_boolean` | Closed meshes only, no connectors. Paint on those parts is lost |
| `part_add` | Basic shapes, not files |
| `plate_list` | Includes the plate's settings |
| `plate_slice_stats` | No grams per object |
| `settings_list`, `settings_get` | No descriptions, units or ranges. For 38 settings, the words they accept |
| `app_wait` | Waits for jobs. There are no dialogs |

## Only here

| Tool | What it does |
|---|---|
| `plate_compare` | Slices several sets of settings and puts them side by side |
| `object_analyze` | Finds overhangs, parts that start in the air, walls too thin to print and loose pieces |
| `plate_preview` | Draws the models or the sliced lines without the window, the lines by type or by filament |

## Possible, not built yet

- `calibration_generate_test`
- `object_set_instances`, `object_separate_instances`, `object_order`, `object_reload_from_disk`
- `part_replace`, or a part from a file
- `plate_lock`, `app_log`

## Left out on purpose

- Printing and printer status. The server doesn't talk to printers.
- Saving, deleting or importing presets, and preferences. They would change the app's own configuration.

## Needs the window

Painting, text, SVG, measuring, laying on a face, camera and window control, recordings, scripts and plugins.
