"""Read printer, process and filament presets from the local installation."""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ToolError
from .install import Install

KINDS = ("printer", "process", "filament")
FOLDERS = {"printer": "machine", "process": "process", "filament": "filament"}
ID_KEY = {
    "printer": "printer_settings_id",
    "process": "print_settings_id",
    "filament": "filament_settings_id",
}

# Bookkeeping of the preset file itself, never print settings.
META_KEYS = {
    "type", "name", "from", "inherits", "instantiation", "setting_id", "is_custom_defined", "version",
    "compatible_printers", "compatible_printers_condition", "compatible_prints", "compatible_prints_condition",
    "filament_id", "print_host", "print_host_webui", "printhost_apikey", "printhost_cafile",
    "printhost_password", "printhost_port", "printhost_user", *ID_KEY.values(),
}  # fmt: skip

# Some filament settings have copies per nozzle material. The slicer fills a missing copy from the plain
# setting, then slices with the copy for the printer's nozzle_type, so a change to the plain setting alone is
# silently ignored.
VARIANTS = {"hardened_steel": "_HS", "brass": "_BRASS"}


def variant_keys(key: str, available) -> list[str]:
    return [key + s for s in VARIANTS.values() if key + s in available]


def settle_variants(values: dict[str, Any], nozzle_type: Any) -> None:
    """Give every plain setting the value of the copy that counts for this nozzle, as the slicer does."""
    material = nozzle_type[0] if isinstance(nozzle_type, list) and nozzle_type else nozzle_type
    suffix = VARIANTS.get(material) if isinstance(material, str) else None
    for key in [k for k in values if suffix and k.endswith(suffix)]:
        plain = key.removesuffix(suffix)
        if plain in values:
            values[plain] = values[key]


@dataclass(frozen=True)
class Preset:
    kind: str
    name: str
    source: str  # "system" or "user"
    raw: dict[str, Any]


class PresetStore:
    def __init__(self, install: Install):
        self.install = install
        self.presets: dict[str, dict[str, Preset]] = {}
        self.key_kind: dict[str, str] = {}
        self.seen_values: dict[str, set[str]] = {}
        self.reload()

    def reload(self) -> None:
        self.presets = {k: {} for k in KINDS}
        # Later sources win: profiles bundled with the app, their downloaded updates, the user's own.
        self._load(self.install.profiles, "system")
        self._load(self.install.data_dir / "system", "system")
        folder = self.install.selection().get("user_folder", "default")
        self._load(self.install.data_dir / "user", "user", prefix=folder)
        self.key_kind, self.seen_values = {}, {}
        for kind in KINDS:
            for preset in self.presets[kind].values():
                for key, value in preset.raw.items():
                    if key in META_KEYS:
                        continue
                    if preset.source == "system":
                        self.key_kind.setdefault(key, kind)
                    values = value if isinstance(value, list) else [value]
                    self.seen_values.setdefault(key, set()).update(v for v in values if isinstance(v, str))

    def _load(self, root: Path, source: str, prefix: str = "*") -> None:
        for kind, folder in FOLDERS.items():
            for path in sorted(root.glob(f"{prefix}/{folder}/**/*.json")):
                try:
                    raw = json.loads(path.read_text("utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(raw, dict) or raw.get("type", folder) != folder:
                    continue
                name = raw.get("name") or path.stem
                self.presets[kind][name] = Preset(kind, name, source, raw)

    def get(self, kind: str, name: str, printer: str | None = None) -> Preset:
        if kind not in KINDS:
            raise ToolError(f"type must be one of {', '.join(KINDS)}")
        found = self.presets[kind].get(name)
        if not found:
            rows = [r["name"] for r in self.list(kind, None, "", None)]
            if printer in self.presets["printer"] and kind != "printer":
                rows = [n for n in rows if self.fits(kind, n, printer)]
                # "Anycubic PLA" for "Anycubic PLA @Anycubic Kobra X 0.4 nozzle", when only one fits the printer.
                short = [
                    n for n in rows if re.split(r"\s*[@＠]", n, maxsplit=1)[0].lower() == name.strip().lower()
                ]
                if len(short) == 1 and short[0] != name:
                    return self.presets[kind][short[0]]
            near = [n for n in rows if name.lower() in n.lower()][:8]
            near = near or difflib.get_close_matches(name, rows, 5, 0.5)
            hint = f" Similar: {'; '.join(near)}" if near else " See preset_list."
            raise ToolError(f"No {kind} preset named '{name}'.{hint}")
        return found

    def lineage(self, kind: str, name: str) -> list[Preset]:
        """The preset and its ancestors, nearest first."""
        chain = [self.get(kind, name)]
        while parent := chain[-1].raw.get("inherits"):
            if parent in {p.name for p in chain}:
                raise ToolError(f"Preset '{name}' inherits from itself.")
            if parent not in self.presets[kind]:
                raise ToolError(f"Preset '{name}' inherits from '{parent}', which is not installed.")
            chain.append(self.presets[kind][parent])
        return chain

    def resolve(self, kind: str, name: str) -> dict[str, Any]:
        """Print settings of a preset with its ancestors merged."""
        merged: dict[str, Any] = {}
        for preset in reversed(self.lineage(kind, name)):
            layer = {k: v for k, v in preset.raw.items() if k not in META_KEYS}
            if preset.source == "user":
                for key in list(layer):
                    for variant in variant_keys(key, merged):
                        layer.setdefault(variant, layer[key])
            merged.update(layer)
        for key in list(merged) if kind == "filament" else []:
            for variant in variant_keys(key, self.key_kind):
                merged.setdefault(variant, merged[key])
        return merged

    def system_parent(self, kind: str, name: str) -> str:
        """Name of the nearest system ancestor, or "" for a system preset."""
        chain = self.lineage(kind, name)
        if chain[0].source == "system":
            return ""
        return next((p.name for p in chain if p.source == "system"), "")

    def compatible_printers(self, kind: str, name: str) -> list[str]:
        for preset in self.lineage(kind, name):
            if preset.raw.get("compatible_printers"):
                return list(preset.raw["compatible_printers"])
        return []

    def fits(self, kind: str, name: str, printer: str) -> bool:
        allowed = self.compatible_printers(kind, name)
        return not allowed or any(p.name in allowed for p in self.lineage("printer", printer))

    def defaults(self, printer: str) -> tuple[str, str]:
        """The process and filament a printer preset names as its defaults."""
        process = filament = ""
        for preset in self.lineage("printer", printer):
            process = process or preset.raw.get("default_print_profile", "")
            names = preset.raw.get("default_filament_profile") or [""]
            filament = filament or (names[0] if isinstance(names, list) else names)
        if not process or not filament:
            raise ToolError(
                f"Printer '{printer}' names no default process or filament; pass them explicitly."
            )
        return process, filament

    def list(self, kind: str, printer: str | None, query: str, source: str | None) -> list[dict[str, Any]]:
        if kind not in KINDS:
            raise ToolError(f"type must be one of {', '.join(KINDS)}")
        rows = []
        for name, preset in sorted(self.presets[kind].items()):
            if preset.source == "system" and preset.raw.get("instantiation") == "false":
                continue
            if query.lower() not in name.lower() or (source and preset.source != source):
                continue
            row: dict[str, Any] = {"name": name, "source": preset.source}
            if preset.raw.get("inherits"):
                row["inherits"] = preset.raw["inherits"]
            try:
                if kind != "printer" and printer and not self.fits(kind, name, printer):
                    continue
                if kind == "filament":
                    row["filament_type"] = (self.resolve(kind, name).get("filament_type") or [None])[0]
            except ToolError as exc:
                row["problem"] = str(exc)
            rows.append(row)
        return rows
