"""What a project keeps in files of their own: height ranges, variable layer heights, brim ears and G-code
tied to a layer.

These files name an object by its place in the list (from 1), so they are held here by object id and numbered
again on every write. Otherwise deleting an object would hand its height ranges to the next one."""

from __future__ import annotations

import copy
import zipfile
from dataclasses import dataclass, field
from typing import Any

from lxml import etree

RANGES = "Metadata/layer_config_ranges.xml"
PROFILES = "Metadata/layer_heights_profile.txt"
EARS = "Metadata/brim_ear_points.txt"
LAYER_GCODE = "Metadata/custom_gcode_per_layer.xml"
_EARS_HEAD = "brim_points_format_version=0"
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True)
CODES = {"1": "pause", "2": "change_filament", "3": "template", "4": "custom", "0": "colour"}


@dataclass
class Range:
    min_z: float
    max_z: float
    options: dict[str, str]


@dataclass
class Code:
    z: float
    type: str
    filament: int = 1
    colour: str = ""
    text: str = ""  # the G-code of a custom one, the message of a pause

    def describe(self) -> dict[str, Any]:
        row: dict[str, Any] = {"z": self.z, "type": self.type}
        if self.type == "change_filament":
            row["filament"] = self.filament
        if self.text:
            row["gcode" if self.type == "custom" else "message"] = self.text
        return row


@dataclass
class Extras:
    ranges: dict[str, list[Range]] = field(default_factory=dict)
    profiles: dict[str, list[float]] = field(default_factory=dict)  # z, height, z, height, ...
    ears: dict[str, list[list[float]]] = field(default_factory=dict)  # x, y, z, radius in object coordinates
    codes: list[list[Code]] = field(default_factory=list)  # by plate

    NAMES = frozenset({RANGES, PROFILES, EARS, LAYER_GCODE})

    @classmethod
    def read(cls, z: zipfile.ZipFile, ids: list[str], plates: int) -> Extras:
        names = set(z.namelist())
        new = cls(codes=[[] for _ in range(plates)])

        def owner(number: str | None) -> str | None:
            place = int(number or 0)
            return ids[place - 1] if 1 <= place <= len(ids) else None

        if RANGES in names:
            for entry in etree.fromstring(z.read(RANGES), _PARSER).findall("object"):
                if oid := owner(entry.get("id")):
                    new.ranges[oid] = [
                        Range(
                            float(r.get("min_z")),
                            float(r.get("max_z")),
                            {o.get("opt_key"): o.text or "" for o in r.findall("option")},
                        )
                        for r in entry.findall("range")
                    ]
        for name, store, split in ((PROFILES, new.profiles, ";"), (EARS, new.ears, None)):
            if name not in names:
                continue
            for line in z.read(name).decode("utf-8", "replace").splitlines():
                head, bar, body = line.partition("|")
                if bar and head.startswith("object_id=") and (oid := owner(head[10:])):
                    numbers = [float(v) for v in body.split(split) if v.strip()]
                    store[oid] = (
                        numbers if split else [numbers[i : i + 4] for i in range(0, len(numbers) - 3, 4)]
                    )
        if LAYER_GCODE in names:
            for entry in etree.fromstring(z.read(LAYER_GCODE), _PARSER).iter("plate"):
                info = entry.find("plate_info")
                number = int(info.get("id")) if info is not None else 1
                if 1 <= number <= plates:
                    new.codes[number - 1] = [
                        Code(
                            float(c.get("top_z")),
                            CODES.get(c.get("type"), "custom"),
                            int(c.get("extruder") or 1),
                            c.get("color") or "",
                            c.get("extra") or "",
                        )
                        for c in entry.findall("layer")
                    ]
        return new

    def files(self, ids: list[str], plates: int) -> dict[str, bytes]:
        out = {}
        dump = {"xml_declaration": True, "encoding": "UTF-8", "pretty_print": True}
        place = {oid: str(n + 1) for n, oid in enumerate(ids)}
        ranges = [(place[o], r) for o, r in self.ranges.items() if o in place and r]
        if ranges:
            root = etree.Element("objects")
            for number, rows in sorted(ranges, key=lambda p: int(p[0])):
                entry = etree.SubElement(root, "object", id=number)
                for row in rows:
                    node = etree.SubElement(entry, "range", min_z=f"{row.min_z:g}", max_z=f"{row.max_z:g}")
                    for key, value in row.options.items():
                        etree.SubElement(node, "option", opt_key=key).text = value
            out[RANGES] = etree.tostring(root, **dump)
        lines = [
            f"object_id={place[o]}|" + ";".join(f"{v:.6f}" for v in p)
            for o, p in self.profiles.items()
            if o in place and p
        ]
        if lines:
            out[PROFILES] = ("\n".join(lines) + "\n").encode()
        lines = [
            f"object_id={place[o]}|" + " ".join(f"{v:.6f}" for point in e for v in point)
            for o, e in self.ears.items()
            if o in place and e
        ]
        if lines:
            out[EARS] = ("\n".join([_EARS_HEAD, *lines]) + "\n").encode()
        if any(self.codes[:plates]):
            root = etree.Element("custom_gcodes_per_layer")
            numbers = {name: number for number, name in CODES.items()}
            for number, codes in enumerate(self.codes[:plates]):
                if not codes:
                    continue
                entry = etree.SubElement(root, "plate")
                etree.SubElement(entry, "plate_info", id=str(number + 1))
                for code in sorted(codes, key=lambda c: c.z):
                    gcode = {"custom": code.text, "pause": "M600", "change_filament": "tool_change"}
                    etree.SubElement(
                        entry,
                        "layer",
                        top_z=f"{code.z:g}",
                        type=numbers[code.type],
                        extruder=str(code.filament),
                        color=code.colour,
                        extra=code.text,
                        gcode=gcode.get(code.type, ""),
                    )
                changes = any(c.type == "change_filament" for c in codes)
                etree.SubElement(entry, "mode", value="MultiAsSingle" if changes else "SingleExtruder")
            out[LAYER_GCODE] = etree.tostring(root, **dump)
        return out

    def copy_object(self, old: str, new: str, source: Extras | None = None) -> None:
        source = source or self
        for mine, theirs in (
            (self.ranges, source.ranges),
            (self.profiles, source.profiles),
            (self.ears, source.ears),
        ):
            if old in theirs:
                mine[new] = copy.deepcopy(theirs[old])

    def drop_object(self, oid: str) -> None:
        for store in (self.ranges, self.profiles, self.ears):
            store.pop(oid, None)

    def describe(self, oid: str) -> dict[str, Any]:
        row: dict[str, Any] = {}
        if self.ranges.get(oid):
            row["height_ranges"] = [
                {"min_z": r.min_z, "max_z": r.max_z, "settings": r.options} for r in self.ranges[oid]
            ]
        if profile := self.profiles.get(oid):
            heights = profile[1::2]
            row["layer_height_profile"] = {
                "points": len(heights),
                "min_height": round(min(heights), 3),
                "max_height": round(max(heights), 3),
            }
        if self.ears.get(oid):
            row["brim_ears"] = len(self.ears[oid])
        return row
