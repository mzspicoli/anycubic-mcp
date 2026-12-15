"""The tools that edit the model: objects, parts, layer heights, plates, filament slots, and undo."""

from __future__ import annotations

from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict  # pydantic refuses the one in typing on Python 3.11

from . import analysis, editing, gcode
from .app import InstanceIndex, ObjectIndex, ObjectIndexes, PartIndex, PlateIndex, Slot, session, tool
from .errors import ToolError
from .project import filament_of

Shape = Literal["cube", "cylinder", "sphere", "cone", "disc", "torus"]
PartType = Literal["part", "negative", "modifier", "support_blocker", "support_enforcer"]


class HeightRange(TypedDict):
    min_z: float
    max_z: float
    settings: NotRequired[dict[str, Any]]
    filament_slot: NotRequired[int]


class Ear(TypedDict):
    position: list[float]
    radius: NotRequired[float]


class LayerPlace(TypedDict):
    z: NotRequired[float]
    layer: NotRequired[int]


class LayerCode(TypedDict):
    type: Literal["pause", "custom", "change_filament"]
    z: NotRequired[float]
    layer: NotRequired[int]
    gcode: NotRequired[str]
    message: NotRequired[str]
    filament_slot: NotRequired[int]


# ---------------------------------------------------------------------- history
@tool()
def undo() -> dict[str, Any]:
    """Take back the last change to the project (up to 50). If a plate was not sliced
    since, its slice from before that change is valid again."""
    s = session()
    with s.lock:
        s.current().undo()
        return s.current().history()


@tool()
def redo() -> dict[str, Any]:
    """Put back what undo took back, until the next change."""
    s = session()
    with s.lock:
        s.current().redo()
        return s.current().history()


# ---------------------------------------------------------------------- objects
@tool(read_only=True)
def object_analyze(object: ObjectIndex, instance: InstanceIndex = 0) -> dict[str, Any]:
    """What the shape of an object, as it stands on the bed, says about printing it. overhangs: area facing down
    with a slope below 15, 30 and 45 degrees from the bed and the heights where it is. The slicer's
    support_threshold_angle is measured the same way, so a higher one means more support; ceilings that could be
    bridged are counted. thin: percent of the horizontal sections narrower than one and than two wall lines, and
    the worst height. starts_in_air: pieces of a layer with nothing of the object under them, the largest first, with
    the height of their underside and their centre on the plate: without a support they are printed on nothing. If the
    plate has an up-to-date slice, supported says which of them have one under most of their area, except with a
    raft. Pieces smaller than a line are left out, and layers of varying height are taken as layer_height.
    bed_contact_cm2, pieces that do not touch, and whether the mesh is closed. Negative parts are taken out first.
    Thin floors and roofs are not looked for. Up to half a minute for millions of triangles."""
    s = session()
    with s.lock:
        p = s.current()
        obj = p.object(object)
        done = s.slices.get(p.instance(obj, instance).plate)
        fresh = done and done.revision == p.revision
        return {"object": object, "instance": instance} | analysis.analyze(
            p, obj, instance, (lambda: gcode.toolpath(done.gcode)) if fresh else None
        )


@tool(idempotent=True)
def object_rename(object: ObjectIndex, name: str, part: PartIndex | None = None) -> dict[str, Any]:
    """Rename an object, or with part one of its parts."""
    s = session()
    with s.lock:
        p = s.current()
        editing.rename(p, p.object(object), name, part)
        return {"object": object, "part": part, "name": name}


@tool()
def object_mirror(objects: ObjectIndexes, axis: Literal["x", "y", "z"]) -> dict[str, Any]:
    """Mirror objects along an axis of the bed, around their own centre."""
    s = session()
    with s.lock:
        editing.mirror(s.current(), objects, axis)
        return {"mirrored": objects, "axis": axis}


@tool()
def object_add_primitive(
    shape: Shape,
    size: list[float] | None = None,
    name: str | None = None,
    plate: PlateIndex = 0,
    position: list[float] | None = None,
) -> dict[str, Any]:
    """Add a simple solid as a new object resting on the bed. size in mm: cube [x, y, z]; cylinder, cone and
    disc [diameter, height]; sphere [diameter]; torus [inner diameter, tube diameter]. position [x, y] on the
    plate, default its centre, possibly over other objects."""
    s = session()
    with s.lock:
        p = s.current()
        index = editing.add_primitive(p, shape, size, name, plate, position)
        return p.describe()[index]


@tool()
def object_split(
    object: ObjectIndex, into: Literal["objects", "parts"] = "objects", keep_z: bool = False
) -> dict[str, Any]:
    """Separate the pieces of an object that do not touch each other, into objects (added last, the original
    removed) or into parts of the same object. Pieces go down to the bed unless keep_z."""
    s = session()
    with s.lock:
        p = s.current()
        with p.atomic():
            return editing.split(p, p.object(object), into, keep_z) | {"object_count": len(p.objects())}


@tool()
def object_assemble(objects: ObjectIndexes, name: str | None = None) -> dict[str, Any]:
    """Join objects into one whose parts keep their places, added last in the list. Then part_change_type can
    turn one into a modifier, a hole (negative) or a support blocker, and part_boolean can fuse them."""
    s = session()
    with s.lock:
        p = s.current()
        with p.atomic():
            return editing.assemble(p, objects, name) | {"object_count": len(p.objects())}


@tool()
def object_cut(
    object: ObjectIndex,
    z: float | None = None,
    point: list[float] | None = None,
    normal: list[float] | None = None,
    keep: Literal["both", "upper", "lower"] = "both",
    lay_flat: bool = True,
    instance: InstanceIndex = 0,
) -> dict[str, Any]:
    """Cut an object in two along a level plane z mm above the bed, or the plane through point with that normal,
    in plate coordinates; upper is the side the normal points to. The pieces replace the object at the end of
    the list, resting on the bed, the upper one on its cut face unless lay_flat is false. They overlap:
    object_arrange afterwards. No connectors. Needs a closed mesh (object_list with detail: open_edges 0)."""
    if (z is None) == (point is None and normal is None):
        raise ToolError("Give z, or point and normal.")
    if z is None and (point is None or normal is None or len(point) != 3 or len(normal) != 3):
        raise ToolError("point and normal go together, each [x, y, z].")
    s = session()
    with s.lock:
        p = s.current()
        where = (point, normal) if z is None else ([0.0, 0.0, z], [0.0, 0.0, 1.0])
        with p.atomic():
            return editing.cut(p, p.object(object), instance, *where, keep, lay_flat)


@tool()
def object_simplify(object: ObjectIndex, tolerance: float = 0.02) -> dict[str, Any]:
    """Reduce the triangles of an object, moving its surface by about tolerance mm at most. Needs a closed
    mesh."""
    s = session()
    with s.lock:
        p = s.current()
        with p.atomic():
            return editing.simplify(p, p.object(object), tolerance)


@tool(idempotent=True)
def object_set_filament(
    objects: ObjectIndexes, filament_slot: Slot, part: PartIndex | None = None
) -> dict[str, Any]:
    """Print objects, or one part of one object, with a filament slot (1-based; filament_list)."""
    s = session()
    with s.lock:
        s.current().set_filament(objects, filament_slot, part)
        return {"objects": objects, "part": part, "filament_slot": filament_slot}


# ---------------------------------------------------------------------- layers of an object
@tool(idempotent=True)
def object_set_height_ranges(object: ObjectIndex, ranges: list[HeightRange]) -> dict[str, Any]:
    """Replace an object's height ranges: between min_z and max_z mm it prints with the process settings given,
    such as {"layer_height": 0.1, "wall_loops": 4}, or with another filament_slot. Ranges may touch but not
    overlap. [] removes them all. A setting that rules a whole object (supports, brim) has no effect here."""
    s = session()
    with s.lock:
        p = s.current()
        obj = p.object(object)
        editing.set_height_ranges(p, obj, list(ranges))
        reply = {"object": object, "height": round(editing.height(p, obj), 3)} | p.extras.describe(obj.id)
        if ranges and "layer_height_profile" in reply:
            reply["note"] = "Its variable layer heights replace the layer heights of these ranges."
        return reply


@tool(idempotent=True)
def object_set_variable_layer_height(
    object: ObjectIndex,
    action: Literal["adaptive", "custom", "reset"],
    quality: float = 0.5,
    points: list[list[float]] | None = None,
) -> dict[str, Any]:
    """Give an object layer heights that vary with Z. adaptive: thin layers where the surface is shallow and
    would show steps, thick where it is steep; quality from 0 (finest) to 1 (fastest). custom: points
    [[z, layer height], ...] in mm, the height changing evenly between them. reset: back to one height.
    Turning or resizing the object resets it. The slicer refuses them together with organic tree supports."""
    s = session()
    with s.lock:
        p = s.current()
        obj = p.object(object)
        return {"object": object} | editing.set_layer_heights(p, obj, action, quality, points)


@tool(idempotent=True)
def object_set_brim_ears(
    object: ObjectIndex, points: list[Ear], instance: InstanceIndex = 0, use: bool = True
) -> dict[str, Any]:
    """Replace an object's brim ears: discs on the first layer, centred at each position [x, y] mm on the plate,
    with a radius in mm (default 5), usually at sharp corners that tend to lift. They print only with
    brim_type "painted", which use sets on the object. [] removes them."""
    s = session()
    with s.lock:
        p = s.current()
        obj = p.object(object)
        with p.atomic():
            editing.set_ears(p, obj, instance, list(points))
            if use:
                p.set_object_overrides(obj, {"brim_type": "painted" if points else None})
        own = p.object_overrides(obj).get("brim_type") or p.settings.config.get("brim_type")
        return {"object": object, "ears": len(points), "brim_type": own}


# ---------------------------------------------------------------------- parts
@tool()
def part_add(
    object: ObjectIndex,
    type: PartType,
    shape: Shape,
    size: list[float] | None = None,
    position: list[float] | None = None,
    name: str | None = None,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Add a shape to an object: part (solid), negative (a hole), modifier (a zone with its own settings, e.g.
    {"sparse_infill_density": "50%"}), support_blocker or support_enforcer. Shapes and sizes as in
    object_add_primitive, upright on the bed; position [x, y, z] is the centre of the shape on the plate, default
    the centre of the object. To use a model as a part, import it and object_assemble."""
    s = session()
    with s.lock:
        p = s.current()
        obj = p.object(object)
        with p.atomic():
            index = editing.add_part(p, obj, type, shape, size, position, name)
            if settings:
                p.set_overrides(p.part(p.object(object), index).settings, settings)
        return {"part": index, "object": p.describe()[object]}


@tool()
def part_transform(
    object: ObjectIndex,
    part: PartIndex,
    mode: Literal["relative", "absolute"] = "relative",
    translate: list[float] | None = None,
    rotate: list[float] | None = None,
    scale: float | list[float] | None = None,
    size: list[float | None] | None = None,
) -> dict[str, Any]:
    """Move, turn or resize one part inside its object, as object_transform does for an instance. All in the
    object's own coordinates, before its instances place it: translate [x,y,z] mm; rotate [x,y,z] degrees about
    the object's X, then Y, then Z axis; scale a factor or [x,y,z] along the part's own axes; size [x,y,z] mm
    along them, null to keep an axis (one value with two nulls keeps the proportions). The part keeps its centre
    in X and Y and its lowest point unless translate moves it, so scale [1, 1, 0.5] halves its height on the same
    base. The reply, like object_list with detail, gives the part's size along the object's axes, which are its
    own unless it was turned. mode says whether rotate and scale add to the part's placement or replace it. An
    object that stood on the bed is put back on it."""
    s = session()
    with s.lock:
        p = s.current()
        with p.atomic():
            size = editing.transform_part(p, p.object(object), part, mode, translate, rotate, scale, size)
        return {"part": part, "size": size, "object": p.describe()[object]}


@tool(idempotent=True)
def part_change_type(object: ObjectIndex, part: PartIndex, type: PartType) -> dict[str, Any]:
    """Change what a part is: part, negative, modifier, support_blocker or support_enforcer."""
    s = session()
    with s.lock:
        p = s.current()
        editing.change_part_type(p, p.object(object), part, type)
        return p.describe()[object]


@tool(destructive=True)
def part_delete(object: ObjectIndex, part: PartIndex) -> dict[str, Any]:
    """Remove a part from an object. The parts after it move down in index."""
    s = session()
    with s.lock:
        p = s.current()
        return {"deleted": editing.delete_part(p, p.object(object), part), "object": p.describe()[object]}


@tool()
def part_boolean(
    object: ObjectIndex,
    operation: Literal["union", "difference", "intersection"],
    parts: list[int] | None = None,
) -> dict[str, Any]:
    """Turn parts of an object into one mesh: union fuses them, difference takes the others from the first,
    intersection keeps what they share. Default: its solid and negative parts. Needs closed meshes."""
    s = session()
    with s.lock:
        p = s.current()
        with p.atomic():
            return editing.boolean(p, p.object(object), operation, parts)


# ---------------------------------------------------------------------- filament slots
@tool(read_only=True)
def filament_list() -> dict[str, Any]:
    """Filament slots of the project (1-based): preset, material, colour, and the objects that use each."""
    s = session()
    with s.lock:
        p = s.current()
        kinds = p.settings.config.get("filament_type") or []
        rows = []
        for slot in range(1, p.settings.slots + 1):
            users = [
                o.index for o in p.objects()
                if slot in {filament_of(o.settings), *(
                    filament_of(q.settings) for q in p.parts(o) if q.settings.find("metadata[@key='extruder']") is not None
                )}
            ]  # fmt: skip
            rows.append(
                {
                    "slot": slot,
                    "preset": p.settings.preset_name("filament", slot),
                    "type": kinds[slot - 1] if slot <= len(kinds) else None,
                    "colour": p.settings.colour(slot),
                    "objects": users,
                }
            )
        return {"filaments": rows}


@tool()
def filament_add(colour: str, preset: str | None = None) -> dict[str, Any]:
    """Add a filament slot with a colour (#RRGGBB) and a filament preset (default: that of the last slot). Use it
    with object_set_filament. Which spool of the printer feeds a slot is chosen when the print is sent."""
    s = session()
    with s.lock:
        p = s.current()
        with p.atomic():
            slot = p.settings.add_slot(preset, colour)
            p.filament_added()
        return {"filament_slot": slot, "filament_slots": p.settings.slots}


@tool(idempotent=True)
def filament_set_colour(filament_slot: Slot, colour: str) -> dict[str, Any]:
    """Set the colour of a filament slot, #RRGGBB. It does not change the purge volumes
    (flush_volumes_matrix, a project setting)."""
    s = session()
    with s.lock:
        p = s.current()
        p.settings.set_colour(filament_slot, colour)
        p.touch()
        return {"filament_slot": filament_slot, "colour": p.settings.colour(filament_slot)}


@tool(destructive=True)
def filament_delete(filament_slot: Slot, merge_into: Slot | None = None) -> dict[str, Any]:
    """Remove a filament slot. What used it takes merge_into (default: the first other slot), numbered as
    before the call. The slots after it move down by one."""
    s = session()
    with s.lock:
        p = s.current()
        target = merge_into if merge_into is not None else (2 if filament_slot == 1 else 1)
        if target == filament_slot:
            raise ToolError("merge_into must be another slot.")
        with p.atomic():
            if p.settings.slots > 1:
                p.settings.check_slot(target)
            p.settings.remove_slot(filament_slot)
            p.filament_removed(filament_slot, target)
        return {
            "deleted": filament_slot,
            "merged_into": target - 1 if target > filament_slot else target,
            "filament_slots": p.settings.slots,
        }


# ---------------------------------------------------------------------- plates
@tool()
def plate_add(name: str = "") -> dict[str, Any]:
    """Add an empty plate after the others. Objects go there with object_transform (plate)."""
    s = session()
    with s.lock:
        p = s.current()
        with p.atomic():
            return {
                "plate": editing.add_plate(p, editing.check_name(name) if name else ""),
                "plates": len(p.plates),
            }


@tool()
def plate_duplicate(plate: PlateIndex) -> dict[str, Any]:
    """Add a plate with copies of a plate's objects at the same places, its settings and its layer G-code."""
    s = session()
    with s.lock:
        p = s.current()
        p.plate_shift(plate)
        with p.atomic():
            new = editing.duplicate_plate(p, plate)
        here = [o.index for o in p.objects() if any(i.plate == new for i in o.instances)]
        return {"plate": new, "plates": len(p.plates), "objects": here}


@tool(destructive=True)
def plate_delete(plate: PlateIndex, delete_objects: bool = False) -> dict[str, Any]:
    """Remove a plate. Refused while it holds objects, unless delete_objects. The plates after it move down by
    one."""
    s = session()
    with s.lock:
        p = s.current()
        with p.atomic():
            names = editing.delete_plate(p, plate, delete_objects)
        return {"deleted_objects": names, "plates": len(p.plates)}


@tool(idempotent=True)
def plate_rename(plate: PlateIndex, name: str) -> dict[str, Any]:
    """Name a plate; "" removes the name. Sliced files do not carry it: the slicer's command line crashes on
    named plates, so it is left out of what is sliced."""
    s = session()
    with s.lock:
        p = s.current()
        p.plate_shift(plate)
        editing.rename_plate(p, plate, name)
        return {"plate": plate, "name": name}


@tool(idempotent=True)
def plate_set_settings(plate: PlateIndex, values: dict[str, Any]) -> dict[str, Any]:
    """Settings for one plate over the global ones, null to remove: curr_bed_type ("Cool Plate", "High Temp Plate"
    or "Textured PEI Plate"), print_sequence ("by layer", "by object"), spiral_mode (true, false; several objects
    also need "by object") and first_layer_print_sequence (every filament slot once, e.g. [2, 1])."""
    s = session()
    with s.lock:
        p = s.current()
        editing.set_plate_settings(p, plate, values)
        return {"plate": plate, "settings": editing.plate_settings(p, plate)}


@tool()
def plate_set_custom_gcode(
    plate: PlateIndex = 0,
    add: list[LayerCode] | None = None,
    remove: list[LayerPlace] | None = None,
    clear: bool = False,
) -> dict[str, Any]:
    """Act at the start of a layer: pause (to insert a nut or change a spool by hand; its message stays in the project,
    the printer does not show it),
    custom G-code, or change_filament to another filament_slot from that layer up (only on a plate that prints
    with one filament). The layer is given by z in mm, its top, the nearest one being used, or by its 1-based
    number in an up-to-date slice. One entry per layer. Applies clear, remove, then add."""
    s = session()
    with s.lock:
        p = s.current()
        done = s.slices.get(plate)
        layers = None
        if done and done.revision == p.revision:
            if done.breakdown is None:
                done.breakdown = gcode.breakdown(done.gcode)
            layers = [row["z"] for row in done.breakdown["layers"]]
        editing.set_codes(p, plate, add, remove, clear, layers)
        reply = {"plate": plate, "layer_gcode": [c.describe() for c in p.extras.codes[plate]]}
        if any(c["type"] == "pause" and c.get("message") for c in reply["layer_gcode"]):
            reply["note"] = (
                "The pause message stays in the project. The slicer leaves it out of the G-code, so the printer "
                "will not show it."
            )
        return reply
