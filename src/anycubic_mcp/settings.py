"""Read and change a project's printer, process and filament settings."""

from __future__ import annotations

import difflib
import json
import re
from pathlib import Path
from typing import Any

from .errors import ToolError
from .presets import ID_KEY, KINDS, META_KEYS, PresetStore, settle_variants, variant_keys

# Words the slicer accepts per setting, measured by scripts/measure_values.py on one version of it.
_MEASURED = json.loads((Path(__file__).parent / "values.json").read_text("utf-8"))
_LAYER_HEIGHTS = ("layer_height", "initial_layer_print_height")
_NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)%?")
CHANGES = "different_settings_to_system"
INHERITS = "inherits_group"


def to_text(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float, str)):
        return str(value)
    raise ToolError(f"{value!r} is not a setting value; use a string, number or boolean.")


def same(a: Any, b: Any) -> bool:
    """Whether two values in the slicer's text format mean the same ("0.20" and "0.2", "a,b" and ["a", "b"])."""
    left, right = (
        v if isinstance(v, list) else re.split(r"[,;]", v) if isinstance(v, str) else [str(v)] for v in (a, b)
    )
    if len(left) != len(right):
        return False
    for x, y in zip(left, right, strict=True):
        x, y = (s.strip().strip('"') for s in (x, y))
        if x == y:
            continue
        if not (_NUMBER.fullmatch(x) and _NUMBER.fullmatch(y)) or x.endswith("%") != y.endswith("%"):
            return False
        if abs(float(x.rstrip("%")) - float(y.rstrip("%"))) > 1e-6:
            return False
    return True


class Settings:
    def __init__(self, config: dict[str, Any], store: PresetStore):
        self.config = config
        self.store = store
        self.touched: set[str] = set()  # keys given a value by hand, to check against the G-code

    # ------------------------------------------------------------------ reading
    @property
    def slots(self) -> int:
        return len(self.config.get("filament_settings_id") or [""])

    def preset_name(self, kind: str, slot: int = 1) -> str:
        value = self.config.get(ID_KEY[kind], "")
        return (value[slot - 1] if slot <= len(value) else "") if isinstance(value, list) else value

    def kind_of(self, key: str) -> str | None:
        if key in META_KEYS or key in (CHANGES, INHERITS):
            return None
        if key in self.store.key_kind:
            return self.store.key_kind[key]
        return "project" if key in self.config else None

    def check_slot(self, slot: int) -> None:
        if not 1 <= slot <= self.slots:
            raise ToolError(f"There is no filament slot {slot}; the project has {self.slots} (1-based).")

    def preset_values(self, kind: str, slot: int = 1) -> dict[str, Any]:
        """Settings of the preset the project names, or {} when it is not installed."""
        return self._resolved(kind, self.preset_name(kind, slot))

    def _resolved(self, kind: str, name: str) -> dict[str, Any]:
        try:
            values = self.store.resolve(kind, name)
        except ToolError:
            return {}
        if kind == "filament":
            settle_variants(values, self.config.get("nozzle_type"))
        return values

    def _slot_value(self, key: str, slot: int) -> Any:
        value = self.config[key]
        if self.kind_of(key) == "filament" and isinstance(value, list) and len(value) == self.slots:
            return value[slot - 1]
        return value

    def _preset_value(self, kind: str, key: str, values: dict[str, Any]) -> Any:
        value = values.get(key)
        if kind == "filament" and isinstance(value, list) and len(self._as_list(key)) == self.slots:
            return value[0] if value else ""
        return value

    def _as_list(self, key: str) -> list:
        value = self.config[key]
        return value if isinstance(value, list) else []

    def read(self, keys: list[str], slot: int = 1) -> dict[str, Any]:
        self.check_slot(slot)
        presets = {k: self.preset_values(k, slot) for k in KINDS}
        changed = {k: set(self.modified(k, slot)) for k in KINDS}
        items, unknown = [], {}
        for key in keys:
            kind = self.kind_of(key)
            if key not in self.config or kind is None:
                unknown[key] = self.similar(key)
                continue
            item = {"key": key, "type": kind, "value": self._slot_value(key, slot)}
            if accepted := self.accepts(key):
                item["accepts"] = accepted
            # The slicer writes some values in other words than the preset does, so only what is listed as
            # changed counts as different.
            if kind in presets and key in presets[kind] and key in changed[kind]:
                base = self._preset_value(kind, key, presets[kind])
                if not same(base, item["value"]):
                    item["preset_value"] = base
            items.append(item)
        return {"items": items, **({"unknown_keys": unknown} if unknown else {})}

    def similar(self, key: str) -> list[str]:
        names = [k for k in self.config if self.kind_of(k)]
        return difflib.get_close_matches(key, names, 5, 0.6) or [k for k in names if key in k][:5]

    def keys(self, kind: str) -> list[str]:
        if kind not in (*KINDS, "project"):
            raise ToolError(f"type must be one of {', '.join((*KINDS, 'project'))}")
        return sorted(k for k in self.config if self.kind_of(k) == kind)

    # ------------------------------------------------------------------ writing
    def check(self, key: str, value: Any) -> str:
        """The value as the slicer writes it. Refuses what would crash the slicer or run a program."""
        text = to_text(value)
        if key == "post_process":
            raise ToolError("post_process runs programs on this computer, so it cannot be set here.")
        if "gcode" not in key and re.search(r"[\x00-\x1f\x7f]", text):
            raise ToolError(f"The value of '{key}' holds line breaks or control characters.")
        if accepted := self.accepts(key):
            table = _MEASURED["settings"][key]
            if text in accepted or text == "nil":
                return text
            if text in table.get("aliases", {}):
                return table["aliases"][text]
            raise ToolError(f"'{key}' does not take '{text}'. It takes: {', '.join(accepted)}.")
        if key in _LAYER_HEIGHTS and _NUMBER.fullmatch(text):
            nozzle = float(
                (self._as_list("nozzle_diameter") if "nozzle_diameter" in self.config else [0.4])[0]
            )
            if not 0 < float(text.rstrip("%")) <= nozzle:
                raise ToolError(f"'{key}' must be above 0 and at most the nozzle diameter, {nozzle:g} mm.")
        known = [v for v in self.store.seen_values.get(key, ()) if v]
        if not known:
            current = self.config.get(key)
            known = [v for v in (current if isinstance(current, list) else [current]) if v]
        if known and all(_NUMBER.fullmatch(str(v)) for v in known) and not _NUMBER.fullmatch(text):
            raise ToolError(f"'{key}' takes a number or percentage, not '{text}'.")
        return text

    def accepts(self, key: str) -> list[str] | None:
        """The words a setting takes, when they are known for the installed slicer."""
        version = self.store.install.version or self.config.get("app_version")
        if version not in _MEASURED["slicer"] or key not in _MEASURED["settings"]:
            return None
        return _MEASURED["settings"][key]["values"]

    def notes(self, key: str, value: Any) -> list[str]:
        """Doubts worth telling about a value that was accepted."""
        if self.accepts(key):
            return []
        known = {v for v in self.store.seen_values.get(key, ()) if v}
        if not known or len(known) > 40 or any(_NUMBER.fullmatch(v) for v in known):
            return []
        strange = [v for v in (value if isinstance(value, list) else [value]) if v and v not in known]
        return [
            f"{key}: no installed preset uses '{v}' (seen: {', '.join(sorted(known))}). The slicer silently "
            "falls back to its default for a value it does not know; plate_slice reports that in not_applied."
            for v in strange
        ]

    def write(self, values: dict[str, Any], kind: str | None, slot: int = 1) -> dict[str, Any]:
        """Change global settings. All values are checked before any is applied."""
        self.check_slot(slot)
        if not values:
            raise ToolError("values is empty.")
        plan: dict[str, Any] = {}
        presets: dict[str, dict[str, Any]] = {}
        for key, value in values.items():
            actual = self.kind_of(key)
            if actual is None or key not in self.config:
                near = self.similar(key)
                raise ToolError(
                    f"Unknown setting '{key}'." + (f" Similar: {', '.join(near)}" if near else "")
                )
            if kind and actual != kind:
                raise ToolError(f"'{key}' is a {actual} setting, not a {kind} one.")
            targets = [key]
            if actual == "filament":  # the copies follow, unless the caller sets them too
                targets += [k for k in variant_keys(key, self.config) if k not in values]
            if value is None and actual in KINDS:
                presets.setdefault(actual, self.preset_values(actual, slot))
            for target in targets:
                new = value
                if new is None:
                    if target not in presets.get(actual, {}):
                        raise ToolError(f"'{key}' has no preset value to go back to; give a value.")
                    new = self._preset_value(actual, target, presets[actual])
                plan[target] = self._merged(target, actual, new, slot)
        changed = {}
        for key, value in plan.items():
            if self.config[key] != value:
                changed[key] = value
                self.config[key] = value
        for key, value in values.items():
            (self.touched.discard if value is None else self.touched.add)(key)
        self._record_changes(changed)
        notes = [n for key in values for n in self.notes(key, plan[key])]
        for key in values:  # the first layer has temperatures of its own
            twin = f"{key}_initial_layer"
            if "temp" in key and twin in self.config and twin not in values:
                notes.append(
                    f"The first layer keeps {self._slot_value(twin, slot)}: it has its own setting, {twin}."
                )
        return {"applied": sorted(values), "changed": changed, **({"notes": notes} if notes else {})}

    def _merged(self, key: str, kind: str, value: Any, slot: int) -> Any:
        current = self.config[key]
        if not isinstance(current, list):
            if isinstance(value, (list, dict)):
                raise ToolError(f"'{key}' takes one value, not a list.")
            return self.check(key, value)
        if isinstance(value, list):
            if len(value) != len(current) and current and key not in ("printable_area", "bed_exclude_area"):
                raise ToolError(f"'{key}' has {len(current)} entries; give all of them, or one value.")
            return [self.check(key, v) for v in value]
        if isinstance(value, dict):
            index = value.get("index")
            if set(value) != {"index", "value"} or not isinstance(index, int):
                raise ToolError(f"'{key}': use {{index, value}} for one entry.")
            if not 0 <= index < len(current):
                raise ToolError(f"'{key}' has {len(current)} entries; there is no {index} (0-based).")
            return [self.check(key, value["value"]) if i == index else v for i, v in enumerate(current)]
        text = self.check(key, value)
        per_slot = kind == "filament" or key == "filament_colour"
        if per_slot and len(current) == self.slots:
            return [text if i == slot - 1 else v for i, v in enumerate(current)]
        return [text] * max(1, len(current))

    def _group(self, key: str) -> list[str]:
        """A per-preset list of the project: process, then each filament, then printer."""
        entry = list(self.config.get(key) or [])
        size = self.slots + 2
        return (entry + [""] * size)[:size]

    def _record_changes(self, keys) -> None:
        """Keep the list that tells the app which settings differ from the system presets; without it the
        app shows the preset's own value when the project is opened."""
        changes = [{k for k in part.split(";") if k} for part in self._group(CHANGES)]
        places = {"process": [(0, 1)], "printer": [(self.slots + 1, 1)]}
        places["filament"] = [(s, s) for s in range(1, self.slots + 1)]
        bases: dict[tuple[str, int], dict[str, Any]] = {}
        for key in keys:
            kind = self.kind_of(key)
            for index, slot in places.get(kind, []):
                if (kind, slot) not in bases:
                    bases[kind, slot] = self._system_values(kind, slot)
                base = bases[kind, slot]
                if key in base and same(self._preset_value(kind, key, base), self._slot_value(key, slot)):
                    changes[index].discard(key)
                else:
                    changes[index].add(key)
        self.config[CHANGES] = [";".join(sorted(c)) for c in changes]

    def _system_values(self, kind: str, slot: int) -> dict[str, Any]:
        name = self.preset_name(kind, slot)
        try:
            return self._resolved(kind, self.store.system_parent(kind, name) or name)
        except ToolError:
            return {}

    def modified(self, kind: str, slot: int = 1) -> list[str]:
        """Settings that differ from the preset the project names."""
        base = self.preset_values(kind, slot)
        index = {"process": 0, "printer": self.slots + 1}.get(kind, slot)
        listed = [k for k in self._group(CHANGES)[index].split(";") if k in self.config]
        return [
            k for k in listed
            if k not in base or not same(self._preset_value(kind, k, base), self._slot_value(k, slot))
        ]  # fmt: skip

    # ------------------------------------------------------------------ filament slots
    @staticmethod
    def names_filament(key: str) -> bool:
        """Whether a setting holds a filament slot: wall_filament, support_filament, top_surface_filament_id..."""
        return bool(re.fullmatch(r"(?!filament).*_filament(_id)?", key))

    def colour(self, slot: int) -> str:
        colours = self._as_list("filament_colour") if "filament_colour" in self.config else []
        return colours[slot - 1] if slot <= len(colours) else ""

    def set_colour(self, slot: int, colour: str) -> None:
        self.check_slot(slot)
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", colour):
            raise ToolError("colour must be #RRGGBB.")
        colours = [self.colour(s) for s in range(1, self.slots + 1)]
        colours[slot - 1] = colour.upper()
        self.config["filament_colour"] = colours
        for key in ("filament_multi_colour", "filament_colour_info"):
            if len(self._as_list(key) if key in self.config else []) == self.slots:
                self.config[key][slot - 1] = colour.upper()

    def _slot_keys(self) -> list[str]:
        """Lists with an entry per filament slot."""
        return [
            key for key, value in self.config.items()
            if isinstance(value, list) and len(value) == self.slots
            and (self.kind_of(key) == "filament" or key.startswith("filament_"))
        ]  # fmt: skip

    def _flushing(self, keep: list[int | None]) -> None:
        """Rebuild the purge volumes for these slots (0-based, None for a new one)."""
        matrix = self.config.get("flush_volumes_matrix")
        if not isinstance(matrix, list):
            return
        width = round(len(matrix) ** 0.5)
        if width * width != len(matrix):
            return  # several nozzles, each with its own table

        def volume(a: int | None, b: int | None, same_slot: bool) -> str:
            if same_slot:
                return "0"
            known = a is not None and b is not None and max(a, b) < width
            return matrix[a * width + b] if known else "280"

        self.config["flush_volumes_matrix"] = [
            volume(a, b, i == j) for i, a in enumerate(keep) for j, b in enumerate(keep)
        ]
        if isinstance(self.config.get("flush_volumes_vector"), list):
            self.config["flush_volumes_vector"] = ["140"] * (2 * len(keep))

    def add_slot(self, preset: str | None, colour: str) -> int:
        slots = self.slots
        if slots >= 16:
            raise ToolError("The project has 16 filament slots, the most this server makes.")
        changes, parents = self._group(CHANGES), self._group(INHERITS)
        for key in [k for k in self._slot_keys() if k != "filament_settings_id"]:
            self.config[key] = [*self.config[key], self.config[key][-1]]
        self.config["filament_settings_id"] = [
            *self.config["filament_settings_id"],
            self.config["filament_settings_id"][-1],
        ]
        for key, entry in ((CHANGES, changes), (INHERITS, parents)):
            if key in self.config:
                self.config[key] = [*entry[: slots + 1], entry[slots], entry[slots + 1]]
        self._flushing([*range(slots), None])
        if preset:
            self.select("filament", preset, slots + 1, "discard")
        self.set_colour(slots + 1, colour)
        return slots + 1

    def remove_slot(self, slot: int) -> None:
        self.check_slot(slot)
        slots = self.slots
        if slots == 1:
            raise ToolError("That is the only filament slot.")
        changes, parents = self._group(CHANGES), self._group(INHERITS)
        for key in self._slot_keys():
            self.config[key] = [v for i, v in enumerate(self.config[key]) if i != slot - 1]
        for key, entry in ((CHANGES, changes), (INHERITS, parents)):
            if key in self.config:
                self.config[key] = [v for i, v in enumerate(entry) if i != slot]
        self._flushing([i for i in range(slots) if i != slot - 1])

    def select(self, kind: str, name: str, slot: int = 1, changes: str | None = None) -> dict[str, Any]:
        """Switch to a preset. A printer also brings its default process and filament where the current
        ones do not fit it."""
        self.check_slot(slot)
        if changes not in (None, "transfer", "discard"):
            raise ToolError('preset_changes must be "transfer" or "discard"')
        name = self.store.get(kind, name, self.preset_name("printer")).name
        printer = name if kind == "printer" else self.preset_name("printer")
        known = kind != "printer" and printer in self.store.presets["printer"]
        if known and not self.store.fits(kind, name, printer):
            raise ToolError(f"{kind} preset '{name}' does not fit printer '{printer}'. See preset_list.")
        plan = [(kind, name, slot)]
        if kind == "printer":
            process, filament = None, None
            current = [("process", self.preset_name("process"), 1)]
            current += [("filament", self.preset_name("filament", s), s) for s in range(1, self.slots + 1)]
            for other, used, s in current:
                if used in self.store.presets[other] and self.store.fits(other, used, name):
                    continue
                if process is None:
                    process, filament = self.store.defaults(name)
                plan.append((other, process if other == "process" else filament, s))
        resolved = [(k, n, s, self.store.resolve(k, n), self.modified(k, s)) for k, n, s in plan]
        pending = {k: m for k, _, _, _, m in resolved if m}
        if pending and changes is None:
            listing = "; ".join(f"{k}: {', '.join(m)}" for k, m in pending.items())
            raise ToolError(
                f"These settings differ from the current preset: {listing}. Call again with preset_changes "
                '"transfer" to keep them or "discard" to drop them.'
            )
        for k, n, s, values, modified in resolved:
            self._apply(k, n, s, values, set(modified) if changes == "transfer" else set())
        return {
            "selected": {
                "printer": self.preset_name("printer"),
                "process": self.preset_name("process"),
                "filament": [self.preset_name("filament", s) for s in range(1, self.slots + 1)],
            },
            **({("kept" if changes == "transfer" else "discarded"): pending} if pending else {}),
        }

    def _apply(self, kind: str, name: str, slot: int, values: dict[str, Any], keep: set[str]) -> None:
        for key, value in values.items():
            if key not in self.config or key in keep or key == "post_process":
                continue
            if kind == "filament" and len(self._as_list(key)) == self.slots and isinstance(value, list):
                entry = list(self.config[key])
                entry[slot - 1] = value[0] if value else ""
                value = entry
            self.config[key] = value
            self.touched.discard(key)
        settle_variants(self.config, self.config.get("nozzle_type"))
        index = {"process": 0, "printer": self.slots + 1}.get(kind, slot)
        if kind == "filament":
            self.config[ID_KEY[kind]][slot - 1] = name
        else:
            self.config[ID_KEY[kind]] = name
        if kind == "process":
            self.config["print_compatible_printers"] = self.store.compatible_printers(kind, name)
        parents = self._group(INHERITS)
        parents[index] = self.store.system_parent(kind, name)
        if any(parents) or INHERITS in self.config:
            self.config[INHERITS] = parents
        listed = self._group(CHANGES)
        listed[index] = ""
        self.config[CHANGES] = listed
        own: set[str] = set()
        for preset in self.store.lineage(kind, name):
            if preset.source == "user":
                own |= {k for k in preset.raw if k in self.config and k not in META_KEYS}
        self._record_changes(own | keep)
