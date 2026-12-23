"""Shared data types for Giffer."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class SourceInfo:
    """Metadata for the input GIF / video."""

    path: Path
    width: int
    height: int
    fps: float
    duration: float
    size_bytes: int
    nb_frames: int | None = None
    is_gif: bool = False

    @property
    def duration_label(self) -> str:
        total = max(0.0, self.duration)
        minutes = int(total // 60)
        seconds = total - minutes * 60
        if minutes:
            return f"{minutes}:{seconds:04.1f}"
        return f"{seconds:.1f} s"


@dataclass
class GifSettings:
    """Concrete encoder settings for one attempt."""

    width: int
    fps: float
    colors: int
    dither: bool
    loop: bool


@dataclass
class FitRequest:
    """User preferences and the floors the fitter may not cross."""

    target_bytes: int
    max_width: int
    min_width: int
    max_fps: float
    min_fps: float
    max_colors: int
    min_colors: int
    dither: bool
    loop: bool
    priority: str = "balanced"  # balanced | fps | colors | width


@dataclass
class Attempt:
    index: int
    settings: GifSettings
    size_bytes: int
    path: Path


@dataclass
class FitResult:
    ok: bool
    best: Attempt
    attempts: list[Attempt]
    target_bytes: int
    reason: str = ""


@dataclass
class Profile:
    """A named bundle of encoder preferences."""

    name: str
    target_mb: float = 5.0
    max_width: int = 720
    min_width: int = 160
    max_fps: int = 15
    min_fps: int = 6
    max_colors: int = 256
    min_colors: int = 16
    dither: bool = True
    loop: bool = True
    priority: str = "balanced"
    description: str = ""
    custom: bool = False

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "target_mb": self.target_mb,
            "max_width": self.max_width,
            "min_width": self.min_width,
            "max_fps": self.max_fps,
            "min_fps": self.min_fps,
            "max_colors": self.max_colors,
            "min_colors": self.min_colors,
            "dither": self.dither,
            "loop": self.loop,
            "priority": self.priority,
        }

    @classmethod
    def from_dict(cls, data: dict, custom: bool = True) -> "Profile":
        return cls(
            name=str(data["name"]),
            target_mb=float(data.get("target_mb", 5.0)),
            max_width=int(data.get("max_width", 720)),
            min_width=int(data.get("min_width", 160)),
            max_fps=int(data.get("max_fps", 15)),
            min_fps=int(data.get("min_fps", 6)),
            max_colors=int(data.get("max_colors", 256)),
            min_colors=int(data.get("min_colors", 16)),
            dither=bool(data.get("dither", True)),
            loop=bool(data.get("loop", True)),
            priority=str(data.get("priority", "balanced")),
            description=str(data.get("description", "")),
            custom=custom,
        )


PRIORITIES: list[tuple[str, str]] = [
    ("balanced", "Balanced — share the loss"),
    ("fps", "Frame rate first — keep detail"),
    ("colors", "Color depth first"),
    ("width", "Resolution first — keep motion"),
]

PRIORITY_LABELS = dict(PRIORITIES)

COLOR_STOPS: list[int] = [8, 16, 32, 64, 128, 256]