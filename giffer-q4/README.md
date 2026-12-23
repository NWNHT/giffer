# Giffer-Q4

A small cross-platform (Windows / macOS / Linux) tool for shrinking GIF and MP4
files — e.g. to get a GIF under 5 MB — with full control over what you're
willing to sacrifice: resolution, framerate, quality, and target size.

Runs as a terminal UI (TUI) or headless from the command line. Powered by
[ffmpeg](https://ffmpeg.org) under the hood.

## Requirements

- **ffmpeg + ffprobe on your PATH**
  - macOS: `brew install ffmpeg`
  - Windows: `winget install Gyan.FFmpeg` (or download from ffmpeg.org and add to PATH)
- A terminal that supports 256 colors (Windows Terminal, iTerm, Terminal.app, …)

## Build from source

Requires [Rust](https://rustup.rs):

```sh
cargo build --release
# binary: target/release/giffer-q4  (target/release/giffer-q4.exe on Windows)
```

To run on Windows/macOS without building: install Rust on the target machine
and `cargo install --path .`, or ship the single release binary.

## Usage

### TUI mode

```sh
giffer-q4                 # start empty, type a path into the Input field
giffer-q4 path/to/file.gif   # start with a file loaded
```

Controls:

| Key | Action |
|---|---|
| `Tab` / `Shift+Tab` | move between controls |
| `←` `→` `↑` `↓` | adjust sliders / move cursor in text fields |
| `Space` / `Enter` | toggle checkbox, or run CONVERT |
| `o` | convert with current settings |
| `f` | cycle output format (GIF / MP4) |
| `a` | toggle auto-fit (shrink until under target size) |
| `l` | toggle GIF looping |
| `P` | profiles menu — save/load/delete quality presets |
| `r` | reveal the output in your file manager |
| `?` or `h` | help |
| `q` / `Ctrl+C` | quit |

The output path defaults to `<input>_giffer.<ext>` next to the input file;
edit the Output field to save somewhere else.

### Headless mode

```sh
giffer-q4 convert input.gif --target-mb 5
giffer-q4 convert input.mp4 --format mp4 --target-mb 5
giffer-q4 convert input.gif --scale 50 --fps 10 --quality 6 --no-loop --out ~/Desktop/tiny.gif
```

Options: `--out PATH`, `--format gif|mp4`, `--scale 5-100`, `--fps 1-60`,
`--quality 1-10`, `--target-mb 1-128`, `--no-auto-fit`, `--no-loop`.

## How the settings map to ffmpeg

**GIF** (two-pass, palettegen/paletteuse):
- *Resolution* scales the frame (Lanczos, aspect preserved).
- *Frame rate* sets the output fps.
- *Quality* sets the palette size (2–255 colors) and dithering:
  low = few colors + no dither, high = 255 colors + Floyd–Steinberg.
- *Loop* writes the NETSCAPE looping extension (on) or plays once (off).
- *Auto-fit* re-encodes at progressively lower resolution until the file is
  under the target size (GIFs can't be bitrate-capped, so resolution is the
  lever).

**MP4** (H.264 + AAC):
- *Quality* maps to CRF 17 (near-lossless) … 35 (worst).
- *Auto-fit* instead fixes the video bitrate to
  `(target_size − audio) / duration` with a tight VBV so the result lands
  under the target size.
- Audio is kept at 96 kb/s if the source has any.

**Profiles** are stored as JSON in your config directory:
- macOS: `~/Library/Application Support/giffer-q4/profiles.json`
  (or `~/.config/giffer-q4/profiles.json` depending on the `dirs` crate)
- Windows: `%APPDATA%\giffer-q4\profiles.json`

## Notes

- Auto-fit for GIF is iterative: each retry re-encodes, so a hard target on a
  big file can take a minute or two. The progress panel shows each attempt.
- Exit codes (headless): `0` success, `1` error, `2` finished but above target.
