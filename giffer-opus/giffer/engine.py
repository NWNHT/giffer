"""Probing, encoding and fit-to-size search. No GUI code in here."""

from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from pathlib import Path

import imageio_ffmpeg

MB = 1_000_000  # decimal megabytes: the stricter reading of "5 MB"
MAX_ATTEMPTS = 10
GOOD_ENOUGH = 0.90  # stop searching once we use this much of the budget
AIM = 0.96  # where in the budget each guess aims

# Browsers slow down GIF frames shorter than 2/100 s, so 50 fps is the ceiling.
MAX_FPS = {"gif": 50, "mp4": 60}

PRIORITIES = ("balanced", "size", "fps", "quality")
DITHERS = {
    "smooth": "sierra2_4a",
    "pattern": "bayer:bayer_scale=3",
    "none": "none",
}


class Cancelled(Exception):
    pass


class EncodeError(Exception):
    pass


def ffmpeg_path() -> str:
    return os.environ.get("GIFFER_FFMPEG") or imageio_ffmpeg.get_ffmpeg_exe()


def _popen(args: list[str], **kwargs) -> subprocess.Popen:
    if os.name == "nt":  # don't flash a console window
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.Popen(
        [ffmpeg_path(), "-hide_banner", *args],
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        **kwargs,
    )


# --------------------------------------------------------------------- probing


@dataclass(frozen=True)
class MediaInfo:
    path: str
    width: int  # as displayed, after rotation and pixel aspect
    height: int
    fps: float
    duration: float
    size: int
    is_gif: bool
    has_audio: bool
    is_hdr: bool


def parse_probe(text: str, path: str, size: int) -> MediaInfo:
    video = re.search(r"Stream #.*?Video: (.*)", text)
    if not video:
        raise EncodeError("No video found in this file.")
    line = video.group(1)
    dims = re.search(r"\b(\d{2,5})x(\d{2,5})\b", line)
    if not dims:
        raise EncodeError("Couldn't read the video's dimensions.")
    width, height = int(dims[1]), int(dims[2])

    sar = re.search(r"SAR (\d+):(\d+)", line)
    if sar and int(sar[1]) and int(sar[2]):
        width = round(width * int(sar[1]) / int(sar[2]))
    rotation = re.search(r"rotation of (-?[\d.]+) degrees", text)
    if rotation and round(abs(float(rotation[1]))) % 180 == 90:
        width, height = height, width

    def rate(unit: str) -> float:
        found = re.search(rf"([\d.]+)(k?) {unit}\b", line)
        return float(found[1]) * (1000 if found[2] else 1) if found else 0.0

    is_gif = line.startswith("gif")
    fps, tbr = rate("fps"), rate("tbr")
    if is_gif and tbr <= 100:  # GIFs with a long held frame report a low average
        fps = max(fps, tbr)

    clock = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text)
    duration = (
        int(clock[1]) * 3600 + int(clock[2]) * 60 + float(clock[3]) if clock else 0.0
    )
    return MediaInfo(
        path=path,
        width=width,
        height=height,
        fps=fps or tbr or 30.0,
        duration=duration,
        size=size,
        is_gif=is_gif,
        has_audio=bool(re.search(r"Stream #.*?Audio: ", text)),
        is_hdr=bool(re.search(r"smpte2084|arib-std-b67", line)),
    )


def probe(path: str | Path) -> MediaInfo:
    path = str(path)
    size = os.path.getsize(path)
    proc = _popen(["-i", path], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    _, text = proc.communicate()
    return parse_probe(text, path, size)


# -------------------------------------------------------------------- settings


@dataclass
class Settings:
    """What the user is willing to give up.

    Each (floor, best) pair is a range: encoding starts at `best` and is only
    allowed to drop as far as `floor` to reach the target size.
    """

    fmt: str = "gif"
    fit: bool = True
    target_mb: float = 5.0
    edge: tuple[int, int] = (320, 800)  # longest side, px
    fps: tuple[int, int] = (10, 25)
    colors: tuple[int, int] = (64, 256)  # GIF only
    quality: tuple[int, int] = (35, 85)  # MP4 only, 0-100
    priority: str = "balanced"  # what to sacrifice first
    dither: str = "smooth"
    denoise: bool = False
    loop: bool = True
    audio: bool = True

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> Settings:
        """Build from untrusted JSON; anything missing or malformed is defaulted."""
        out = cls()
        for f in fields(cls):
            default, value = getattr(out, f.name), data.get(f.name)
            if isinstance(default, tuple):
                if (
                    isinstance(value, (list, tuple))
                    and len(value) == 2
                    and all(type(v) is int and v > 0 for v in value)
                ):
                    setattr(out, f.name, (min(value), max(value)))
            elif isinstance(default, float):
                if type(value) in (int, float) and value > 0:
                    setattr(out, f.name, float(value))
            elif type(value) is type(default):
                setattr(out, f.name, value)
        if out.fmt not in MAX_FPS:
            out.fmt = "gif"
        if out.priority not in PRIORITIES:
            out.priority = "balanced"
        if out.dither not in DITHERS:
            out.dither = "smooth"
        return out


@dataclass(frozen=True)
class Params:
    """One concrete encode."""

    width: int
    height: int
    fps: float
    colors: int
    quality: int

    @property
    def crf(self) -> int:
        return round(40 - 0.22 * self.quality)


def plan(info: MediaInfo, s: Settings, t: float) -> Params:
    """Map sacrifice level t (0 = best, 1 = every floor) to encode parameters."""

    def ramp(name: str) -> float:
        if s.priority == "balanced":
            return t
        # The prioritised setting uses up its whole range before others move.
        return min(1.0, 2 * t) if s.priority == name else max(0.0, 2 * t - 1)

    def span(limits: tuple[int, int], cap: float, name: str) -> float:
        best = min(limits[1], cap)
        floor = min(limits[0], best)
        return best * (floor / best) ** ramp(name)

    long_side = max(info.width, info.height)
    scale = span(s.edge, long_side, "size") / long_side

    def even(n: float) -> int:
        return max(2, round(n * scale / 2) * 2)

    return Params(
        width=even(info.width),
        height=even(info.height),
        fps=round(span(s.fps, min(info.fps, MAX_FPS[s.fmt]), "fps"), 2),
        colors=max(4, round(span(s.colors, 256, "quality"))),
        quality=round(span(s.quality, 100, "quality")),
    )


def cost(p: Params, fmt: str) -> float:
    """Rough relative file size. Only the shape matters; it's rescaled per clip."""
    area = p.width * p.height
    if fmt == "gif":
        return area * p.fps**0.85 * math.log2(p.colors)
    return area**0.8 * p.fps**0.6 * 2 ** (-p.crf / 6)


# -------------------------------------------------------------------- encoding

Progress = Callable[[str, float], None]  # message, 0..1 within this attempt


@dataclass(frozen=True)
class Result:
    path: str
    size: int
    params: Params
    fmt: str
    fits: bool  # always True when no target was set
    attempts: int


class Encoder:
    """Runs one job. Call cancel() from any thread to stop it."""

    def __init__(
        self,
        info: MediaInfo,
        settings: Settings,
        workdir: str | Path,
        start: float = 0.0,
        end: float | None = None,
        progress: Progress = lambda message, fraction: None,
    ):
        self.info = info
        self.s = settings
        self.workdir = Path(tempfile.mkdtemp(prefix="job-", dir=workdir))
        self.start = max(0.0, start)
        self.end = end if end is not None else info.duration
        if info.duration and self.end - self.start < 0.01:
            raise EncodeError("The trim range is empty.")
        self.progress = progress
        self._cancelled = threading.Event()
        self._proc: subprocess.Popen | None = None

    @property
    def duration(self) -> float:
        return self.end - self.start

    def cancel(self) -> None:
        self._cancelled.set()
        proc = self._proc
        if proc and proc.poll() is None:
            proc.kill()

    # -- ffmpeg plumbing

    def _input(self) -> list[str]:
        args: list[str] = []
        # GIFs can't be seeked reliably, so those are trimmed in the filter chain.
        if self._trimmed and not self.info.is_gif:
            args += ["-ss", f"{self.start:.3f}", "-t", f"{self.duration:.3f}"]
        return [*args, "-i", self.info.path]

    @property
    def _trimmed(self) -> bool:
        return self.start > 0 or self.end < self.info.duration

    def _filters(self, p: Params) -> str:
        chain = []
        if self._trimmed and self.info.is_gif:
            chain += [f"trim={self.start:.3f}:{self.end:.3f}", "setpts=PTS-STARTPTS"]
        chain.append(f"fps={p.fps}")
        if self.info.is_hdr:
            chain += [
                "zscale=t=linear:npl=100",
                "format=gbrpf32le",
                "zscale=p=bt709",
                "tonemap=hable:desat=0",
                "zscale=t=bt709:m=bt709:r=tv",
                "format=yuv420p",
            ]
        chain.append(f"scale={p.width}:{p.height}:flags=lanczos")
        chain.append("setsar=1")
        if self.s.denoise:
            chain.append("hqdn3d=3:3:8:8")
        return ",".join(chain)

    def _run(self, args: list[str], message: str, limit: int | None) -> float | None:
        """Run ffmpeg. If output passes `limit` bytes, stop early and return the
        fraction finished; otherwise return None."""
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as log:
            proc = self._proc = _popen(
                ["-y", "-v", "error", "-nostats", "-progress", "pipe:1", *args],
                stdout=subprocess.PIPE,
                stderr=log,
            )
            if self._cancelled.is_set():  # cancel() may have raced with the spawn
                proc.kill()
            written, fraction, stopped_at = 0, 0.0, None
            assert proc.stdout
            for line in proc.stdout:
                key, _, value = line.strip().partition("=")
                if key == "total_size" and value.isdigit():
                    written = int(value)
                elif key == "out_time_us" and value.isdigit() and self.duration:
                    fraction = min(1.0, int(value) / 1e6 / self.duration)
                elif key == "progress":
                    self.progress(message, fraction)
                    if limit and written > limit and 0.02 < fraction < 0.98:
                        stopped_at = fraction
                        proc.kill()
                        break
            proc.stdout.close()
            code = proc.wait()
            if self._cancelled.is_set():
                raise Cancelled
            if stopped_at is not None:
                return stopped_at
            if code:
                log.seek(0)
                lines = log.read().strip().splitlines()
                raise EncodeError("\n".join(lines[-4:]) or f"ffmpeg exited with {code}")
        return None

    def encode(self, p: Params, message: str, limit: int | None) -> tuple[Path, int, bool]:
        """Returns (file, size, complete). Size is an estimate if not complete."""
        out = self.workdir / f"out.{self.s.fmt}"
        if out.exists():
            out.unlink()
        if self.s.fmt == "gif":
            # Two passes rather than one split graph, which would hold every
            # frame of the clip in memory while the palette is worked out.
            palette = self.workdir / "palette.png"
            chain = self._filters(p)
            self._run(
                [*self._input(), "-an", "-vf",
                 f"{chain},palettegen=max_colors={p.colors}",
                 "-frames:v", "1", "-update", "1", str(palette)],
                f"{message} · picking colours", None,
            )  # fmt: skip
            stopped = self._run(
                [*self._input(), "-i", str(palette), "-an", "-lavfi",
                 f"[0:v:0]{chain}[v];[v][1:v]paletteuse=dither={DITHERS[self.s.dither]}"
                 ":diff_mode=rectangle",
                 "-loop", "0" if self.s.loop else "-1", str(out)],
                message, limit,
            )  # fmt: skip
        else:
            audio = ["-an"]
            if self.s.audio and self.info.has_audio:
                audio = ["-map", "0:a:0", "-c:a", "aac", "-b:a", "96k", "-ac", "2"]
            stopped = self._run(
                [*self._input(), "-map", "0:v:0", *audio, "-vf", self._filters(p),
                 "-c:v", "libx264", "-preset", "medium", "-crf", str(p.crf),
                 "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
                message, limit,
            )  # fmt: skip
        size = out.stat().st_size
        if stopped is not None:
            return out, max(int(size / stopped), (limit or 0) + 1), False
        return out, size, True

    # -- the search

    def run(self) -> Result:
        if not self.s.fit:
            p = plan(self.info, self.s, 0)
            out, size, _ = self.encode(p, "Converting", None)
            return Result(str(out), size, p, self.s.fmt, True, 1)

        target = int(self.s.target_mb * MB)
        too_big, fits_at = 0.0, 1.0  # bracket on t
        best: Result | None = None
        tried: set[Params] = set()
        t = 0.0

        for attempt in range(1, MAX_ATTEMPTS + 1):
            p = plan(self.info, self.s, t)
            at_floor = p == plan(self.info, self.s, 1)
            if p in tried:
                break
            tried.add(p)
            # At the floors, always finish: it's the smallest file on offer.
            out, size, complete = self.encode(
                p, f"Attempt {attempt}", None if at_floor else target
            )
            if complete and (size <= target or at_floor):
                keep = self.workdir / f"best.{self.s.fmt}"
                os.replace(out, keep)
                best = Result(str(keep), size, p, self.s.fmt, size <= target, attempt)
            if size <= target:
                fits_at = t
                if t == 0 or size >= GOOD_ENOUGH * target:
                    break
            elif at_floor:
                break
            else:
                too_big = t
            t = self._next_t(size / cost(p, self.s.fmt), target, too_big, fits_at, best)

        if best is None:  # ran out of attempts without testing the floors
            p = plan(self.info, self.s, 1)
            out, size, _ = self.encode(p, "Final attempt", None)
            best = Result(str(out), size, p, self.s.fmt, size <= target, MAX_ATTEMPTS + 1)
        return best

    def _next_t(
        self, k: float, target: int, lo: float, hi: float, best: Result | None
    ) -> float:
        """Smallest t predicted to land on AIM, kept strictly inside the bracket."""
        a, b = lo, hi
        for _ in range(30):
            mid = (a + b) / 2
            if k * cost(plan(self.info, self.s, mid), self.s.fmt) > AIM * target:
                a = mid
            else:
                b = mid
        if best is None and b > hi - 0.02:
            return 1.0  # looks out of reach: go straight to the floors
        margin = (hi - lo) * 0.1
        return min(max(b, lo + margin), hi - margin)
