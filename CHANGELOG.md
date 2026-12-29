# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

First version.

### Added

- Open, edit and export Anycubic Slicer Next projects, or start one from STL or OBJ files.
- Change settings for the project, an object or a part, and switch presets.
- Move, copy, arrange, cut, split, join and simplify objects. Add holes, modifiers and support blockers.
- Height ranges, variable layer height, brim ears, pauses and filament changes.
- Several plates and filaments.
- Slice in the background, compare sets of settings, and see the time per line type.
- Pictures of the plate and of the sliced layers.
- `object_analyze` for overhangs, thin walls, loose pieces, and parts that start in the air: where they are and, once
  the plate is sliced, whether a support holds them.
- `object_transform_many` moves several objects at once; `object_reorder` sets the order they print in.
- `part_transform` moves, turns and resizes one part inside its object, for instance to lower one colour of a logo.
  `object_list` with `detail` gives each part's size.
- `plate_preview` with `colour_by: "filament"` draws the sliced lines in the colour of the filament that prints them. It
  replaces a saved picture with `overwrite`.
- A slice says which filament prints each object and in what order, and estimates the purge between objects printed
  one by one, which the slicer leaves out of its weight.
- The optional `optimize-print` skill, with a script that splits a painted model by colour and adds pegs. It also
  covers placing a part (clips, seam, brim, ironing, thin detail), raised lettering in another colour, reminders to
  pass on with the file, and colours side by side all the way up: the body in one colour, the colours only at the top.
- `preset_select` takes a process or filament name without the printer suffix when only one preset fits.
- Windows 11, with Anycubic Slicer Next 2.0.0.7.

### Fixed

- Parts that are copies of each other have settings of their own. A filament or setting given to one of them, or to
  the whole object, went to the last copy only.
- On Windows: the presets and the printer selected in the app were not found, an ordinary refusal was reported as a
  crash, exporting to a protected folder never ended, and `object_cut` cut at a slant on ARM computers.
- Closing the client during `plate_compare` stops the slicer at once.
- A slicer that is stopped or crashes no longer leaves a copy of the model in the temporary folder.
- A file that cannot be written is named, with the likely reasons.
