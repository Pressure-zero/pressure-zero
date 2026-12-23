"""Where the generic app keeps a user's data, and moving it.

Default: %LOCALAPPDATA%\\Pressure Zero. The user may choose any folder; the choice is remembered in location.json in
the default folder (the one place the app can always find). A change takes effect when the app starts again — the
app stops itself after a successful change so nothing is written to the old folder afterwards.

Move = copy everything (the index through SQLite's backup API, so it is a consistent copy), verify every file and
the index, THEN switch. The old folder is left as it was; the user deletes it when satisfied.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from . import config

CLOUD = ("onedrive", "dropbox", "google drive", "googledrive", "icloud", "box sync", "pcloud")
WARNING_CLOUD = ("This folder is synced to the cloud. That is fine on ONE computer — but the index is a database: "
                 "if the app is open on two computers using this folder at the same time, it can be damaged.")
WARNING_NETWORK = ("This is a network folder. Use it from one computer at a time — the index is a database and can be "
                   "damaged if two computers open it at once. It may also be slow.")
SKIP = {"incoming"}             # PDFs waiting to be indexed are not moved


def warning(path) -> str | None:
    p = str(path)
    if any(c in p.lower() for c in CLOUD):
        return WARNING_CLOUD
    if p.startswith("\\\\") or p.startswith("//"):
        return WARNING_NETWORK
    drive = os.path.splitdrive(p)[0]
    if drive and sys.platform == "win32":
        try:
            if ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == 4:      # DRIVE_REMOTE
                return WARNING_NETWORK
        except (AttributeError, OSError):
            pass
    return None


def has_library(path) -> bool:
    return (Path(path) / "index" / "manuals.sqlite").is_file()


def status() -> dict:
    return {"current": str(config.DATA), "default": str(config.DEFAULT_DATA),
            "is_default": Path(config.DATA) == Path(config.DEFAULT_DATA), "missing": config.DATA_MISSING,
            "warning": warning(config.DATA)}


def _set_location(target: Path) -> None:
    config.DEFAULT_DATA.mkdir(parents=True, exist_ok=True)
    if target.resolve() == config.DEFAULT_DATA.resolve():
        config.LOCATION_FILE.unlink(missing_ok=True)
        return
    tmp = config.LOCATION_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"data": str(target)}, indent=1), encoding="utf-8")
    os.replace(tmp, config.LOCATION_FILE)


def _check_target(target: str) -> Path:
    if config.PRIVATE_LAYOUT:
        raise ValueError("This library's folder is fixed.")
    t = Path(target).expanduser()
    if not t.is_absolute():
        raise ValueError("Give a full folder path (e.g. D:\\Pressure Zero).")
    t = t.resolve()
    cur = Path(config.DATA).resolve()
    if t == cur:
        raise ValueError("That is already the data folder.")
    if cur in t.parents or t in cur.parents:
        raise ValueError("The new folder cannot be inside the current one (or the other way round).")
    return t


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def move_to(target: str) -> dict:
    """Copy the whole library to `target`, verify it, then make `target` the data folder (from the next start)."""
    from . import jobs
    t = _check_target(target)
    if jobs.busy():
        raise ValueError("Documents are still being added — wait until that has finished.")
    if has_library(t):
        raise ValueError("That folder already holds a library. Choose “use the library in that folder” instead, "
                         "or pick an empty folder.")
    if t.exists() and any(p for p in t.iterdir() if p.name not in ("desktop.ini",)):
        raise ValueError("Choose an empty (or new) folder.")
    src = Path(config.DATA)
    t.mkdir(parents=True, exist_ok=True)
    db_rel = Path("index") / "manuals.sqlite"
    copied = 0
    for p in sorted(src.rglob("*")):
        rel = p.relative_to(src)
        if (p.is_dir() or rel.parts[0] in SKIP or p == config.LOCATION_FILE or p.suffix == ".tmp"
                or rel.as_posix().startswith(db_rel.as_posix())):
            continue
        dest = t / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
        if _sha(p) != _sha(dest):
            raise RuntimeError(f"Copy check failed for {rel} — nothing was switched; the old folder is unchanged.")
        copied += 1
    if (src / db_rel).is_file():
        (t / db_rel).parent.mkdir(parents=True, exist_ok=True)
        s, d = sqlite3.connect(src / db_rel), sqlite3.connect(t / db_rel)
        try:
            s.backup(d)
            ok = d.execute("PRAGMA integrity_check").fetchone()[0]
            same = all(s.execute(f"SELECT COUNT(*) FROM {tb}").fetchone() == d.execute(f"SELECT COUNT(*) FROM {tb}").fetchone()
                       for tb in ("revisions", "sections", "chunks"))
        finally:
            s.close()
            d.close()
        if ok != "ok" or not same:
            raise RuntimeError("The copied index did not check out — nothing was switched; the old folder is unchanged.")
        copied += 1
    _set_location(t)
    return {"moved_to": str(t), "files": copied, "old_folder": str(src), "restart": True}


def use_existing(target: str) -> dict:
    """Make a folder that already holds a library the data folder (another PC's copy, a restored backup)."""
    t = _check_target(target)
    if not has_library(t):
        raise ValueError("There is no library in that folder (no index\\manuals.sqlite).")
    _set_location(t)
    return {"using": str(t), "restart": True}


def start_new(target: str) -> dict:
    """Start an EMPTY library in an empty (or new) folder — e.g. when the chosen folder has gone for good."""
    t = _check_target(target)
    if has_library(t):
        raise ValueError("That folder already holds a library — choose “use the library in that folder”.")
    if t.exists() and any(t.iterdir()):
        raise ValueError("Choose an empty (or new) folder.")
    t.mkdir(parents=True, exist_ok=True)
    _set_location(t)
    return {"new_library": str(t), "restart": True}


picker = None          # set by the desktop window: its own native folder dialog


def browse(start: str | None = None) -> str | None:
    """A native folder picker: the app window's own (desktop.py), else a tkinter one in a separate process."""
    if picker:
        return picker(start)
    code = ("import sys, tkinter as tk\nfrom tkinter import filedialog\nr = tk.Tk(); r.withdraw(); "
            "r.attributes('-topmost', True)\n"
            "p = filedialog.askdirectory(parent=r, title='Choose the data folder for Pressure Zero', "
            "initialdir=sys.argv[1] if len(sys.argv) > 1 else None, mustexist=False)\nprint(p or '')")
    r = subprocess.run([sys.executable, "-c", code, *( [start] if start else [])], capture_output=True, text=True,
                       timeout=600)
    p = r.stdout.strip()
    return str(Path(p)) if p else None
