# Giffer

A small cross-platform desktop app (macOS / Windows) that turns a GIF or video into a GIF
under a size budget — say 5 MB — while letting you decide which quality axis to give up first.

- Drop in a **GIF, MP4, MOV, WebM, MKV, AVI**, etc.
- Set a **target size** in MB.
- Control the ceiling and floor for **resolution**, **frame rate**, and **color count**.
- Choose what to **sacrifice first**: frame rate (keep detail), resolution (keep motion),
  color depth, or a balanced split.
- Toggle **dithering** and **Loop forever** (off = the GIF plays once and stops).
- Watch an **animated preview** of the finished GIF, then **save it wherever you like**.
- Save your favorite combination of settings as a **reusable profile**.
- Powered by **ffmpeg** (`palettegen`/`paletteuse` two-pass GIF encoding).

One-shot with Deepseek 4.1 Flash(12-14) with the prompt below.  There is also a version I built with Opus 5.6.

I would like to make a simple application that can run on windows or macos that I can put a gif or mp4(or maybe other video file) into and have it downsize it, likely with the goal to get it below 5 mb. I think that my goal for the gifs may be different, so I would want toggles/sliders/controls to set the level of resolution/framerate/quality/etc. that I'm willing to sacrifice(or will have to sacrifice) in order to achieve that. I would also like a checkbox for looping or not. I would like this to be a gui or maybe tui, but it would have to be good. Then give me the option to save the gif somewhere. Maybe also be able to save a certain "profile" or two for the quality to preserve/sacrifice? I imagine using ffmpeg on the backend would be best.


![Giffer](docs/screenshot.png)

## Requirements

- **Python 3.10+**
- **ffmpeg and ffprobe** available either on your `PATH` or in a common install location
  (the app also has a **Locate ffmpeg…** button if it can't find them):
  - macOS: `brew install ffmpeg`
  - Windows: `winget install Gyan.FFmpeg` (or download from <https://www.gyan.dev/ffmpeg/builds/>)

## Run it

```bash
# from the project folder
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m giffer
```

Install as a command with `pip install -e .` then run `giffer` (or use `python run_giffer.py`).

## Using Giffer

1. **Load a file** — drag it onto the window (or the source box), or click to browse.
2. **Pick a profile** or tweak the controls:
   - **Target size** — hard budget the fitter aims for.
   - **Resolution: Start / Floor** — maximum width and the smallest width allowed.
   - **Frame rate: Start / Floor** — maximum fps and the lowest fps allowed.
   - **Colors: Start / Floor** — starting palette size and smallest palette allowed
     (GIF palettes are 8–256 colors; the meaningful steps are 8/16/32/64/128/256).
   - **Sacrifice first** — what gets reduced first when the file is too large.
   - **Loop forever** — on: infinite loop; off: plays once (`-loop -1`).
   - **Dithering** — on: smoother gradients, bigger file; off: smaller, more banding.
   - Any manual tweak puts the current settings in a *modified* state; loading another file
     keeps your tweaks (clamped to the new source). Unmodified profile defaults are
     re-applied per file so profile ceilings adjust to each source.
3. **Press Fit GIF** (or `Ctrl/Cmd+Enter`). Giffer encodes a first attempt at your start
   settings and, if it's over budget, walks the settings down according to your sacrifice
   order and floors until the GIF fits. Progress, pass count, and Cancel are shown while it
   works.
4. **Preview** the animated result and check the stats line (actual size, resolution, fps,
   colors, number of passes).
5. **Save GIF…** (`Ctrl/Cmd+S`) writes the result wherever you choose. **Show in folder**
   appears after saving.

If the target can't be reached without crossing your floors, Giffer tells you and still lets
you preview and save the smallest attempt it managed (or you can lower a floor / raise the
target and fit again).

### Built-in profiles

| Profile | Sacrifices first | Defaults (start → floor) |
| --- | --- | --- |
| **Balanced** | evenly across fps, colors and resolution | 720 px, 15 fps, 256 colors → 160 px / 6 fps / 16 |
| **Keep Detail** | frame rate | 960 px, 12 fps, 256 colors → 320 px / 4 fps / 32 |
| **Keep Motion** | resolution | 640 px, 20 fps, 256 colors → 200 px / 12 fps / 32 |
| **Tiny** | evenly, with dithering off | 480 px, 12 fps, 128 colors → 120 px / 5 fps / 16 |

**Save as profile…** stores the current target and all controls (including loop and dithering)
under a custom name. Custom profiles show with a `★`, persist across restarts, and can be
deleted. They live in:

- macOS: `~/Library/Application Support/Giffer/profiles.json`
- Windows: `%APPDATA%\Giffer\profiles.json`
- Linux: `~/.config/Giffer/profiles.json`

Set `GIFFER_CONFIG_DIR` to relocate config (handy for testing).

### How the fitting works

Each attempt is a full two-pass GIF encode:
`fps → scale → palettegen (max N colors, diff stats) → paletteuse (dither, diff_mode=rectangle)`.

The solver estimates how much each knob shrinks the file and repeatedly re-encodes:

- **Prioritized modes** move only one axis per pass — e.g. *Sacrifice first: Resolution* keeps
  frame rate and colors intact while shrinking width toward its floor. When an axis hits its
  floor, the next axis in the order takes over; dithering is the last thing turned off.
- **Balanced** scales frame rate, palette depth, and width together.
- The final output is always verified against the target by actual file size, and the encoded
  GIF is never larger than the target when a fit is reported.

## Keyboard shortcuts

| Action | macOS | Windows/Linux |
| --- | --- | --- |
| Open file | ⌘O | Ctrl+O |
| Fit GIF | ⌘↩ | Ctrl+Enter |
| Save GIF | ⌘S | Ctrl+S |
| Quit | ⌘Q | Ctrl+Q |

## Build a standalone app (no Python install for users)

```bash
pip install -r requirements.txt pyinstaller
python scripts/build.py
```

This produces `dist/Giffer.app` on macOS or `dist/Giffer.exe` (plus a folder) on Windows.
By default the app uses ffmpeg from the system/PATH. To embed ffmpeg so the app is fully
self-contained, pass a directory with **static** `ffmpeg` and `ffprobe` binaries:

```bash
python scripts/build.py --ffmpeg-dir /path/to/ffmpeg/bin
```

(Homebrew/Chocolatey binaries are dynamically linked against local libraries; for bundling
use static builds such as evermeet.cx for macOS or gyan.dev/BtbN for Windows.)

## Tests

```bash
source .venv/bin/activate
python -m unittest discover -s tests -v
```

- `tests/test_solver.py` — fitting logic, priorities, floors, cleanup (pure Python).
- `tests/test_integration.py` — real ffmpeg encode, loop flag, target fitting; skipped if
  ffmpeg isn't installed.

## Project layout

```
giffer/
  gui.py              PySide6 main window, preview, profiles, save flow
  widgets.py          custom widgets (sliders, toggles, drop zone) + theme
  worker.py           background QThread wrapping the solver/encoder
  solver.py           adaptive size-fitting logic
  ffmpeg_backend.py   ffmpeg discovery, probing, thumbnails, GIF encoding
  profiles.py         built-in profiles + JSON persistence for custom ones
  paths.py            per-platform config/session folders
  models.py           shared dataclasses
tests/                unit + integration tests
scripts/build.py      PyInstaller build helper
run_giffer.py         script entry point
```

## Notes / limitations

- Output is **GIF only** (the point is fitting GIFs under size limits). Audio is dropped.
- No trimming or cropping UI; the whole input is encoded. For long videos, fitting may take
  several full passes — watch the progress bar and use **Cancel** if needed.
- "MB" means MiB (1,048,576 bytes), matching how upload limits and file managers usually
  report sizes.
- Very small targets can hit your floors; lower a floor or use a profile with more headroom.
- HDR video is converted without tone mapping; colors may look washed out.
