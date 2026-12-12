# Parity with OrcaSlicer's MCP server

OrcaSlicer's nightly builds embed an MCP server that drives its window. This project reproduces, from outside
and without a window, what Anycubic Slicer Next's command line and project files allow. The catalogue below is
the tool list of the OrcaSlicer nightly of December 2026. It was read through the protocol; no OrcaSlicer code
was used.

Classes:

- **(a)** possible with the slicer's command line
- **(b)** possible by editing or reading the 3MF project, the presets or the G-code
- **(c)** needs the window: not possible here
- **–** outside the purpose of this server

"Done" means the tool exists here and a test with the installed slicer proves it. "Partly" names what is missing. "Not yet" is feasible but not built, and
unproven until somebody builds it.

## Application and jobs

| OrcaSlicer tool | Class | Here |
|---|---|---|
| `app_state` | b | Done: installation, project, presets, slices and jobs. No window state |
| `app_wait` | a | Partly: jobs only; there are no dialogs to wait for |
| `job_cancel` | a | Done |
| `app_log` | a | Not yet. A failed run returns the relevant log lines |
| `app_check_for_updates`, `app_open_web_page`, `app_show_config_folder`, `app_benchmark_3d_scene` | c | – |
| `action_list`, `action_run` | c | – |
| `preferences_get`, `preferences_set` | – | The app's own configuration is never written |
| `tool_list`, `tool_describe`, `tool_call` | – | Every tool is listed directly |
| `undo`, `redo` | b | Done: the last 50 changes of the project |

## Project

| OrcaSlicer tool | Class | Here |
|---|---|---|
| `project_open` | b | Done, for 3MF projects. G-code is not opened |
| `project_import` | a + b | Done: STL, OBJ, STEP, 3MF objects. It also starts a new project. No ZIP archives |
| `project_export` | a + b | Partly: `gcode`, `sliced_3mf` (one plate), `3mf`, `stl`. No `drc`, `toolpaths_obj`, `per_object` or `publish` |
| `project_save` | b | `project_export` to a 3mf, so that replacing a file is always explicit |
| `project_new` | a | `project_import` with `new_project`. A project without objects is not possible |
| `project_get_settings`, `project_set_settings` | b | `settings_list`, `settings_get` and `settings_set` with type `project` |

## Objects

| OrcaSlicer tool | Class | Here |
|---|---|---|
| `object_list` | b | Done: parts, overrides, height ranges, ears, open edges. No paint or screen rectangles |
| `object_transform` | b | Done for instances, also to another plate. Not for parts |
| `object_clone` | b | Done |
| `object_delete` | b | Partly: whole objects, not instances or parts |
| `object_arrange` | b | Partly: rows of bounding boxes on one plate. The command line's own arrange (a) nests better, but re-exports every mesh and re-centres it |
| `object_auto_orient` | a | Done, with the slicer's algorithm |
| `object_set_printable` | b | Done for objects, not for single instances |
| `object_rename`, `object_mirror` | b | Done |
| `object_center`, `object_drop`, `object_scale_to_fit` | b | Calls of `object_transform` |
| `object_set_instances`, `object_separate_instances`, `object_order` | b | Not yet. `object_clone` makes separate objects |
| `object_set_height_ranges`, `object_set_variable_layer_height`, `object_set_brim_ears` | b | Done. Layer heights: adaptive, custom or reset; no smoothing. Ears print only with `brim_type` `painted` |
| `object_assemble`, `object_split` | b | Done: split into objects or parts |
| `object_reload_from_disk` | b | Not yet |
| `object_simplify`, `object_cut`, `part_boolean` | b | Done, with the Manifold library. Closed meshes only; cuts have no connectors, and paint on the parts involved is lost |
| `object_fix` | – | Better done in a mesh tool before importing |
| `object_add_primitive` | b | Done: cube, cylinder, sphere, cone, disc, torus |
| `object_add_text`, `object_add_svg`, `object_add_handy_model` | c | – |
| `object_lay_on_face`, `object_measure`, `object_paint`, `gizmo_pick_file` | c | –. `object_auto_orient` or `rotate` cover part of the first |
| `object_select`, `object_set_auto_drop` | c | –. Selections exist only in the window; `drop_to_bed` is an argument here |
| `part_add`, `part_change_type` | b | Done: part, negative, modifier, support blocker and enforcer, from a basic shape. Also `part_delete` |
| `part_replace` | b | Not yet, nor a part from a file |

## Plates and slicing

| OrcaSlicer tool | Class | Here |
|---|---|---|
| `plate_list` | b | Done |
| `plate_slice` | a | Done, as a background job. Also reports settings the slicer ignored and objects it dropped |
| `plate_slice_stats` | b | Done: summary, line types with grams, layers. No grams per object |
| `plate_select` | c | –. Tools take the plate as an argument |
| `plate_add`, `plate_delete`, `plate_duplicate`, `plate_rename`, `plate_set_settings`, `plate_set_custom_gcode` | b | Done. `plate_get_settings` is part of `plate_list`. Custom G-code: pause, filament change, own lines |
| `plate_lock` | b | Not yet |
| `calibration_generate_test` | a + b | Not yet |
| – | a | **`plate_compare`**: several setting variants side by side. OrcaSlicer has no such tool |
| – | a | **`object_analyze`**: overhangs, walls too thin to print, loose pieces. OrcaSlicer has no such tool |

## Settings, presets and filaments

| OrcaSlicer tool | Class | Here |
|---|---|---|
| `settings_list`, `settings_get` | b | Partly: values, preset values and, for 38 settings that take a word, the words accepted (measured). No labels, descriptions, units or ranges: they exist only inside the program |
| `settings_set` | b | Done for the project, objects and parts; height ranges and plates have tools of their own. Wrong words and impossible layer heights are refused beforehand, other ranges by the slicer |
| `settings_list_pages`, `settings_set_mode` | c | –. Pages exist only in the window; `settings_list` has `query` |
| `preset_list` | b | Done |
| `preset_select` | b | Done |
| `preset_save`, `preset_delete`, `preset_import`, `preset_export` | b | Not built on purpose: they would write to the app's real configuration |
| `preset_sync`, `preset_migrate_filaments` | c | – |
| `filament_list`, `filament_set_colour`, `filament_add`, `filament_delete` | b | Done. Also `object_set_filament`, for objects and parts |
| `filament_set_flushing` | b | Through `settings_set` with type `project` (`flush_multiplier`, `flush_volumes_matrix`) |
| `filament_add_mixed`, `filament_edit_mixed` | b | – |
| `filament_sync_ams`, `filament_install`, `filament_uninstall`, `printer_install`, `printer_uninstall`, `printer_list_models` | c | –. Every preset on disk can be used, installed in the app or not |

## Printers

| OrcaSlicer tool | Class | Here |
|---|---|---|
| `print_start`, `print_pause`, `print_resume`, `print_stop`, `printer_send`, `printer_status`, `printer_test_host` | – | Left out on purpose: nothing here talks to a printer. What would be possible: [printer-control.md](printer-control.md) |

## Window, recordings, scripts and plugins

| OrcaSlicer tool | Class | Here |
|---|---|---|
| `window_list`, `window_open`, `window_set`, `window_screenshot`, `view_set` | c | –. `plate_preview` draws the models and the sliced lines itself |
| `widget_list`, `widget_click`, `widget_set_value`, `mouse_gesture`, `keyboard_press`, `webview_run_javascript`, `dialog_answer`, `dialog_auto_answer` | c | – |
| `recording_start`, `recording_stop`, `recording_encode` | c | – |
| `replay_export`, `replay_run`, `script_run`, `script_list_api`, `script_describe_api` | c | –. They run inside the program |
| `plugin_*` (7 tools) | c | –. Anycubic Slicer Next has no such plugins |
