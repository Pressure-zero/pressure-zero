"""Paths and settings.

Two layouts:
- A PRIVATE profile's library (library.json "_profile" names one): everything as it always was —
  data under the project folder (ROOT), history/settings/key in %USERPROFILE%\\.manuals, logs in ROOT\\logs.
- The GENERIC app (no profile): all of a user's data in ONE data folder — by default %LOCALAPPDATA%\\Pressure Zero,
  or the folder the user chose (remembered in location.json in the default folder; see datafolder.py).

MANUALS_DATA overrides the data folder (tests). For a private library it moves only library/index/changes, as before.
MANUALS_GUIDES overrides the guides folder. MANUALS_PROFILE overrides the profile named in library.json.
"""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP_NAME = "Pressure Zero"


def _profile_name() -> str:
    name = os.environ.get("MANUALS_PROFILE")
    if not name:
        try:
            name = json.loads((ROOT / "library.json").read_text(encoding="utf-8")).get("_profile")
        except FileNotFoundError:
            name = None
    return name or "generic"


PROFILE_NAME = _profile_name()
PRIVATE_LAYOUT = PROFILE_NAME != "generic"

DEFAULT_DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP_NAME
LOCATION_FILE = DEFAULT_DATA / "location.json"


def chosen_data_folder() -> Path | None:
    """The data folder the user chose (generic app), or None for the default."""
    try:
        p = json.loads(LOCATION_FILE.read_text(encoding="utf-8")).get("data")
    except (OSError, ValueError):
        return None
    return Path(p) if p else None


DATA_MISSING = False      # the chosen folder is not there (unplugged drive, deleted folder) — never recreate it empty
if os.environ.get("MANUALS_DATA"):
    DATA = Path(os.environ["MANUALS_DATA"])
elif PRIVATE_LAYOUT:
    DATA = ROOT
else:
    _chosen = chosen_data_folder()
    DATA = _chosen or DEFAULT_DATA
    DATA_MISSING = bool(_chosen) and not _chosen.is_dir()

INBOX = ROOT / "inbox"
LIBRARY = DATA / "library"
INDEX_DIR = DATA / "index"
DB_PATH = INDEX_DIR / "manuals.sqlite"
CHANGES = DATA / "changes"
INCOMING = DATA / "incoming"           # PDFs added in the app wait here until they are indexed
USER_DIR = Path.home() / ".manuals" if PRIVATE_LAYOUT else DATA      # history, settings, API key
LOGS = ROOT / "logs" if PRIVATE_LAYOUT else DATA / "logs"
GUIDES = Path(os.environ["MANUALS_GUIDES"]) if os.environ.get("MANUALS_GUIDES") else (
    ROOT / "guides" if PRIVATE_LAYOUT else DATA / "guides")
FIGURES = ROOT / "figures"
TESTS = ROOT / "tests"

# The search (embedding) model's files — see embed.py. MANUALS_MODELS overrides (tests share one copy).
MODELS = Path(os.environ["MANUALS_MODELS"]) if os.environ.get("MANUALS_MODELS") else (
    ROOT / "models" if PRIVATE_LAYOUT else DATA / "models")

CHUNK_MAX_WORDS = 450
