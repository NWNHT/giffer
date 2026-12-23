"""FFmpeg / ffprobe discovery, probing, thumbnails and GIF encoding."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .models import GifSettings, SourceInfo

FFMPEG_BIN = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
FFPROBE_BIN = "ffprobe.exe" if os.name == "nt" else "ffprobe"


class FfmpegError(RuntimeError):
    pass


class CancelledError(RuntimeError):
    pass


@dataclass
class FfmpegTools:
    ffmpeg: Path
    ffprobe: Path


def _pair_from(candidate: Path) -> FfmpegTools | None:
    """Resolve a ffmpeg file/directory into an (ffmpeg, ffprobe) pair."""
    try:
        candidate = candidate.expanduser()
        if candidate.is_dir():
            ffmpeg = candidate / FFMPEG_BIN
        else:
            ffmpeg = candidate
        if not ffmpeg.is_file():
            return None
        stem = ffmpeg.name
        if stem.lower().startswith("ffmpeg"):
            probe_name = "ffprobe" + stem[len("ffmpeg"):]
        else:
            probe_name = FFPROBE_BIN
        ffprobe = ffmpeg.with_name(probe_name)
        if not ffprobe.is_file():
            ffprobe = ffmpeg.with_name(FFPROBE_BIN)
        if not ffprobe.is_file():
            return None
        return FfmpegTools(ffmpeg.resolve(), ffprobe.resolve())
    except OSError:
        return None


def candidate_dirs() -> list[Path]:
    dirs: list[Path] = []
    # Bundled files next to the executable / inside a frozen app.
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        dirs.extend([exe_dir, exe_dir / "bin"])
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs.extend(
                [Path(meipass), Path(meipass) / "bin", Path(meipass) / "giffer" / "bin"]
            )
    dirs.append(Path(__file__).resolve().parent / "bin")

    if sys.platform == "darwin":
        dirs.extend(
            [
                Path("/opt/homebrew/bin"),
                Path("/usr/local/bin"),
                Path("/opt/local/bin"),
                Path("/usr/bin"),
                Path.home() / ".local" / "bin",
            ]
        )
    elif os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "")
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        dirs.extend(
            [
                Path(r"C:\ffmpeg\bin"),
                Path(program_files) / "ffmpeg" / "bin",
                Path(local) / "Microsoft" / "WinGet" / "Links",
                Path(local) / "Programs" / "ffmpeg" / "bin",
                Path(r"C:\ProgramData\chocolatey\bin"),
                Path.home() / "scoop" / "shims",
            ]
        )
    else:
        dirs.extend([Path("/usr/local/bin"), Path("/usr/bin"), Path.home() / ".local" / "bin"])
    return dirs


def find_ffmpeg(preferred: str | None = None) -> FfmpegTools | None:
    """Find ffmpeg + ffprobe. Order: saved preference, env, bundled, PATH, common dirs."""
    candidates: list[Path] = []
    if preferred:
        candidates.append(Path(preferred))
    env_path = os.environ.get("GIFFER_FFMPEG")
    if env_path:
        candidates.append(Path(env_path))
    for directory in candidate_dirs():
        candidates.append(directory)

    for candidate in candidates:
        pair = _pair_from(candidate)
        if pair:
            return pair

    for name in ("ffmpeg",):
        found = shutil.which(name)
        if found:
            pair = _pair_from(Path(found))
            if pair:
                return pair
    return None


def verify_ffmpeg_pair(path: str | Path) -> FfmpegTools | None:
    """Check a user-picked ffmpeg path (file or directory)."""
    candidate = Path(path).expanduser()
    if candidate.is_file() and not candidate.name.lower().startswith("ffmpeg"):
        return None
    return _pair_from(candidate)


def _run_probe(tools: FfmpegTools, path: Path) -> dict:
    cmd = [
        str(tools.ffprobe),
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,avg_frame_rate,r_frame_rate,nb_frames,duration,codec_type,nb_read_frames"
        ":stream_tags=rotate:stream_side_data=rotation"
        ":format=duration,size",
        "-of",
        "json",
        str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FfmpegError(f"Could not run ffprobe: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        raise FfmpegError(detail[-1] if detail else "ffprobe could not read this file.")
    try:
        return json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise FfmpegError("ffprobe returned unexpected output.") from exc


def _parse_fraction(value) -> float:
    if value is None:
        return 0.0
    text = str(value).strip()
    if not text or text in ("0/0", "N/A"):
        return 0.0
    if "/" in text:
        num, _, den = text.partition("/")
        try:
            den_f = float(den)
            return float(num) / den_f if den_f else 0.0
        except ValueError:
            return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def _to_int(value, default: int = 0) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def probe_source(tools: FfmpegTools, path: str | Path) -> SourceInfo:
    path = Path(path)
    if not path.is_file():
        raise FfmpegError("That file does not exist.")
    data = _run_probe(tools, path)
    streams = [s for s in data.get("streams", []) if s.get("codec_type", "video") == "video"]
    if not streams:
        raise FfmpegError("No video or animation stream found in that file.")
    stream = streams[0]
    fmt = data.get("format", {}) or {}

    width = _to_int(stream.get("width"))
    height = _to_int(stream.get("height"))

    # Respect rotation metadata for phone videos (ffmpeg auto-rotates by default).
    rotation = 0.0
    for side in stream.get("side_data_list", []) or []:
        if isinstance(side, dict) and "rotation" in side:
            try:
                rotation = float(side["rotation"])
            except (TypeError, ValueError):
                pass
    tags = stream.get("tags") or {}
    if not rotation and "rotate" in tags:
        try:
            rotation = float(tags["rotate"])
        except (TypeError, ValueError):
            pass
    if int(round(abs(rotation))) % 180 == 90:
        width, height = height, width

    if width <= 0 or height <= 0:
        raise FfmpegError("Could not determine the video dimensions.")

    nb_frames = _to_int(stream.get("nb_frames")) or None
    duration = 0.0
    for value in (fmt.get("duration"), stream.get("duration")):
        try:
            duration = float(value)
            if duration > 0:
                break
        except (TypeError, ValueError):
            continue

    avg_fps = _parse_fraction(stream.get("avg_frame_rate"))
    r_fps = _parse_fraction(stream.get("r_frame_rate"))

    if 0.5 <= avg_fps <= 61:
        fps = avg_fps
    elif 0.5 <= r_fps <= 61:
        fps = r_fps
    elif nb_frames and duration > 0:
        fps = nb_frames / duration
    else:
        fps = avg_fps or r_fps or 10.0
    if fps > 60:
        fps = 60.0
    if fps <= 0:
        fps = 10.0

    if duration <= 0 and nb_frames and fps > 0:
        duration = nb_frames / fps
    if nb_frames is None and duration > 0:
        nb_frames = max(1, int(round(duration * fps)))

    try:
        size_bytes = int(fmt.get("size") or path.stat().st_size)
    except (TypeError, ValueError, OSError):
        size_bytes = path.stat().st_size

    return SourceInfo(
        path=path,
        width=width,
        height=height,
        fps=fps,
        duration=duration,
        size_bytes=size_bytes,
        nb_frames=nb_frames,
        is_gif=path.suffix.lower() == ".gif",
    )


def extract_thumbnail(
    tools: FfmpegTools, source: SourceInfo, out_path: Path, width: int = 480
) -> bool:
    """Grab one representative frame as a PNG for the source preview."""
    args = [str(tools.ffmpeg), "-y", "-hide_banner", "-loglevel", "error"]
    if not source.is_gif and source.duration > 1.0:
        seek = min(0.5, source.duration * 0.1)
        args += ["-ss", f"{seek:.3f}"]
    args += [
        "-i",
        str(source.path),
        "-map",
        "0:v:0",
        "-frames:v",
        "1",
        "-vf",
        f"scale='min({width},iw)':-2:flags=lanczos",
        "-f",
        "image2",
        "-y",
        str(out_path),
    ]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0


def _dither_filter(enabled: bool) -> str:
    return "sierra2_4a" if enabled else "none"


def build_video_filter(settings: GifSettings) -> str:
    fps_text = f"{settings.fps:.6g}"
    return (
        f"fps={fps_text},"
        f"scale={int(settings.width)}:-1:flags=lanczos,"
        "split[s0][s1];"
        f"[s0]palettegen=max_colors={int(settings.colors)}:stats_mode=diff[p];"
        f"[s1][p]paletteuse=dither={_dither_filter(settings.dither)}:diff_mode=rectangle"
    )


def encode_gif(
    tools: FfmpegTools,
    source: SourceInfo,
    settings: GifSettings,
    out_path: Path,
    duration: float | None = None,
    progress_cb=None,
    on_process=None,
    is_cancelled=None,
) -> int:
    """Encode one GIF attempt. Returns the output size in bytes."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    total_duration = source.duration if duration is None else duration

    cmd = [
        str(tools.ffmpeg),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostats",
        "-progress",
        "pipe:1",
        "-i",
        str(source.path),
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        build_video_filter(settings),
        "-loop",
        "0" if settings.loop else "-1",
        "-f",
        "gif",
        str(out_path),
    ]

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
    except OSError as exc:
        raise FfmpegError(f"Could not start ffmpeg: {exc}") from exc

    if on_process:
        on_process(proc)

    errors: list[str] = []
    last_progress = -1.0
    cancelled = False
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.strip()
            if "=" in line:
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip()
                if key in ("out_time_us", "out_time_ms") and total_duration > 0:
                    try:
                        micros = float(value)
                    except ValueError:
                        continue
                    fraction = min(0.995, max(0.0, micros / 1_000_000.0 / total_duration))
                    if progress_cb and fraction >= last_progress:
                        last_progress = fraction
                        progress_cb(fraction)
            elif line:
                errors.append(line)
                if len(errors) > 60:
                    del errors[0]
            if is_cancelled and is_cancelled():
                cancelled = True
                proc.terminate()
                break
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except OSError:
            pass

    try:
        returncode = proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        returncode = proc.wait()

    if cancelled or (is_cancelled and is_cancelled()):
        _unlink_quiet(out_path)
        raise CancelledError("Cancelled")

    if returncode != 0:
        _unlink_quiet(out_path)
        detail = "\n".join(errors[-6:]).strip()
        raise FfmpegError(detail or f"ffmpeg exited with code {returncode}.")

    if not out_path.is_file():
        raise FfmpegError("ffmpeg finished but did not produce a GIF.")
    if progress_cb:
        progress_cb(1.0)
    return out_path.stat().st_size


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass