"""Background work a client can poll, so that no tool call blocks for a whole slice."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from .errors import ToolError


class Cancelled(Exception):
    pass


class Job:
    def __init__(self, id: str, kind: str):
        self.id, self.kind = id, kind
        self.status = "running"
        self.progress = ""
        self.result: Any = None
        self.error: str | None = None
        self.started = time.monotonic()
        self.elapsed: float | None = None
        self.cancel = threading.Event()
        self.done = threading.Event()

    def describe(self) -> dict[str, Any]:
        elapsed = self.elapsed if self.elapsed is not None else time.monotonic() - self.started
        info = {"job": self.id, "kind": self.kind, "status": self.status, "elapsed_s": round(elapsed, 1)}
        if self.progress and self.status == "running":
            info["progress"] = self.progress
        if self.error:
            info["error"] = self.error
        return info


class Jobs:
    def __init__(self):
        self.all: dict[str, Job] = {}
        self._lock = threading.Lock()

    def start(self, kind: str, work: Callable[[Job], Any]) -> Job:
        with self._lock:
            job = Job(f"j{len(self.all) + 1}", kind)
            self.all[job.id] = job

        def run() -> None:
            try:
                job.result = work(job)
                job.status = "done"
            except Cancelled:
                job.status = "cancelled"
            except ToolError as exc:
                job.status, job.error = "failed", str(exc)
            except Exception as exc:  # noqa: BLE001 - a bug must reach the caller, not die with the thread
                job.status, job.error = "failed", f"internal error: {type(exc).__name__}: {exc}"
            finally:
                job.elapsed = time.monotonic() - job.started
                job.done.set()

        threading.Thread(target=run, name=job.id, daemon=True).start()
        return job

    def get(self, id: str) -> Job:
        if id not in self.all:
            raise ToolError(f"There is no job '{id}'. Known: {', '.join(self.all) or 'none'}.")
        return self.all[id]

    def running(self) -> list[Job]:
        return [j for j in self.all.values() if j.status == "running"]

    def reply(self, job: Job, wait_s: float) -> dict[str, Any]:
        """The job's result if it ends within `wait_s`, else its state for the caller to poll."""
        if not job.done.wait(max(0.0, min(wait_s, 50.0))):
            return job.describe() | {
                "note": "Still running. Call app_wait with this job; do not start it again."
            }
        if job.status == "done":
            return job.describe() | {"result": job.result}
        if job.status == "cancelled":
            return job.describe()
        raise ToolError(f"{job.kind} failed ({job.id}): {job.error}")
