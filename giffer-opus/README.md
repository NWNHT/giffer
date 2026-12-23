# giffer

Shrinks GIFs and videos to fit under a size limit (5 MB by default). Output is GIF or MP4.
Runs on macOS and Windows. ffmpeg is bundled, so there's nothing else to install.

One-shot with Claude Code with this prompt:

I would like to make a simple application that can run on windows or macos that I can put a gif or mp4(or maybe other video file) into and have it downsize it, likely with the goal to get it below 5 mb.  I think that my goal for the gifs may be different, so I would want toggles/sliders/controls to set the level of resolution/framerate/quality/etc. that I'm willing to sacrifice(or will have to sacrifice) in order to achieve that.  I would also like a checkbox for looping or not.  I would like this to be a gui or maybe tui, but it would have to be good.  Then give me the option to save the gif somewhere.  Maybe also be able to save a certain "profile" or two for the quality to preserve/sacrifice?  I imagine using ffmpeg on the backend would be best.

## Run

Install [uv](https://docs.astral.sh/uv/), then from this folder:

    uv run giffer

## Build a standalone app

    uv run build.py

This makes `dist/giffer.app` on macOS or `dist\giffer\giffer.exe` on Windows (keep the
whole folder together). PyInstaller can't cross-compile, so build on each OS you need.
The builds aren't signed for distribution; other people's machines will warn on first launch.

## How it works

Each slider has two handles: what you'd like, and the lowest you'd accept. giffer tries
the best settings first, then encodes repeatedly to find the least sacrifice that fits.
Put both handles together to lock a value. "Give up first" picks what gets spent before
the rest. If even the lowest settings are too big, you get that smallest version and a note.

Untick "Keep it under" to use fixed settings with no size limit.

- 1 MB means 1,000,000 bytes.
- Looping is a GIF feature. MP4 files can't carry it; the player or site decides.
- Profiles are saved per user, not in this folder.
- Set `GIFFER_FFMPEG` to use a different ffmpeg binary.

## Test

    uv run pytest
