"""Built-in trade-off profiles plus user-saved profiles."""

from __future__ import annotations

from .models import Profile
from .paths import load_json, save_json

PROFILES_FILE = "profiles.json"

BUILTIN_PROFILES: list[Profile] = [
    Profile(
        name="Balanced",
        target_mb=5.0,
        max_width=720,
        min_width=160,
        max_fps=15,
        min_fps=6,
        max_colors=256,
        min_colors=16,
        dither=True,
        loop=True,
        priority="balanced",
        description="Spreads the squeeze across frame rate, color depth and resolution.",
        custom=False,
    ),
    Profile(
        name="Keep Detail",
        target_mb=5.0,
        max_width=960,
        min_width=320,
        max_fps=12,
        min_fps=4,
        max_colors=256,
        min_colors=32,
        dither=True,
        loop=True,
        priority="fps",
        description="Drops frame rate first so resolution and colors stay crisp.",
        custom=False,
    ),
    Profile(
        name="Keep Motion",
        target_mb=5.0,
        max_width=640,
        min_width=200,
        max_fps=20,
        min_fps=12,
        max_colors=256,
        min_colors=32,
        dither=True,
        loop=True,
        priority="width",
        description="Shrinks resolution first so playback stays smooth.",
        custom=False,
    ),
    Profile(
        name="Tiny",
        target_mb=5.0,
        max_width=480,
        min_width=120,
        max_fps=12,
        min_fps=5,
        max_colors=128,
        min_colors=16,
        dither=False,
        loop=True,
        priority="balanced",
        description="Aggressive defaults for the smallest possible GIF.",
        custom=False,
    ),
]


def builtin_names() -> set[str]:
    return {p.name for p in BUILTIN_PROFILES}


def load_custom_profiles() -> list[Profile]:
    raw = load_json(PROFILES_FILE, {"custom": []})
    items = raw.get("custom", []) if isinstance(raw, dict) else []
    profiles: list[Profile] = []
    seen: set[str] = set()
    for item in items:
        try:
            prof = Profile.from_dict(item, custom=True)
        except (KeyError, TypeError, ValueError):
            continue
        if not prof.name or prof.name in seen or prof.name in builtin_names():
            continue
        seen.add(prof.name)
        profiles.append(prof)
    return profiles


def save_custom_profiles(profiles: list[Profile]) -> None:
    save_json(PROFILES_FILE, {"custom": [p.to_dict() for p in profiles]})


PRIORITY_PHRASES = {
    "balanced": "spreads cuts across frame rate, color and resolution",
    "fps": "sacrifices frame rate first",
    "colors": "sacrifices color depth first",
    "width": "sacrifices resolution first",
}


def describe_profile(profile: Profile) -> str:
    """Human-readable summary, used for custom profiles."""
    if profile.description:
        return profile.description
    phrase = PRIORITY_PHRASES.get(profile.priority, PRIORITY_PHRASES["balanced"])
    phrase = phrase[0].upper() + phrase[1:]
    return (
        f"{phrase}. Starts at {profile.max_width} px, "
        f"{profile.max_fps} fps, {profile.max_colors} colors; floors "
        f"{profile.min_width} px / {profile.min_fps} fps / {profile.min_colors} colors."
    )