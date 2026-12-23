"""WoWChatTranslate Companion App & Overlay for WoW Classic Era 1.14.2."""

import os
from pathlib import Path
import sys

__version__ = "1.1.0"


def _is_dir_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".wct_write_test"
        probe.write_text("", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def get_resource_dir() -> Path:
    """Return the root directory containing bundled read-only resources (data/)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent.parent


def get_app_dir() -> Path:
    """Return the writable directory for user config.json (falls back to %APPDATA% if read-only)."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if _is_dir_writable(exe_dir):
            return exe_dir
        appdata = os.environ.get("APPDATA")
        if appdata:
            fallback = Path(appdata) / "WoWChatTranslate"
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback
        return Path.home() / ".wowchattranslate"
    return Path(__file__).resolve().parent.parent


def get_resource_path(relative_path: str) -> Path:
    """Resolve a bundled resource path cleanly in both source and PyInstaller modes."""
    return get_resource_dir() / relative_path
