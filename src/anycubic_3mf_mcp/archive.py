"""Rewrite a ZIP while copying untouched members without recompressing them.

A project can hold hundreds of megabytes of mesh XML; only a few kilobytes of it change per edit."""

from __future__ import annotations

import copy
import os
import shutil
import struct
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path

_LOCAL_HEADER = struct.Struct("<4s5H3L2H")


def rewrite(
    source: Path, target: Path, replace: dict[str, bytes], remove: Callable[[str], bool] = lambda n: False
) -> None:
    """Write `source` to `target` with members replaced or added, and those `remove` accepts left out.
    The target appears only once complete."""
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-", suffix=".3mf")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with (
            zipfile.ZipFile(source) as zin,
            open(source, "rb") as raw,
            zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout,
        ):
            for info in zin.infolist():
                if info.filename not in replace and not remove(info.filename):
                    _copy_member(raw, info, zout)
            for name, data in replace.items():
                zout.writestr(name, data)
        tmp.chmod(0o644)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _copy_member(raw, info: zipfile.ZipInfo, zout: zipfile.ZipFile) -> None:
    raw.seek(info.header_offset)
    header = _LOCAL_HEADER.unpack(raw.read(_LOCAL_HEADER.size))
    if header[0] != b"PK\x03\x04":
        raise zipfile.BadZipFile(f"bad local header for {info.filename}")
    raw.seek(header[9] + header[10], os.SEEK_CUR)
    new = copy.copy(info)
    new.extra = b""
    new.flag_bits &= ~0x08  # sizes go in the header, so there is no trailing data descriptor
    out = zout.fp
    new.header_offset = out.tell()
    out.write(new.FileHeader())
    remaining = info.compress_size
    while remaining:
        chunk = raw.read(min(remaining, 1 << 20))
        if not chunk:
            raise zipfile.BadZipFile(f"{info.filename} is truncated")
        out.write(chunk)
        remaining -= len(chunk)
    zout.filelist.append(new)
    zout.NameToInfo[new.filename] = new
    zout.start_dir = out.tell()
    zout._didModify = True


def copy_out(source: Path, target: Path) -> None:
    """Copy a finished file so that the target appears only once complete."""
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        shutil.copyfile(source, tmp)
        tmp.chmod(0o644)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
