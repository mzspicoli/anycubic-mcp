# Two or more colours with little purge

Printed layer by layer, a plate changes filament in every layer that has two colours, and every change purges. When each
part has one colour and the plate prints one object at a time, there is one change per colour.

Two small cats in red hats, with a Kobra X, PLA and 0.2 mm layers. The times are the slicer's estimates:

| | Time | Filament | Changes |
|---|---|---|---|
| In one piece | 1h 30m | 29.4 g, of which 14.4 g purge and 5.5 g prime tower | 49 |
| Split, the hats first and then everything white | 44 min | 10.8 g with purge and supports | 1 |

What it costs: the parts have to be pressed together, and a seam shows where the colours meet. Say so, and show both
versions measured. Let the person choose.

## When it's worth looking

`plate_slice_stats` shows "Filament change" and "Prime tower" high in the list, and `filament_changes` is large. It
doesn't pay when the colours change only once or twice in height, as with a sign or lettering on a flat top.

## Colours side by side all the way up

A logo, a sign or a keychain whose colours sit next to each other from the bottom to the top changes filament in
every layer. Pegged parts don't help there: the letters come out loose, held only at the sides, and need glue. Print
the whole body in one colour and the other colours only at the top. From the front it looks the same.

1. `object_set_height_ranges` on the object, with the body's `filament_slot`, from 0 to about 4 layers below the top.
2. Above that, each part keeps its own colour.

For colours that stand out in relief, make the parts in the background colour shorter: `part_transform` with
`scale: [1, 1, f]` on each of them keeps its base where it was (`object_list` with `detail` gives each part's height).
End the range one layer below their new top, so the colour above sits one layer deep in them, as in the next section.
After slicing, `plate_preview` with `show: "slice"` and `colour_by: "filament"` shows where each colour ended up.

A logo in three colours, about 236 mm wide, PLA, 1 mm relief. Slicer estimates, not checked with a real print yet:

| | Time | Filament | Changes |
|---|---|---|---|
| Colours all the way up | 9h 00m | 203 g | 116 |
| Body in one colour, the colours on top | 3h 29m | 67 g | 7 |

## Raised lettering or a logo in another colour

It can't be split into pegged parts, so it prints in one piece. Sunk only onto the flat top of the part below, thin
letters came off under a fingernail in a test print. Sink the upper colour one or two layers into a recess of the
same shape in the part below, so that it is held at the sides as well. That helps in theory and in the slicer; a real
print with it has not been checked yet.

Make the sunk depth a whole number of layers. Each layer that holds both colours is one more change: on a 28.7 mm disc
at 0.1 mm layers, a 0.2 mm recess gave 3 changes and a 0.1 mm recess 1.

## Split

- Each colour already is a part or a loose piece: `object_split`. Without a peg the parts have to be glued.
- The colours are painted on one mesh: use [split_by_colour.py](../scripts/split_by_colour.py). It needs `uv`, which
  fetches its two libraries the first time.

1. Set the final size before cutting. Scaling later also scales the gap around the pegs.
2. `uv run split_by_colour.py borders model.3mf` lists where colours meet. A border up to about 0.3 mm rms off its plane
   can be cut. For a more curved one, try a plane along the nearest crease, and look at the result.
3. Cut the smallest part first. The normal points to the part that comes off:
   `uv run split_by_colour.py cut model.3mf --point X Y Z --normal X Y Z --names rest pompom --out FOLDER`
4. For the next colour, cut `FOLDER/rest.stl` the same way, with new names.
5. Read the warnings. "Won't go straight in" means another plane. "Won't lie flat" means supports.

The peg is 5 mm square and 3 mm high unless you say otherwise. The script says how large it can be. For a narrow neck
that widens right above the cut, `--wall 0.3` lets a thin peg in.

The gap, `--clearance`, is per side. 0.1 mm gave a snug fit in a test print with 10 mm pegs: Kobra X, matte PLA, 0.2 mm
layers. Other filaments and printers differ, so suggest printing one small joint before the whole plate.

It can't follow a curved border, or a ring that goes around something. Cut those by hand or print them in one piece.

## Put it on the plate

1. `project_import` the `bed_*.stl` files. The slicer may list them in another order: read `object_list`.
2. `object_set_filament` for each part, before copying or joining.
3. `object_clone` for the copies, with `arrange` false, and `object_transform_many` to place them: parts of one colour
   about 6 mm apart, and at least 66 mm between the colours.
4. `object_assemble` each colour into one object, so that it prints layer by layer with no change of filament.
5. `object_reorder` if needed. The tallest goes last.
6. `plate_set_settings` with `print_sequence` "by object", and `enable_prime_tower` off when there is only one change.
7. Supports and brim per object, with `settings_set` and `object`.
8. `plate_slice`. Check that `filament_changes` is what you expect and that `object_filaments` gives each object one
   slot. `filament_g` leaves out the purge between objects: add `purge_between_objects_g`.

The distances are for the Kobra X, where the slicer refused 64 mm between objects and took 66. It also refuses a plate
where the print head would hit something already printed: on that printer, anything over 30 mm tall that isn't last. If
it doesn't fit, give each colour a plate of its own.
