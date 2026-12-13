"""Run Anycubic Slicer Next's command line."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from lxml import etree

from .errors import ToolError
from .install import Install
from .jobs import Cancelled, Job
from .presets import ID_KEY, PresetStore

# The app installs its own crash handler, so a crash shows up either as a signal or as 128 + signal.
# Its ordinary errors are small negative codes, seen as 156 to 255.
_CRASH_CODES = range(129, 144)
# Windows hands those small codes on as 32 bits without a sign, -50 as 4294967246.
_NEGATIVE = 0xFFFFFF00
_NOISE = ("[trace]", "calc_exclude_triangles", "run found error")


class NoReason(ToolError):
    """The slicer gave up on a plate and did not say why."""


def crashed(code: int) -> bool:
    return code < 0 or code in _CRASH_CODES or code > 255


def explain(log: str) -> str:
    """The lines of a slicer log worth showing."""
    lines = []
    for line in log.splitlines():
        text = re.sub(r"^(\[[^\]]*\]\s*)+", "", line).strip()
        text = re.sub(r"^plate \d+'s got error( when validate)?: ", "", text)
        if text and text not in lines and not any(n in line for n in _NOISE):
            lines.append(text)
    # Settings the slicer cannot take are listed as "key: reason", before or after a line that says so.
    faults = [t for t in lines if re.match(r"[a-z][a-z0-9_]+: ", t)]
    if faults and any(t.startswith("Param values in 3mf/config error") for t in lines):
        return " | ".join(faults[:4])[:800]
    errors = [t for t in lines if re.search(r"error|fail|exceed|cannot|unable|invalid", t, re.IGNORECASE)]
    return " | ".join((errors or lines)[-4:])[:800] or "no message"


class Slicer:
    def __init__(self, install: Install, store: PresetStore, concurrency: int = 2):
        self.install = install
        self.store = store
        self._slots = threading.BoundedSemaphore(concurrency)

    def run(self, args: list[str], job: Job, timeout: float = 3600) -> int:
        """Run the slicer, once more if it crashes. Returns how many crashes were retried."""
        binary = self.install.require_binary()
        while not self._slots.acquire(timeout=0.2):
            if job.cancel.is_set():
                raise Cancelled
        try:
            for attempt in (0, 1):
                # A fresh data folder per run keeps the app's real configuration out of reach.
                with tempfile.TemporaryDirectory(prefix="acnext-") as scratch:
                    code, log = self._once([str(binary), "--debug", "1", *args], Path(scratch), job, timeout)
                if code == 0:
                    return attempt
                if not crashed(code):
                    if re.search(r"error for partplate \d+\. Errors\s*$", log, re.MULTILINE):
                        raise NoReason(f"The slicer stopped (code {code}) without giving a reason.")
                    raise ToolError(f"The slicer refused (code {code}): {explain(log)}")
            raise ToolError(
                f"The slicer crashed twice (code {code}). Known triggers: tree supports (it can pass on "
                f"another try) and setting values it cannot read. Last messages: {explain(log)}"
            )
        finally:
            self._slots.release()

    def _once(self, command: list[str], scratch: Path, job: Job, timeout: float) -> tuple[int, str]:
        data, log = scratch / "data", scratch / "log.txt"
        data.mkdir()
        env = None
        if sys.platform == "win32":  # it leaves copies of the model there when it crashes or is stopped
            env = os.environ | {"TEMP": str(scratch), "TMP": str(scratch)}
        with open(log, "wb") as out:
            process = subprocess.Popen(
                [command[0], "--datadir", str(data), *command[1:]],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=out,
                cwd=scratch,
                env=env,
                start_new_session=True,
            )
            group = _group(process) if sys.platform == "win32" else None
            deadline = time.monotonic() + timeout
            try:
                while process.poll() is None:
                    if job.cancel.wait(0.1):
                        raise Cancelled
                    if time.monotonic() > deadline:
                        raise ToolError(f"The slicer did not finish within {timeout:g} s and was stopped.")
            finally:
                if process.poll() is None:
                    _kill(process)
                if group:
                    _end(group)
        code = process.returncode
        return code & 0xFF if code >= _NEGATIVE else code, log.read_text("utf-8", "replace")

    def slice(self, source: Path, out: Path, plate: int, job: Job, export: bool, timeout: float) -> int:
        """Slice plate `plate` (0-based, -1 for all) into `out`."""
        out.mkdir(parents=True, exist_ok=True)
        extra = ["--export-3mf", "sliced.gcode.3mf"] if export else []
        return self.run(
            ["--slice", str(plate + 1), "--outputdir", str(out), *extra, str(source)], job, timeout
        )

    def import_models(
        self, paths: list[Path], printer: str, process: str, filament: str, out: Path, job: Job
    ) -> Path:
        """Turn model files into a project, laid out by the slicer, with system presets."""
        out.mkdir(parents=True, exist_ok=True)
        files = {}
        for kind, name in (("printer", printer), ("process", process), ("filament", filament)):
            files[kind] = out / f"{kind}.json"
            values = {
                "type": "machine" if kind == "printer" else kind,
                "name": name,
                "from": "system",
                "inherits": "",
                "instantiation": "true",
                ID_KEY[kind]: [name] if kind == "filament" else name,
                **self.store.resolve(kind, name),
            }
            if kind != "printer":
                values["compatible_printers"] = [printer]
            if kind == "filament":
                colour = values.get("default_filament_colour")
                values["filament_colour"] = colour if colour and all(colour) else ["#FFFFFF"]
            files[kind].write_text(json.dumps(values), "utf-8")
        self.run(
            [
                "--load-settings",
                f"{files['printer']};{files['process']}",
                "--load-filaments",
                str(files["filament"]),
                "--arrange",
                "1",
                "--outputdir",
                str(out),
                "--export-3mf",
                "imported.3mf",
                *map(str, paths),
            ],
            job,
        )
        return self._made(out / "imported.3mf")

    def orient(self, source: Path, out: Path, job: Job) -> Path:
        out.mkdir(parents=True, exist_ok=True)
        options = ["--orient", "1", "--arrange", "0"]
        self.run([*options, "--outputdir", str(out), "--export-3mf", "oriented.3mf", str(source)], job)
        return self._made(out / "oriented.3mf")

    @staticmethod
    def _made(path: Path) -> Path:
        if not path.is_file():
            raise ToolError("The slicer reported success but wrote no file.")
        return path


def _kill(process: subprocess.Popen) -> None:
    if sys.platform == "win32":
        process.kill()
    else:
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def _group(process: subprocess.Popen):
    """A Windows job that takes the slicer, and whatever it starts, down with this server, however it ends."""
    import win32job

    group = win32job.CreateJobObject(None, "")
    kind = win32job.JobObjectExtendedLimitInformation
    limits = win32job.QueryInformationJobObject(group, kind)
    limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(group, kind, limits)
    try:
        win32job.AssignProcessToJobObject(group, int(process._handle))
    except win32job.error:  # it has ended already
        return None
    return group


def _end(group) -> None:
    """Stop what is left of a job, and wait, so that the files it had open can be deleted."""
    import win32api
    import win32con
    import win32event
    import win32job

    left = []
    for pid in win32job.QueryInformationJobObject(group, win32job.JobObjectBasicProcessIdList):
        with contextlib.suppress(win32api.error):  # it has ended already
            left.append(win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid))
    win32job.TerminateJobObject(group, 1)
    for process in left:
        win32event.WaitForSingleObject(process, 5000)
    group.Close()


def slice_warnings(sliced: Path, plate: int) -> list[str]:
    """Warnings the slicer stored for a plate in the sliced 3MF."""
    try:
        with zipfile.ZipFile(sliced) as z:
            root = etree.fromstring(z.read("Metadata/slice_info.config"))
    except (OSError, KeyError, zipfile.BadZipFile, etree.XMLSyntaxError):
        return []
    for entry in root.findall("plate"):
        meta = {m.get("key"): m.get("value") for m in entry.findall("metadata")}
        if meta.get("index") == str(plate + 1):
            return [w.get("msg", "").replace("_", " ") for w in entry.findall("warning")]
    return []


def free_space(path: Path, needed: int) -> None:
    if shutil.disk_usage(path).free < needed:
        raise ToolError(f"Less than {needed >> 20} MB free in the temporary folder.")
