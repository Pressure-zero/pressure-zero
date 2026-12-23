"""The app in its own window (pywebview on Edge WebView2) — what the installed Pressure Zero runs, and `manuals window`.

- The web server runs inside this process on a random free port on 127.0.0.1, locked down (app.enable_guard).
- One instance per user: a second start brings the open window to the front and exits.
- Closing the window stops everything (asks first while documents are still being added).
- After a data-folder change the app restarts itself (a new process waits for this one to finish).
- Native folder picker for the data folder (instead of the browser fallback).
"""
from __future__ import annotations

import ctypes
import socket
import subprocess
import sys
import threading
import time

MUTEX_NAME = "Local\\PressureZeroApp"
_window = None
_server = None
_restart = False


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _single_instance(title: str, wait: float = 0.0):
    """Hold the per-user mutex; None if another instance has it (after waiting `wait` seconds for it to go)."""
    if sys.platform != "win32":
        return True
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.restype = ctypes.c_void_p
    deadline = time.time() + wait
    while True:
        h = k32.CreateMutexW(None, False, MUTEX_NAME)
        if k32.GetLastError() != 183:              # ERROR_ALREADY_EXISTS
            return h
        k32.CloseHandle(ctypes.c_void_p(h))
        if time.time() >= deadline:
            hwnd = ctypes.windll.user32.FindWindowW(None, title)
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 9)          # SW_RESTORE
                ctypes.windll.user32.SetForegroundWindow(hwnd)
            return None
        time.sleep(0.3)


def _pick_folder(start: str | None = None) -> str | None:
    import webview
    if _window is None:
        return None
    r = _window.create_file_dialog(webview.FileDialog.FOLDER, directory=start or "")
    return r[0] if r else None


def restart() -> None:
    """Called after the data folder changed: start a fresh process (it waits for this one), then close."""
    global _restart
    _restart = True
    if _window is not None:
        _window.destroy()


def _on_closing() -> bool:
    from . import jobs
    if _restart or not jobs.busy():
        return True
    return bool(_window.create_confirmation_dialog(
        "Documents are still being added",
        "Closing now stops the document that is being indexed (it can be added again later). Close anyway?"))


def main(argv: list[str] | None = None) -> int:
    global _window, _server
    argv = list(sys.argv[1:] if argv is None else argv)
    import uvicorn
    import webview

    from . import app as app_mod
    from . import datafolder
    from .profile import P

    title = P.page_title
    lock = _single_instance(title, wait=15.0 if "--restarted" in argv else 0.0)
    if lock is None:
        return 0
    port = _free_port()
    app_mod.enable_guard(port)
    datafolder.picker = _pick_folder
    app_mod.restart_hook = restart
    _server = uvicorn.Server(uvicorn.Config(app_mod.app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=_server.run, name="server", daemon=True).start()
    for _ in range(200):
        if _server.started:
            break
        time.sleep(0.05)
    w, h, maximize = _size()
    _window = webview.create_window(title, f"http://127.0.0.1:{port}/", width=w, height=h, min_size=(900, 600),
                                    text_select=True, maximized=maximize)
    _window.events.closing += _on_closing
    webview.start(private_mode=False, storage_path=str(_storage()))
    _server.should_exit = True
    time.sleep(0.3)
    if _restart:
        exe = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "manuals.desktop"]
        subprocess.Popen(exe + ["--restarted"], close_fds=True,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    return 0


def _size() -> tuple[int, int, bool]:
    """1440x900 where it fits; otherwise maximised (small screens / large scaling)."""
    try:
        class RECT(ctypes.Structure):
            _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]
        r = RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)      # SPI_GETWORKAREA
        scale = ctypes.windll.shcore.GetScaleFactorForDevice(0) / 100 if hasattr(ctypes.windll, "shcore") else 1.0
        aw, ah = (r.r - r.l) / max(scale, 1.0), (r.b - r.t) / max(scale, 1.0)
        if aw >= 1500 and ah >= 960:
            return 1440, 900, False
        return int(aw * 0.95), int(ah * 0.95), True
    except Exception:
        return 1280, 800, False


def _storage():
    """WebView2's own profile (page settings like the chosen aircraft). Kept in a FIXED place — not the chosen data
    folder (moving that must not reset them, and a missing data folder must never be recreated)."""
    from . import config
    p = (config.USER_DIR if config.PRIVATE_LAYOUT else config.DEFAULT_DATA) / "webview"
    p.mkdir(parents=True, exist_ok=True)
    return p


if __name__ == "__main__":
    sys.exit(main())
