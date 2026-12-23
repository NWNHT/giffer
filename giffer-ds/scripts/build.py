#!/usr/bin/env python3
"""Build a standalone Giffer app with PyInstaller (macOS / Windows / Linux).

Usage:
    python scripts/build.py
    python scripts/build.py --ffmpeg-dir /path/to/static/ffmpeg/bin

--ffmpeg-dir bundles ffmpeg/ffprobe from that directory into the app, so the
finished app does not need ffmpeg installed separately. Use STATIC ffmpeg
builds (evermeet.cx for macOS, gyan.dev / BtbN for Windows) so they don't
depend on Homebrew or other local libraries.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the Giffer desktop app.")
    parser.add_argument(
        "--ffmpeg-dir",
        help="Directory containing ffmpeg and ffprobe binaries to bundle into the app.",
    )
    parser.add_argument("--name", default="Giffer", help="Application name (default: Giffer).")
    args = parser.parse_args()

    try:
        import PyInstaller  # noqa: F401
        import PySide6  # noqa: F401
    except ImportError:
        print("PyInstaller and PySide6 are required. Run:")
        print(f"  {sys.executable} -m pip install -r requirements.txt pyinstaller")
        return 1

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name",
        args.name,
    ]

    if args.ffmpeg_dir:
        directory = Path(args.ffmpeg_dir).expanduser().resolve()
        suffix = ".exe" if os.name == "nt" else ""
        separator = ";" if os.name == "nt" else ":"
        for tool in ("ffmpeg", "ffprobe"):
            binary = directory / f"{tool}{suffix}"
            if not binary.is_file():
                print(f"error: {binary} not found")
                return 1
            cmd += ["--add-binary", f"{binary}{separator}giffer/bin"]

    cmd.append(str(ROOT / "run_giffer.py"))
    print("Running:", " ".join(cmd))
    completed = subprocess.run(cmd, cwd=ROOT)
    if completed.returncode != 0:
        return completed.returncode

    dist = ROOT / "dist"
    if sys.platform == "darwin":
        print(f"\nBuilt: {dist / (args.name + '.app')}")
    elif os.name == "nt":
        print(f"\nBuilt: {dist / (args.name + '.exe')}")
        print(f"Folder: {dist / args.name}")
    else:
        print(f"\nBuilt: {dist / args.name / args.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())