"""
Where the app keeps its files.

A packaged .app or .exe sits in a read-only bundle, so nothing is ever written
next to the program. Everything lives in the normal per-user data folder for
the platform, which also means the data survives reinstalling the app. On
macOS this matters twice over: writing inside a signed .app invalidates its
signature and the next launch is killed by Gatekeeper.

    macOS    ~/Library/Application Support/Deal Hunter
    Windows  %APPDATA%\\Deal Hunter
    Linux    ~/.local/share/deal-hunter

DEAL_HUNTER_HOME overrides all of that. A relative value is taken as relative
to the program, not to the working directory - a Finder-launched app starts in
"/", where nothing is writable.

Until 2.8 the app was called "eBay Deal Hunter" and its folder carried that
name. The first start of a newer version renames the old folder to the new
name, so the config, database, keys and log all come along; see
_adopt_old_folder().
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

APP_NAME = "Deal Hunter"
SLUG = "deal-hunter"

# What the folder was called before the app was renamed in 2.8.
OLD_APP_NAME = "eBay Deal Hunter"
OLD_SLUG = "ebay-deal-hunter"

# Any one of these means a folder is in use and must not be replaced.
_KEY_FILES = ("config.json", "deals.sqlite3", "credentials.json")
_OS_NOISE = (".DS_Store", "Thumbs.db", "desktop.ini")

# Set by data_dir() for app.py to put in the log: the old folder if it was
# renamed on this start, and the reason if it could not be.
MOVED_FROM = ""
MOVE_FAILED = ""


def _adopt_old_folder(old: Path, new: Path) -> Path:
    """Carry an "eBay Deal Hunter" data folder over to the new name.

    Returns the folder to use. The old folder is renamed whole, which is one
    step on the same disk: either everything is under the new name or nothing
    has changed. Nothing is copied and nothing is overwritten.

      - no old folder, or the new one already holds data: use the new one
      - the rename works: use the new one, with everything in it
      - the rename is refused (on Windows, when the old version is still
        open): keep using the old folder for now and try again next start

    The self-test only reports, so it never moves anything.
    """
    global MOVED_FROM, MOVE_FAILED
    try:
        if not old.is_dir() or any((new / name).exists() for name in _KEY_FILES):
            return new
        if len(sys.argv) > 1 and sys.argv[1] == "selftest":
            return old
        if new.is_dir():
            # An empty folder, or one holding only a stray report, is in the
            # way of the rename. Put what little is there with the old data.
            for entry in list(new.iterdir()):
                if entry.name in _OS_NOISE:
                    entry.unlink()
                elif not (old / entry.name).exists():
                    os.replace(entry, old / entry.name)
            new.rmdir()
        new.parent.mkdir(parents=True, exist_ok=True)
        old.rename(new)
        MOVED_FROM = str(old)
        return new
    except OSError as exc:
        MOVE_FAILED = f"{old} could not be renamed to {new.name} ({exc})"
        return old if old.is_dir() else new


def program_dir() -> Path:
    """The folder the program sits in - never written to, only used to make a
    relative DEAL_HUNTER_HOME mean something sensible."""
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parent.parent
    exe_dir = Path(sys.executable).resolve().parent
    parts = exe_dir.parts
    if (sys.platform == "darwin" and len(parts) >= 3
            and parts[-1] == "MacOS" and parts[-2] == "Contents"
            and parts[-3].endswith(".app")):
        return exe_dir.parent.parent.parent
    return exe_dir


def data_dir() -> Path:
    """The per-user data folder, created on the way past.

    This runs at import time, so it must not raise: an unwritable home folder
    would otherwise kill a windowed build before it can report anything. A
    temp folder is a poor home for the database but a much better outcome than
    an app that closes instantly.
    """
    override = os.environ.get("DEAL_HUNTER_HOME", "").strip()
    if override:
        path = Path(override).expanduser()
        if not path.is_absolute():
            path = program_dir() / path
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
        path = _adopt_old_folder(base / OLD_APP_NAME, base / APP_NAME)
    elif os.name == "nt":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        path = _adopt_old_folder(base / OLD_APP_NAME, base / APP_NAME)
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
        path = _adopt_old_folder(base / OLD_SLUG, base / SLUG)

    try:
        path.mkdir(parents=True, exist_ok=True)
        return path
    except OSError:
        fallback = Path(tempfile.gettempdir()) / SLUG
        try:
            fallback.mkdir(parents=True, exist_ok=True)
        except OSError:
            return Path(tempfile.gettempdir())
        return fallback


def bundle_dir() -> Path:
    """Where read-only resources live - differs once PyInstaller has packaged us."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent


DATA_DIR = data_dir()
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "deals.sqlite3"
CREDS_PATH = DATA_DIR / "credentials.json"
TOKEN_CACHE = DATA_DIR / ".token_cache.json"
LOG_PATH = DATA_DIR / "hunter.log"
