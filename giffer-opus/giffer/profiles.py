"""Built-in and user-saved profiles."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .engine import Settings

BUILTIN: dict[str, Settings] = {
    "GIF · Balanced": Settings(),
    "GIF · Keep it sharp": Settings(
        edge=(480, 960), fps=(8, 20), colors=(96, 256), priority="fps"
    ),
    "GIF · Keep it smooth": Settings(
        edge=(240, 720), fps=(20, 30), colors=(48, 256), priority="size"
    ),
    "MP4 · Balanced": Settings(
        fmt="mp4", edge=(480, 1920), fps=(24, 60), quality=(35, 90)
    ),
}


class ProfileStore:
    def __init__(self, path: Path):
        self.path = path
        self.custom: dict[str, Settings] = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict):
            self.custom = {
                name: Settings.from_dict(value)
                for name, value in data.items()
                if isinstance(value, dict) and name not in BUILTIN
            }

    def names(self) -> list[str]:
        return [*BUILTIN, *sorted(self.custom, key=str.casefold)]

    def get(self, name: str) -> Settings:
        # Round-trip so callers never share (and mutate) the stored object.
        return Settings.from_dict((BUILTIN.get(name) or self.custom[name]).to_dict())

    def save(self, name: str, settings: Settings) -> None:
        self.custom[name] = Settings.from_dict(settings.to_dict())
        self._write()

    def delete(self, name: str) -> None:
        self.custom.pop(name, None)
        self._write()

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        payload = {name: s.to_dict() for name, s in self.custom.items()}
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
