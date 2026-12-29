---
name: optimize-print
description: Find the best trade between print time, filament, strength and looks for a 3D model, by slicing real variants with the anycubic-mcp server. Use when someone wants to optimise or prepare a 3D print, cut its print time, pick slicer settings, find out why a print takes so long, or waste less filament on colour changes, for a 3MF, STL or OBJ file and an Anycubic printer.
---

# Optimise a print

Needs the `anycubic-mcp` server. If its tools are missing, say so and stop: numbers made up without slicing are the
thing this skill exists to avoid.

Two rules come before everything else:

- Recommend only what you sliced, next to the project as it was. Rules of thumb get the direction wrong often enough
  that a plan made only from them can come out slower than the original.
- Leave the person's file alone. Export to a new name.

## 1. Ask once

Ask only for what the file and the conversation don't tell you: what the part is for (display, light use, carries
load, throwaway), how fine it should look, how many copies, and the filament. Skip the questions when the request
already answers them.

## 2. Look

1. `project_open` for a 3MF project. `project_import` for STL or OBJ: it needs the printer, so ask which one
   if `app_state` shows none selected in the app. Check `sizes_mm`; a part 25.4 or 1000 times off was drawn in
   inches or metres.
2. `object_analyze` for each different object. What to do with the answer:
   - `closed: false`: tell the person to repair it in the app. Slicing may still work, but look at the preview.
   - `thin`: places narrower than one line are not printed at all. Scaling up or thickening the model is the cure.
   - `overhangs` below 30 degrees and supports off: check the preview before saying supports aren't needed. Ceilings
     that can be bridged are counted too.
   - `starts_in_air`: places printed on nothing unless a support holds them. Run `object_analyze` again after step 5,
     and `supported` says which ones are held. If large ones aren't, add a variant with `support_on_build_plate_only`
     off: supports that start on the bed can't reach what hangs over the object itself.
   - A small `bed_contact_cm2` under a tall part: suggest a brim or `object_set_brim_ears`.
   - Several `pieces` in one object: ask if they should be separate (`object_split`).
   - It doesn't look for clips. Find them with `plate_preview`, and if there are any, choose how the part lies before
     anything else: see "placing the part" in [references/settings.md](references/settings.md).
3. `settings_get` for `layer_height`, `wall_loops`, `sparse_infill_pattern`, `sparse_infill_density`,
   `top_shell_layers`, `top_shell_thickness`, `bottom_shell_layers`, `enable_support`, `support_type`,
   `support_threshold_angle`. Check `object_list` for overrides: they beat the project's settings, so a change to the
   project does nothing on those objects.
4. `preset_select` if the filament is another one, and `object_clone` for the copies, before measuring anything.
   If not everything fits, `plate_add` and spread them. A project from Bambu Studio may still have Bambu's process and
   filament presets (`@BBL` in the name) after the printer was switched: select the Kobra X ones, or slicing fails
   with 194.
5. `plate_slice`, then `plate_slice_stats`. The time per line type says where to look: no point in touching infill
   when supports take a third of the print.

## 3. Measure

Read [references/settings.md](references/settings.md), pick three to six variants that go after the biggest items, and
run `plate_compare`. It leaves the project as it is and slices the current settings along with the rest.

- Change one thing per variant first. Then combine the winners in a second run, because savings don't add up.
- Use `repeats: 3` when supports are on. Tree supports give times a few percent apart from run to run.
- Throw away a variant with `not_applied` or an `error`, and fix the value.
- More than a million triangles makes everything slow. Offer `object_simplify` with 0.05 mm, compare pictures before
  and after with `plate_preview`, and `undo` if the shape suffered.

More than one colour on the plate: read [references/colours.md](references/colours.md) too. Splitting the model by
colour can save more than every other setting together.

## 4. Recommend

Show a short table: variant, time, filament, and what is given up. Name one and say why. If the best one saves less
than about 5%, say it isn't worth changing.

Don't touch these unless asked: outer wall speed and acceleration, cooling, temperatures, and turning supports off.
They decide whether the print succeeds, and slicing can't tell you that.

## 5. Export

1. `settings_set` with the chosen values, `plate_slice`, and check that the time matches the one in the table.
2. `object_analyze` once more if anything started in the air: nothing large should be left with `supported: false`.
   `plate_preview` with `show: "slice"`: look at the top, at bridges and at what the supports hold.
3. `project_export` to a new `.3mf` next to the original, unless the person wants G-code.

With the file, add only the reminders that apply to this part and filament:

- Watch the first layer. Lines should be flat and touch each other; round and apart, or the nozzle scraping, means stop
  and fix it.
- Clean bed: soap and water now and then, isopropyl alcohol between prints, and no fingers on the surface.
- Damp filament (popping at the nozzle, strings, bubbles, brittle filament): dry it first, PLA at 50 to 55 °C for 6 to
  8 hours, and no longer.
- PLA with the bed at 60 °C in a closed printer: open the door or the lid, or it may soften before the nozzle.
- Textured plate: let it cool and flex it rather than scraping with metal.

Ask the person to open the result in the app and look at the preview before printing. If they come back with the real
time or a failure, believe that over the slicer's estimate.
