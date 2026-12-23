"""API keys — kept in Windows Credential Manager (via `keyring`; macOS Keychain on a Mac), never in files or logs.

Lookup order for a provider: Credential Manager → environment variable → (Claude only) the older key file in the user
folder, so a library that already uses a key file keeps working unchanged. Keys are never sent anywhere except to their
own provider, and never shown back in full (hint() gives the last 4 characters).
"""
from __future__ import annotations

import os

from . import config

SERVICE = os.environ.get("MANUALS_KEYRING_SERVICE") or config.APP_NAME      # tests use their own service name
ENV = {"claude": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY", "xai": "XAI_API_KEY"}
LEGACY_CLAUDE_FILE = config.USER_DIR / "anthropic_key.txt"


def _keyring():
    try:
        import keyring
        return keyring
    except Exception:  # no backend on this system
        return None


def _from_store(pid: str) -> str | None:
    kr = _keyring()
    if not kr:
        return None
    try:
        v = kr.get_password(SERVICE, pid)
    except Exception:
        return None
    return v.strip() if v and v.strip() else None


NO_STORE = ("Windows Credential Manager cannot be reached in this session (for example a remote/SSH login) — "
            "start the app from your own desktop to save keys.")


def store_available() -> bool:
    """Credential Manager is only reachable in a normal desktop login (not e.g. an SSH session: WinError 1312)."""
    kr = _keyring()
    if not kr:
        return False
    try:
        kr.get_password(SERVICE, "__probe__")
        return True
    except Exception:
        return False


def get(pid: str) -> str | None:
    return source_and_key(pid)[1]


def source_and_key(pid: str) -> tuple[str | None, str | None]:
    v = _from_store(pid)
    if v:
        return "Windows Credential Manager", v
    env = ENV.get(pid)
    if env and os.environ.get(env, "").strip():
        return f"environment variable {env}", os.environ[env].strip()
    if pid == "claude" and LEGACY_CLAUDE_FILE.exists():
        v = LEGACY_CLAUDE_FILE.read_text(encoding="utf-8").strip()
        if v:
            return f"key file {LEGACY_CLAUDE_FILE}", v
    return None, None


def hint(pid: str) -> dict:
    src, v = source_and_key(pid)
    return {"has_key": bool(v), "source": src, "ends": v[-4:] if v and len(v) >= 12 else None}


def save(pid: str, key: str) -> dict:
    key = (key or "").strip()
    if pid not in ENV:
        raise ValueError("unknown provider")
    if len(key) < 12 or any(c.isspace() for c in key):
        raise ValueError("That does not look like an API key (too short, or contains spaces).")
    kr = _keyring()
    if not kr:
        raise RuntimeError("No secure key store is available on this computer.")
    try:
        kr.set_password(SERVICE, pid, key)
    except Exception:
        raise RuntimeError(NO_STORE) from None
    return hint(pid)


def delete(pid: str) -> dict:
    kr = _keyring()
    if kr:
        try:
            kr.delete_password(SERVICE, pid)
        except Exception:
            pass                                       # nothing stored
    return hint(pid)
