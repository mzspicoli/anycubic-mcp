# How Anycubic Slicer Next's command line behaves

Measured with 2.0.0.3 on macOS (Apple Silicon) in December 2026, and what is under Windows with 2.0.0.7. Each point
shaped the code.

## Silent mistakes

- **A filament setting can have copies per nozzle material, and the copy wins.** `nozzle_temperature` has
  `nozzle_temperature_HS` and `nozzle_temperature_BRASS`; fan and layer-time settings too. The slicer fills a
  missing copy from the plain setting, then uses the copy for the printer's `nozzle_type` (`hardened_steel`:
  `_HS`, `brass`: `_BRASS`). Setting only the plain key has no effect and no message. `settings_set` writes the
  copies too. (The existence of these copies was first described in pri-te-sh/anycubic-slicer-mcp's notes.)
- **An unknown choice falls back to the default.** `sparse_infill_pattern = banana` slices with `crosshatch` and
  exit code 0. `plate_slice` compares the settings block of the G-code with what was asked: `not_applied`.
- **An object outside the bed is left out**, exit code 0. `plate_slice` refuses beforehand, and compares the
  number of instances afterwards: `missing_objects`.
- **At each filament change the G-code states the time so far in the same words as the total at the end.** Reading
  the first match gave 21 minutes for a print of 56. The stretch between `FLUSH_START` and `FLUSH_END` has no moves,
  about 40 s each on a Kobra X; `plate_slice_stats` lists it as "Filament change".
- **Arranging an import can turn a model by 90 degrees about Z** (150 x 89 mm became 89 x 150). It does so with
  `--arrange 1`; `--allow-rotations=0` made it worse. `project_import` turns them back.
- **`nozzle_temperature` does not reach the first layer**, which has `nozzle_temperature_initial_layer`. The same holds
  for bed temperatures. `settings_set` says so.

- **A pause message is not in the G-code.** The project keeps it, but at that layer there is only `;PAUSE_PRINT` and the
  printer's pause command.
- **The filament used includes the purge at colour changes**, which no printed line shows. In the G-code it is the
  difference between the stated total and the lines.
- **Printing one object after another, the purge between two of them is in no total**, and the changes are not counted.
  Four objects of one colour each were given 12.81 g; `purge_between_objects_g` adds an estimate of 0.73 g, worked out
  from the purge volumes. For changes inside an object the same sum came within 7% of the slicer's weight.

## Crashes

- **A plate with a name crashes it, always** (`plater_name` not empty). Copies made for the slicer have blank names.
- **An object more than 0.001 mm below the bed crashes it, always.** If nothing on the plate touches the bed, it
  refuses with 156 and "Unable to create exclude triangles". `plate_slice` checks both beforehand.
- **An object standing on a point stops it with 156 and no reason** ("found slicing or export error for partplate 1.
  Errors"), even at the highest log level. The first layer comes out empty. `plate_slice` names the object.
- **STEP files are refused** with 250, "Unknown file format", though the app opens them.
- A number it cannot read (`layer_height = abc`) crashes it. `settings_set` refuses such values.
- `--scale` and `--rotate` crash it, so transforms are written into the 3MF.
- Tree supports crash now and then in `TreeSupport::drop_nodes`; the same input passes on another try. A crash
  is retried once.
- A crash is seen as a negative code (signal) or 129 to 143. Ordinary errors are 156 to 255, with a message:
  a layer higher than the nozzle allows gives 205.
- **Stopped or crashed, it leaves its working files**, a copy of the model among them, in `anycubicslicer_model` in the
  temporary folder (`TMPDIR`, on Windows `TEMP`). The server gives each run a temporary folder of its own.
- macOS may show its crash report window for every crash.

## Windows

- **Exit codes have no sign.** A refusal with -51, seen as 205 on macOS, arrives as 4294967245. The server turns these
  back into 156 to 255. A crash is a code such as 3221225477 (0xC0000005).
- The program has no console, but its log still arrives on stdout and stderr. No visible window showed up, not even
  for a crash, which ended within a second.
- A crash makes it look for `Crashreporter.exe`. 2.0.0.7 does not ship that file; older versions do.
- `AnycubicSlicerNext.conf` ends with a line `# MD5 checksum ...`, so the file as a whole is not valid JSON.
- The version is only in the text part of the program's version information (2.0.0.7). The numeric part says 2.0.0.0.
- A model file with a path of 265 characters is refused with 253, "No such file", even with long paths enabled in
  Windows.
- G-code has plain LF line ends.
- 2.0.0.7 accepts the same words as 2.0.0.3 for every setting in `values.json`.

## Not deterministic

Four runs of one project with tree supports (identical settings block) gave:

| Run | Time | Filament |
|---|---|---|
| 1 | 13h 5m 15s | 183.98 g |
| 2 | 13h 20m 41s | 187.63 g |
| 3 | 13h 21m 35s | 187.79 g |
| 4 | 13h 19m 44s | 187.42 g |

Between two of them, the number of wall, infill and surface sections was practically the same; only the support
sections differed. Differences below about 3% between variants with tree supports mean nothing. `plate_compare`
has `repeats` for that.

## What the project's extra files mean

- `layer_config_ranges.xml`, `layer_heights_profile.txt` and `brim_ear_points.txt` number objects by their place in
  the list, from 1, not by id. Deleting or adding objects shifts them, so they are renumbered on writing.
- A layer height profile is used only if its last Z equals the object's height.
- Brim ears are in the object's own coordinates, at its bottom, and print only with `brim_type` `painted`.
- `custom_gcode_per_layer.xml`: type 1 is a pause, 2 a filament change (only with mode `MultiAsSingle`), 4 own lines.
  Types 0 and 3 do nothing on this printer. A code goes to the nearest layer; one below the first layer is dropped.
- Per plate: `print_sequence`, `first_layer_print_sequence`, `spiral_mode` (the word `true`; `1` is ignored) and
  `bed_type`, of which only Cool Plate, High Temp Plate and Textured PEI Plate survive on a Kobra X.
- Filaments with incompatible nozzle temperatures on one plate are refused with 194, a plate without objects with 206.
  A project from Bambu Studio whose printer was switched to a Kobra X but whose process and filaments are still
  Bambu's (`@BBL` in the name) gets 194 too. `preset_select` the process and each filament before slicing.
- Parts with the same mesh share its number in `model_settings.config`. The slicer reads their settings in the order
  they are listed, one entry per copy.

## Useful facts

- `--export-settings out.json project.3mf` writes the settings back in 0.2 s without slicing, with unknown words
  replaced by the default. `scripts/measure_values.py` uses it to measure the words each setting accepts; run it
  again for a new version of the slicer.
- `--pipe` gave no progress messages.
- Any setting also works as an option (`--layer-height 0.28`). The server does not use that: a project with the
  change inside is the same thing the user can open later.
- `calc_exclude_triangles: Unable to create exclude triangles` is printed by successful runs too.
- `--clone-objects` works on model files only, not on a 3MF. `--repetitions 3` does copy a 3MF's plate, but only
  when slicing one plate (`--slice 0` gives 254).
- `--arrange 1` keeps about 2 mm between objects and turns some by 45 degrees. **What does not fit goes to new
  plates, exit code 0**: 60 objects became plates of 27, 28 and 5, each with its own G-code. Anyone reading only
  `plate_1.gcode` gets the numbers of a part of the job. `object_clone` and `object_arrange` refuse instead, and
  name a smaller spacing if one fits.
- `--sanitize-3mf` needs `--export-3mf`, and wrote no thumbnails in spite of its help text (tried with a project
  that had none).
- A larger `support_threshold_angle` means more support. On one model, 15, 22 and 35 degrees took 12h 27m,
  13h 1m and 15h 59m.
- `--arrange` and `--orient` with `--export-3mf` work without slicing. The exported project has its meshes
  re-centred, so its positions cannot be copied back, but its rotations can.
- `--export-stl` writes a folder with one file per object.
- Plates sit on a grid: `ceil(sqrt(n))` columns, a step of 1.2 times the bed, rows going down in Y.
- G-code from the command line holds no thumbnail. A project's existing plate pictures are copied as they are,
  so they can show an older arrangement.
- `M73` lines end in `NormalR<seconds>s`, the remaining time, which `plate_slice_stats` uses for times per line
  type and layer. The "first layer printing time" in the file is wrong (1 s).
- `AnycubicSlicerNext.conf` holds the selected printer and the folder of the signed-in user's presets. It also
  holds account secrets: read only those two values.
