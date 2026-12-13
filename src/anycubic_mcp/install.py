"""Where the slicer, its system profiles and the user's presets live. Everything here is read-only."""

from __future__ import annotations

import json
import os
import plistlib
import sys
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from .errors import ToolError


@dataclass(frozen=True)
class Install:
    binary: Path
    profiles: Path
    data_dir: Path

    @classmethod
    def locate(cls) -> Install:
        if sys.platform == "darwin":
            binary = Path("/Applications/AnycubicSlicerNext.app/Contents/MacOS/AnycubicSlicerNext")
            data = Path.home() / "Library/Application Support/AnycubicSlicerNext"
        else:
            programs = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
            binary = programs / "AnycubicSlicerNext/AnycubicSlicerNext.exe"
            data = Path(os.environ.get("APPDATA", str(Path.home()))) / "AnycubicSlicerNext"
        binary = Path(os.environ.get("ANYCUBIC_SLICER_BIN", binary)).expanduser()
        data = Path(os.environ.get("ANYCUBIC_SLICER_DATA", data)).expanduser()
        resources = (
            binary.parent.parent / "Resources" if sys.platform == "darwin" else binary.parent / "resources"
        )
        return cls(binary, resources / "profiles", data)

    def require_binary(self) -> Path:
        if not self.binary.is_file():
            raise ToolError(
                f"Anycubic Slicer Next was not found at {self.binary}. Install it or set ANYCUBIC_SLICER_BIN."
            )
        return self.binary

    @cached_property
    def version(self) -> str | None:
        """The slicer's version where it can be read without starting it."""
        if sys.platform == "win32":
            return _file_version(self.binary)
        try:
            info = plistlib.loads((self.binary.parent.parent / "Info.plist").read_bytes())
            return info.get("CFBundleShortVersionString")
        except (OSError, ValueError, plistlib.InvalidFileException):
            return None

    def selection(self) -> dict[str, str]:
        """The app's selected printer and active user preset folder. The file also holds account secrets,
        so nothing else from it is ever returned."""
        try:
            text = (self.data_dir / "AnycubicSlicerNext.conf").read_text("utf-8")
            conf, _ = json.JSONDecoder().raw_decode(text.lstrip())  # on Windows a checksum line follows
        except (OSError, ValueError):
            return {}
        folder = str((conf.get("app") or {}).get("preset_folder") or "default")
        printer = str((conf.get("presets") or {}).get("machine") or "")
        return {"user_folder": folder, "printer": printer}


def _file_version(program: Path) -> str | None:
    """The version text of a Windows program. The one kept as numbers says 2.0.0.0 for every 2.0 release."""
    import win32api

    try:
        language, page = win32api.GetFileVersionInfo(str(program), r"\VarFileInfo\Translation")[0]
        name = rf"\StringFileInfo\{language:04x}{page:04x}\FileVersion"
        return win32api.GetFileVersionInfo(str(program), name) or None
    except win32api.error:
        return None
