import subprocess
import threading
from dataclasses import replace

import pytest

from giffer.engine import (
    MB, Cancelled, EncodeError, Encoder, Settings, ffmpeg_path, parse_probe, plan, probe,
)  # fmt: skip
from giffer.profiles import BUILTIN, ProfileStore


def make(path, *args):
    subprocess.run([ffmpeg_path(), "-v", "error", "-y", *args, str(path)], check=True)
    return path


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("média files")  # spaces and non-ASCII on purpose
    clip = make(
        d / "clip.mp4",
        "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=3",
        "-f", "lavfi", "-i", "sine=d=3",
        "-vf", "noise=alls=10:allf=t", "-pix_fmt", "yuv420p",
    )  # fmt: skip
    make(d / "in.gif", "-i", str(clip), "-vf", "fps=20,scale=320:-2")
    make(d / "rot.mp4", "-display_rotation", "90", "-i", str(clip), "-c", "copy")
    make(
        d / "hdr.mp4", "-i", str(clip), "-t", "1", "-vf",
        "setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc,"
        "format=yuv420p10le", "-c:v", "libx265", "-x265-params", "log-level=error",
        "-color_primaries", "bt2020", "-color_trc", "arib-std-b67",
        "-colorspace", "bt2020nc",
    )  # fmt: skip
    return d


def run(media, tmp_path, name, settings, **kw):
    return Encoder(probe(media / name), settings, tmp_path, **kw).run()


def test_probe(media):
    clip = probe(media / "clip.mp4")
    assert (clip.width, clip.height, clip.fps) == (640, 360, 30)
    assert clip.duration == pytest.approx(3, abs=0.1)
    assert clip.has_audio and not clip.is_gif and not clip.is_hdr
    rot = probe(media / "rot.mp4")
    assert (rot.width, rot.height) == (360, 640)
    assert probe(media / "in.gif").is_gif
    assert probe(media / "hdr.mp4").is_hdr


def test_probe_rejects_non_video(tmp_path):
    bad = tmp_path / "notes.txt"
    bad.write_text("hello")
    with pytest.raises(EncodeError):
        probe(bad)


def test_probe_anamorphic_and_kilo_rates():
    text = (
        "  Duration: 00:01:02.50, start: 0\n"
        "  Stream #0:0: Video: mpeg2video, yuv420p, 720x576 [SAR 64:45 DAR 16:9],"
        " 25 fps, 25 tbr, 90k tbn\n"
    )
    info = parse_probe(text, "x", 1)
    assert (info.width, info.height, info.duration) == (1024, 576, 62.5)


def test_plan_respects_limits_and_source(media):
    info = probe(media / "clip.mp4")
    s = Settings(edge=(200, 1920), fps=(10, 60), colors=(32, 256))
    top, bottom = plan(info, s, 0), plan(info, s, 1)
    assert (top.width, top.height, top.fps, top.colors) == (640, 360, 30, 256)
    assert (bottom.width, bottom.fps, bottom.colors) == (200, 10, 32)


def test_priority_is_spent_first(media):
    info = probe(media / "clip.mp4")
    half = plan(info, Settings(edge=(200, 640), fps=(10, 30), priority="fps"), 0.5)
    assert half.fps == 10 and half.width == 640 and half.colors == 256


@pytest.mark.parametrize("name", ["clip.mp4", "in.gif", "rot.mp4", "hdr.mp4"])
@pytest.mark.parametrize("fmt", ["gif", "mp4"])
def test_fits_target(media, tmp_path, name, fmt):
    s = Settings(fmt=fmt, target_mb=0.4, edge=(100, 640), fps=(5, 30),
                 colors=(8, 256), quality=(5, 95))  # fmt: skip
    info = probe(media / name)
    r = run(media, tmp_path, name, s)
    assert r.fits and r.size <= 0.4 * MB
    out = probe(r.path)
    assert (out.width, out.height) == (r.params.width, r.params.height)
    assert out.duration == pytest.approx(info.duration, abs=0.25)


def test_fit_uses_most_of_the_budget(media, tmp_path):
    s = Settings(target_mb=0.8, edge=(100, 640), fps=(5, 30), colors=(8, 256))
    r = run(media, tmp_path, "clip.mp4", s)
    assert 0.75 * 0.8 * MB <= r.size <= 0.8 * MB


def test_unreachable_target_returns_smallest(media, tmp_path):
    s = Settings(target_mb=0.05, edge=(600, 640), fps=(25, 30), colors=(200, 256))
    r = run(media, tmp_path, "clip.mp4", s)
    assert not r.fits and r.params.width == 600
    assert probe(r.path).duration == pytest.approx(3, abs=0.2)


@pytest.mark.parametrize("loop", [True, False])
def test_loop_flag(media, tmp_path, loop):
    s = Settings(fit=False, edge=(100, 160), loop=loop)
    r = run(media, tmp_path, "in.gif", s)
    with open(r.path, "rb") as f:
        assert (b"NETSCAPE2.0" in f.read()) is loop


@pytest.mark.parametrize("name", ["clip.mp4", "in.gif"])
@pytest.mark.parametrize("fmt", ["gif", "mp4"])
def test_trim(media, tmp_path, name, fmt):
    s = Settings(fmt=fmt, fit=False, edge=(100, 160))
    r = run(media, tmp_path, name, s, start=1.0, end=2.0)
    assert probe(r.path).duration == pytest.approx(1, abs=0.15)


@pytest.mark.parametrize("audio", [True, False])
def test_audio_toggle(media, tmp_path, audio):
    s = Settings(fmt="mp4", fit=False, edge=(100, 160), audio=audio)
    assert probe(run(media, tmp_path, "clip.mp4", s).path).has_audio is audio


def test_cancel(media, tmp_path):
    enc = Encoder(probe(media / "clip.mp4"), Settings(), tmp_path)
    threading.Timer(0.1, enc.cancel).start()
    with pytest.raises(Cancelled):
        enc.run()


def test_profiles_round_trip(tmp_path):
    store = ProfileStore(tmp_path / "sub" / "profiles.json")
    mine = replace(Settings(), target_mb=8.0, edge=(200, 640), loop=False)
    store.save("Mine", mine)
    again = ProfileStore(store.path)
    assert again.get("Mine") == mine
    assert again.names() == [*BUILTIN, "Mine"]
    again.delete("Mine")
    assert "Mine" not in ProfileStore(store.path).names()


def test_profiles_survive_garbage(tmp_path):
    f = tmp_path / "p.json"
    f.write_text('{"a": {"fmt": "exe", "edge": ["x", 2], "target_mb": -1}, "b": 3}')
    assert ProfileStore(f).get("a") == Settings()
    f.write_text("not json")
    assert ProfileStore(f).names() == list(BUILTIN)
