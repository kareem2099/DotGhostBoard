"""
ui/settings/_io.py
──────────────────
Settings file I/O — load, save, defaults, and path resolution.

Extracted from ui/settings.py (v1.6.0 Phantom) in v2.0.0 Cerberus
as part of the settings package decomposition.

Original history:
  v1.1.0  Phantom  — Initial settings panel
  v1.3.0  Wraith   — W009: Tag Manager dialog
  v1.4.0  Eclipse  — E009: Master password, auto-lock, stealth, app filter
"""

import json
import os
import secrets
import socket
from core.constants import HISTORY_MAX_ITEMS

# ── Settings file path ──────────────────────────────────────────────────
_DEFAULT_HOME = os.path.join(
    os.path.expanduser("~"), ".config", "dotghostboard"
)
_USER_DATA = os.getenv("DOTGHOST_HOME", _DEFAULT_HOME)
SETTINGS_PATH = os.path.join(_USER_DATA, "settings.json")

_DEFAULTS: dict = {
    # General
    "max_history": HISTORY_MAX_ITEMS,
    "max_captures": 100,
    "theme": "dark",
    "clear_on_exit": False,
    "multiselect_hint_dismissed": False,
    "auto_update_check": True,
    "update_channel": "stable",  # Stable / Beta / Alpha
    "hide_on_select": False,  # Hide window on selection / Enter (Issue #1)
    # Monitor mouse selection (PRIMARY clipboard) (Issue #2)
    "monitor_primary_selection": False,
    # Sync mouse selection to system Ctrl+V clipboard
    "sync_primary_to_clipboard": True,
    "capture_sound_enabled": False,  # Audio click on capture
    "custom_sound_path": "",  # Custom sound file path (.wav/.oga/.mp3)
    "notifications_enabled": True,
    "notifications_security": True,
    "notifications_updates": True,
    "notification_sound_enabled": True,
    # Eclipse
    "master_lock_enabled": False,
    "auto_lock_minutes": 0,
    "stealth_mode": False,
    "app_filter_mode": "blacklist",
    "app_filter_list": [],
    # API & Sync
    "api_enabled": False,
    "api_port": 9090,
    "api_token": "",
    # Security / Vault
    "detect_passwords": True,
}

# Stat-keyed cache: path -> (ino, mtime_ns, size, settings_dict)
_SETTINGS_CACHE: dict[str, tuple[int, int, int, dict]] = {}


def _stat_key(path: str) -> tuple[int, int, int] | None:
    try:
        st = os.stat(path)
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


# ── Public helpers ──────────────────────────────────────────────────────


def load_settings() -> dict:
    """Return settings dict. Missing keys fall back to defaults."""
    path = SETTINGS_PATH
    stat_sig = _stat_key(path)
    if stat_sig is not None:
        cached = _SETTINGS_CACHE.get(path)
        if cached is not None and cached[:3] == stat_sig:
            return dict(cached[3])

    settings = dict(_DEFAULTS)
    if stat_sig is not None:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            settings.update(data)
        except Exception:
            pass

    # Auto-generate API token if missing
    needs_save = False
    if not settings.get("api_token"):
        settings["api_token"] = secrets.token_hex(16)
        needs_save = True

    # Auto-generate Node ID and default device name for Sync Phase
    if not settings.get("node_id"):
        settings["node_id"] = secrets.token_hex(8)
        needs_save = True
    if not settings.get("device_name"):
        settings["device_name"] = socket.gethostname()
        needs_save = True

    if needs_save:
        save_settings(settings)
        stat_sig = _stat_key(path)
    if stat_sig is not None:
        _SETTINGS_CACHE[path] = (*stat_sig, dict(settings))

    return settings


def save_settings(settings: dict) -> None:
    """Persist settings dict to settings.json and refresh in-memory cache."""
    path = SETTINGS_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)
    _SETTINGS_CACHE.pop(path, None)
