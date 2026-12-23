"""Adaptive size fitting: degrade only the dimensions a profile allows."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Callable

from .ffmpeg_backend import CancelledError
from .models import Attempt, FitRequest, FitResult, GifSettings, SourceInfo

MAX_ATTEMPTS = 14
COLOR_STOPS = (8, 16, 32, 64, 128, 256)

# How strongly GIF size reacts to each knob. Conservative estimates mean a
# pass may land slightly above target, and the next pass trims a little more.
WIDTH_EXPONENT = 1.5
DITHER_SAVING = 1.12


def floor_colors(value: int) -> int:
    value = max(COLOR_STOPS[0], int(value))
    result = COLOR_STOPS[0]
    for stop in COLOR_STOPS:
        if stop <= value:
            result = stop
    return result


def initial_settings(source: SourceInfo, req: FitRequest) -> GifSettings:
    """Clamp the user's starting point to what the source can actually provide."""
    width = max(16, min(int(req.max_width), int(source.width)))
    min_width = max(16, min(int(req.min_width), width))
    width = max(width, min_width)

    source_fps = source.fps if source.fps > 0 else float(req.max_fps)
    max_fps = max(0.1, min(float(req.max_fps), source_fps))
    min_fps = max(0.1, min(float(req.min_fps), max_fps))

    max_colors = max(COLOR_STOPS[0], min(256, floor_colors(req.max_colors)))
    min_colors = max(COLOR_STOPS[0], min(int(req.min_colors), max_colors))
    max_colors = max(max_colors, min_colors)

    return GifSettings(
        width=width,
        fps=max_fps,
        colors=max_colors,
        dither=bool(req.dither),
        loop=bool(req.loop),
    )


def _reduce_width(width: int, ratio: float, floor_w: int) -> tuple[int, float]:
    """Reduce width to absorb `ratio` of size (size roughly ∝ width^1.5)."""
    if width <= floor_w:
        return width, 1.0
    factor = ratio ** (1.0 / WIDTH_EXPONENT)
    new_width = int(width / factor)
    new_width -= new_width % 2  # keep even dimensions
    new_width = max(floor_w, min(new_width, width))
    if new_width >= width:
        new_width = max(floor_w, width - 2)
    if new_width >= width:
        return width, 1.0
    absorbed = (width / new_width) ** WIDTH_EXPONENT
    return new_width, absorbed


def _reduce_colors(colors: int, ratio: float, floor_c: int) -> tuple[int, float]:
    """Reduce palette depth; GIF LZW code size scales with palette bits."""
    floor_c = max(COLOR_STOPS[0], floor_colors(floor_c))
    colors = max(COLOR_STOPS[0], floor_colors(colors))
    if colors <= floor_c:
        return colors, 1.0
    old_bits = math.log2(colors)
    new_bits = old_bits - math.log2(max(1.0001, ratio))
    limit_bits = math.log2(floor_c)
    absorbed = 1.0
    new_colors = colors
    if new_bits <= limit_bits:
        new_colors = floor_c
        absorbed = old_bits / math.log2(floor_c) if floor_c > 1 else 1.0
    else:
        candidate = 2 ** int(math.floor(new_bits))
        candidate = floor_colors(min(candidate, colors))
        if candidate >= colors:
            lower = [s for s in COLOR_STOPS if floor_c <= s < colors]
            candidate = max(lower) if lower else floor_c
        candidate = max(floor_c, min(candidate, colors))
        if candidate >= colors:
            candidate = max(floor_c, colors - 1) if colors - 1 >= floor_c else floor_c
        if candidate >= colors:
            return colors, 1.0
        new_colors = candidate
        absorbed = old_bits / math.log2(new_colors)
    return new_colors, max(1.0, absorbed)


def _reduce_fps(fps: float, ratio: float, floor_fps: float) -> tuple[float, float]:
    if fps <= floor_fps + 1e-9:
        return fps, 1.0
    target = fps / max(1.0001, ratio)
    new_fps = math.floor(target)
    if new_fps >= fps:
        new_fps = math.ceil(fps) - 1
    new_fps = max(floor_fps, float(new_fps))
    if new_fps >= fps - 1e-9:
        new_fps = max(floor_fps, fps - 1.0)
    if new_fps >= fps - 1e-9:
        return fps, 1.0
    return new_fps, fps / new_fps


def degrade(settings: GifSettings, ratio: float, req: FitRequest) -> GifSettings | None:
    """Produce the next, smaller attempt. Returns None when floors are exhausted."""
    if ratio <= 1.0:
        return None
    remaining = max(1.0001, ratio * 1.02)  # small safety margin
    new = GifSettings(
        width=settings.width,
        fps=settings.fps,
        colors=settings.colors,
        dither=settings.dither,
        loop=settings.loop,
    )

    if req.priority == "balanced":
        share = remaining ** (1.0 / 3.0)
        # 1/3 of the reduction from fps, colors and area each.
        new_fps, fps_abs = _reduce_fps(new.fps, share, req.min_fps)
        new_width, width_abs = _reduce_width(new.width, share, req.min_width)
        new_colors, colors_abs = _reduce_colors(new.colors, share, req.min_colors)
        new.fps, new.width, new.colors = new_fps, new_width, new_colors
        changed = (new_fps != settings.fps) or (new_width != settings.width) or (
            new_colors != settings.colors
        )
        if not changed:
            if new.dither:
                new.dither = False
            else:
                return None
        # If the proportional cuts hit floors and still could not absorb the
        # ratio, dithering is the next thing to give up.
        estimated = fps_abs * width_abs * colors_abs
        if new.dither and estimated < remaining * 0.98:
            # Only drop dither when every proportional cut stopped at a floor.
            all_floored = (
                new.fps <= req.min_fps + 1e-9
                and new.width <= max(req.min_width, 16)
                and new.colors <= max(COLOR_STOPS[0], floor_colors(req.min_colors))
            )
            if all_floored:
                new.dither = False
    else:
        order = {
            "fps": ["fps", "colors", "dither", "width"],
            "colors": ["colors", "dither", "fps", "width"],
            "width": ["width", "colors", "dither", "fps"],
        }.get(req.priority, ["fps", "colors", "dither", "width"])

        # Reduce only the highest-priority axis that can still move. This
        # keeps the promise of the profile (e.g. "colors first" really does
        # exhaust color depth before touching frame rate) and avoids
        # over-sacrificing two axes in one pass.
        for step in order:
            if step == "fps":
                value, _ = _reduce_fps(new.fps, remaining, req.min_fps)
                if value != new.fps:
                    new.fps = value
                    return new
            elif step == "colors":
                value, _ = _reduce_colors(new.colors, remaining, req.min_colors)
                if value != new.colors:
                    new.colors = value
                    return new
            elif step == "width":
                value, _ = _reduce_width(new.width, remaining, req.min_width)
                if value != new.width:
                    new.width = value
                    return new
            elif step == "dither":
                if new.dither:
                    new.dither = False
                    return new
        return None
    return new


def _cleanup_except(work_dir: Path, keep: Path | None) -> None:
    try:
        entries = list(work_dir.iterdir())
    except OSError:
        return
    for entry in entries:
        if keep is not None and entry == keep:
            continue
        try:
            if entry.is_file():
                entry.unlink()
        except OSError:
            pass


def fit_gif(
    source: SourceInfo,
    req: FitRequest,
    work_dir: Path,
    encode_fn: Callable,
    is_cancelled: Callable[[], bool] | None = None,
    on_progress: Callable[[int, float], None] | None = None,
) -> FitResult:
    """Repeatedly encode with progressively reduced settings until it fits.

    encode_fn(settings, out_path, progress_cb) -> output size in bytes.
    """
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    current = initial_settings(source, req)
    attempts: list[Attempt] = []
    best: Attempt | None = None
    target = max(1, int(req.target_bytes))

    for index in range(1, MAX_ATTEMPTS + 1):
        if is_cancelled and is_cancelled():
            raise CancelledError("Cancelled")

        out_path = work_dir / f"pass_{index:02d}.gif"

        def pass_progress(fraction: float, idx: int = index) -> None:
            if on_progress:
                on_progress(idx, fraction)

        size = encode_fn(current, out_path, pass_progress)
        attempt = Attempt(index=index, settings=current, size_bytes=size, path=out_path)
        attempts.append(attempt)
        if best is None or size < best.size_bytes:
            best = attempt

        if size <= target:
            _cleanup_except(work_dir, best.path)
            return FitResult(
                ok=True,
                best=best,
                attempts=attempts,
                target_bytes=target,
                reason="fits",
            )

        ratio = size / target
        nxt = degrade(current, ratio, req)
        if nxt is None or nxt == current:
            break
        current = nxt

    assert best is not None
    _cleanup_except(work_dir, best.path)
    return FitResult(
        ok=False,
        best=best,
        attempts=attempts,
        target_bytes=target,
        reason="limits",
    )