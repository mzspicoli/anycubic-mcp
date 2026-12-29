# Which settings to try

The first table was measured. The advice under it is ordinary printing experience: use it to choose what to slice, and
let the slice decide.

## What one change did to the time

Anycubic Slicer Next 2.0.0.3, Kobra X with a 0.4 mm nozzle, the slicer's standard 0.2 mm process and its PLA preset.
Starting point: 0.2 mm layers, 2 walls, grid at 15%, 5 top and 3 bottom layers, no supports.

| Change | Solid block 70x50x40 | Tray with thin walls | Lumpy stone, 9 cm | Pin 12x25 |
|---|---|---|---|---|
| Time at the start | 54 min | 55 min | 2 h 11 min | 12 min |
| 0.12 mm layers | +32% | +39% | +51% | +65% |
| 0.16 mm layers | +10% | +12% | +19% | +25% |
| 0.28 mm layers | -4% | -9% | -14% | -27% |
| 3 walls | +8% | +14% | +14% | +24% |
| 4 walls | +15% | +28% | +29% | +44% |
| Grid at 10% | -16% | -4% | -9% | 0% |
| Grid at 25% | +35% | +10% | +20% | +26% |
| Lightning at 15% | -21% | -25% | -30% | -26% |
| Cubic at 15% | +1% | +3% | -1% | +6% |
| Gyroid at 15% | +65% | +6% | +34% | +7% |

Four shapes on one printer, so take the direction and not the exact figure. What stands out:

- Thicker layers help small and curvy parts most. On a chunky block full of infill they barely matter.
- Lightning was the fastest infill on all four. Gyroid was the slowest, by a lot where there is much to fill.
- Six of those pins on one plate took 24 minutes. One at a time they would take 72, since small layers are slowed down
  to cool.

## Layer height (0.4 mm nozzle)

| For | Try |
|---|---|
| Faces, text, miniatures | 0.12 to 0.16 |
| Most things | 0.20 |
| Functional parts, drafts | 0.24 to 0.28 |

The preset for each height also has its own `overhang_*_speed`, `support_top_z_distance` and
`support_bottom_z_distance`. A project made for another height keeps the old ones when only `layer_height` changes, so
compare them with the preset of the new height. In a figure scene moved from 0.16 to 0.20 mm, taking them from the
0.20 preset saved 17 minutes in 9 hours.

A part with fine detail in one zone and plain sides elsewhere is a case for `object_set_variable_layer_height` or
`object_set_height_ranges`. The slicer refuses both together with organic tree supports.

## Walls and infill

- Display: 2 walls, or 3 with fine tips or if it will be sanded. Light use: 3. Load: 4 or more. For strength, walls
  are usually a better use of filament than infill.
- Display: lightning. Light use: grid or cubic at 15 to 20%. Load: 25 to 40%, after adding walls.
- Lightning only holds up the top surfaces. Never suggest it for a part that carries load, and look at the preview
  when there is a wide flat top.

## Top and bottom

`top_shell_thickness` is a minimum that wins over `top_shell_layers`. With the preset's 1 mm, going from 5 to 3 top
layers at 0.2 mm changed nothing at all. To get a thinner top, lower both. Below about 0.8 mm the infill starts to show
through. `bottom_shell_thickness` works the same way but is 0 in the preset.

## Supports

`support_threshold_angle` is measured from the bed, so a higher angle means more support. `object_analyze` gives the
overhang area below 15, 30 and 45 degrees, measured the same way.

| Change, with supports on | Lumpy stone | Wide cap on a stem |
|---|---|---|
| Time with tree supports at 30 degrees | 2 h 32 min, 54 g | 1 h 32 min, 25 g |
| 15 degrees | -11% | +1% |
| 45 degrees | +13% | 0% |
| `normal(auto)` at 30 degrees | -1%, 2 g more | -30%, 10 g more |

- Trees suit figures and leave fewer marks. Under a wide flat overhang, try normal supports too: they were much faster
  and used more filament.
- `support_on_build_plate_only` leaves out whatever hangs over the object itself, such as the roof beam of a scene on a
  base. On one such scene, turning it off, with `support_critical_regions_only` on and support blockers over the faces,
  cost 22 minutes in 9 hours. Of the 34 places of 1 mm² or more that started in the air, 33 were held instead of 20.
- A lower angle leaves steeper places unsupported. Say so when you suggest it.
- When supports take more than about a tenth of the print, try another orientation (`object_auto_orient`,
  `object_transform`) or a cut (`object_cut`) before tuning them.

## Before the numbers: placing the part

Common advice from beginners' guides and the OrcaSlicer wiki, worth checking before any variant:

- Put the largest flat face on the bed. Layers bond less than lines do, so a part that takes a load lies along it.
  Try turning the part before accepting supports.
- Clips and thin legs that bend when the part is fitted carry a load, even on a tiny part. Turn the part so the legs lie
  as close to the layers as they can, with no support on the faces that mate. A small frame in matte PLA had 1.4 x 2 mm
  legs at 57 degrees to the layers, and both clips broke the first time it was fitted. Laid on its long wall, that angle
  is 33 degrees. For thin legs, also suggest PETG, or a thicker root on the side that doesn't mate.
- Seam: for a part seen from one side, `seam_position` "back". On a round part, paint the seam into a recess.
  "aligned" can leave a visible groove.
- Brim only for tall thin parts or little contact with the bed. A flat, wide part doesn't need one.
- Ironing (`ironing_type` "top") when a flat top is what people will see. It costs time: on a 28.7 mm disc at 0.2 mm
  it added 2 min 17 s to 3 min 21 s.
- Anything narrower than about two line widths (0.8 mm with a 0.4 mm nozzle) turns into gap fill or disappears.
  Thicken it in the model or use thinner layers.
- One change at a time when you don't know the cause.

## Copies

Several small parts on one plate save time, as above. The other side: one that comes loose can ruin them all. For more
than a handful, suggest a first plate with one or two.

## Filament

Start from the preset for that material and read its values with `settings_get`. For another brand, keep the preset and
follow the temperature range on the spool. Leave `filament_max_volumetric_speed` alone without a flow test: it limits
the speed of the whole print, above all with TPU and PETG. After changing `nozzle_temperature`, look at
`nozzle_temperature_initial_layer` too.

## Models made by AI or by scanning

Expect holes in the mesh, thin bits and far more triangles than needed. Run `object_analyze`, set the real size first,
then simplify.
