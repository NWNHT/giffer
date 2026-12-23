"""Cross-platform config/temp locations and small JSON helpers."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

from . import APP_NAME


def config_dir() -> Path:
    """Per-user config directory (created on demand)."""
    override = os.environ.get("GIFFER_CONFIG_DIR")
    if override:
        return Path(override)
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    elif os.name == "nt":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) / APP_NAME if appdata else Path.home() / "AppData" / "Roaming" / APP_NAME
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg) / APP_NAME if xdg else Path.home() / ".config" / APP_NAME
    return base


def load_json(name: str, default):
    path = config_dir() / name
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def save_json(name: str, data) -> None:
    directory = config_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)


def make_session_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="giffer-"))