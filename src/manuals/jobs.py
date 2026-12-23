"""Background indexing for the app: one document at a time, with progress the page polls."""
from __future__ import annotations

import shutil
import threading
import time
import uuid
from pathlib import Path

_jobs: dict[str, dict] = {}
_lock = threading.Lock()
_wake = threading.Condition(_lock)
_thread: threading.Thread | None = None


def submit(pdf: Path, manual: str, *, title: str | None, rev: str | None, cleanup: Path | None = None,
           filename: str | None = None) -> dict:
    global _thread
    job = {"id": uuid.uuid4().hex[:12], "file": filename or pdf.name, "manual": manual, "state": "queued",
           "stage": "waiting", "done": None, "total": None, "log": [], "result": None, "error": None,
           "queued_at": time.time(), "_pdf": str(pdf), "_title": title, "_rev": rev,
           "_cleanup": str(cleanup) if cleanup else None}
    with _wake:
        _jobs[job["id"]] = job
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_worker, name="ingest", daemon=True)
            _thread.start()
        _wake.notify()
    return public(job)


def submit_reembed() -> dict:
    global _thread
    job = {"id": uuid.uuid4().hex[:12], "file": "Search index", "manual": "all documents", "state": "queued",
           "stage": "waiting", "done": None, "total": None, "log": [], "result": None, "error": None,
           "queued_at": time.time(), "_kind": "reembed", "_cleanup": None}
    with _wake:
        _jobs[job["id"]] = job
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_worker, name="ingest", daemon=True)
            _thread.start()
        _wake.notify()
    return public(job)


def public(job: dict) -> dict:
    return {k: v for k, v in job.items() if not k.startswith("_")}


def all_jobs() -> list[dict]:
    with _lock:
        return [public(j) for j in sorted(_jobs.values(), key=lambda j: j["queued_at"])]


def busy() -> bool:
    with _lock:
        return any(j["state"] in ("queued", "running") for j in _jobs.values())


def clear_finished() -> None:
    with _lock:
        for k in [k for k, j in _jobs.items() if j["state"] in ("done", "failed")]:
            del _jobs[k]


def _next() -> dict | None:
    with _wake:
        while True:
            q = [j for j in _jobs.values() if j["state"] == "queued"]
            if q:
                job = min(q, key=lambda j: j["queued_at"])
                job["state"] = "running"
                return job
            _wake.wait(timeout=60)


def _worker() -> None:
    from . import library
    while True:
        job = _next()

        def progress(stage, done, total, job=job):
            job.update(stage=stage, done=done, total=total)

        try:
            if job.get("_kind") == "reembed":
                job["result"] = library.reembed(say=job["log"].append, progress=progress)
            else:
                job["result"] = library.ingest(job["_pdf"], job["manual"], title=job["_title"], rev=job["_rev"],
                                               say=job["log"].append, progress=progress)
            job.update(state="done", stage="done")
        except (library.Refused, library.WrongModel) as e:
            job.update(state="failed", error=str(e))
        except Exception as e:  # shown to the user; never kills the worker
            job.update(state="failed", error=f"{type(e).__name__}: {e}")
        finally:
            library.changed()
            if job["_cleanup"]:
                shutil.rmtree(job["_cleanup"], ignore_errors=True)
