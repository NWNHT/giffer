"""Build a standalone app for the OS this runs on: `uv run build.py`."""

import PyInstaller.__main__

PyInstaller.__main__.run([
    "giffer/__main__.py",
    "--name=giffer",
    "--windowed",
    "--noconfirm",
    "--clean",
    "--collect-data=imageio_ffmpeg",  # the ffmpeg binary
])
