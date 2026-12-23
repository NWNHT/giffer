import math
import tempfile
import unittest
from pathlib import Path

from giffer.models import FitRequest, GifSettings, SourceInfo
from giffer.solver import degrade, fit_gif, initial_settings

MB = 1024 * 1024


def make_source(width=1280, height=720, fps=30.0, duration=10.0):
    return SourceInfo(
        path=Path("dummy.mp4"),
        width=width,
        height=height,
        fps=fps,
        duration=duration,
        size_bytes=12345678,
        nb_frames=int(fps * duration),
    )


def make_req(**overrides):
    values = dict(
        target_bytes=5 * MB,
        max_width=1280,
        min_width=160,
        max_fps=30.0,
        min_fps=4.0,
        max_colors=256,
        min_colors=8,
        dither=True,
        loop=True,
        priority="balanced",
    )
    values.update(overrides)
    return FitRequest(**values)


def model_size(settings: GifSettings) -> int:
    """Smooth stand-in for GIF size used to exercise the fitting loop."""
    base = 22 * MB
    size = base * (settings.width / 1280.0) ** 1.5
    size *= settings.fps / 30.0
    size *= math.log2(settings.colors) / 8.0
    size *= 0.88 if not settings.dither else 1.0
    return max(1, int(size))


class SolverUnitTests(unittest.TestCase):
    def test_initial_settings_clamped_to_source(self):
        src = make_source(width=300, height=200, fps=8.0)
        req = make_req(max_width=720, min_width=160, max_fps=15, min_fps=6, max_colors=256)
        settings = initial_settings(src, req)
        self.assertEqual(settings.width, 300)
        self.assertEqual(settings.fps, 8.0)
        self.assertEqual(settings.colors, 256)

    def test_initial_settings_colors_floor(self):
        src = make_source()
        req = make_req(max_colors=128, min_colors=64)
        settings = initial_settings(src, req)
        self.assertEqual(settings.colors, 128)
        # Inconsistent request (floor above ceiling) clamps to the ceiling.
        req = make_req(max_colors=64, min_colors=128)
        settings = initial_settings(src, req)
        self.assertEqual(settings.colors, 64)

    def test_degrade_returns_none_when_everything_at_floor(self):
        settings = GifSettings(width=160, fps=4, colors=8, dither=False, loop=True)
        req = make_req(min_width=160, min_fps=4, min_colors=8)
        self.assertIsNone(degrade(settings, 5.0, req))

    def test_degrade_turns_off_dither_last(self):
        settings = GifSettings(width=160, fps=4, colors=8, dither=True, loop=True)
        req = make_req(min_width=160, min_fps=4, min_colors=8, priority="fps")
        nxt = degrade(settings, 2.0, req)
        self.assertIsNotNone(nxt)
        self.assertFalse(nxt.dither)
        self.assertEqual(nxt.width, 160)
        self.assertEqual(nxt.fps, 4)
        self.assertEqual(nxt.colors, 8)

    def test_degrade_never_crosses_floors(self):
        settings = GifSettings(width=400, fps=12, colors=256, dither=True, loop=True)
        req = make_req(min_width=320, min_fps=10, min_colors=128, priority="balanced")
        nxt = degrade(settings, 50.0, req)
        self.assertIsNotNone(nxt)
        self.assertGreaterEqual(nxt.width, 320)
        self.assertGreaterEqual(nxt.fps, 10)
        self.assertGreaterEqual(nxt.colors, 128)

    def test_priority_fps_reduces_fps_only_first(self):
        settings = GifSettings(width=1280, fps=30, colors=256, dither=True, loop=True)
        req = make_req(priority="fps", min_fps=2)
        nxt = degrade(settings, 1.8, req)
        self.assertLess(nxt.fps, 30)
        self.assertEqual(nxt.width, 1280)
        self.assertEqual(nxt.colors, 256)
        self.assertTrue(nxt.dither)

    def test_priority_width_reduces_width_only_first(self):
        settings = GifSettings(width=1280, fps=30, colors=256, dither=True, loop=True)
        req = make_req(priority="width", min_width=100)
        nxt = degrade(settings, 1.8, req)
        self.assertLess(nxt.width, 1280)
        self.assertEqual(nxt.fps, 30)
        self.assertEqual(nxt.colors, 256)
        self.assertTrue(nxt.dither)

    def test_priority_colors_reduces_colors_only_first(self):
        settings = GifSettings(width=1280, fps=30, colors=256, dither=True, loop=True)
        req = make_req(priority="colors", min_colors=8)
        nxt = degrade(settings, 1.8, req)
        self.assertLess(nxt.colors, 256)
        self.assertEqual(nxt.fps, 30)
        self.assertEqual(nxt.width, 1280)
        self.assertTrue(nxt.dither)

    def test_fit_reaches_target_for_each_priority(self):
        src = make_source()
        for priority in ("balanced", "fps", "colors", "width"):
            for target_mb in (5, 2, 0.8):
                req = make_req(
                    target_bytes=int(target_mb * MB),
                    max_width=720,
                    min_width=120,
                    max_fps=15,
                    min_fps=2,
                    max_colors=256,
                    min_colors=8,
                    priority=priority,
                )
                with tempfile.TemporaryDirectory() as tmp:
                    def encode(settings, out_path, cb):
                        cb(1.0)
                        Path(out_path).write_bytes(b"GIF89a")
                        return model_size(settings)

                    result = fit_gif(src, req, Path(tmp), encode)
                    self.assertTrue(result.ok, f"{priority} {target_mb}MB")
                    self.assertLessEqual(result.best.size_bytes, int(target_mb * MB))
                    s = result.best.settings
                    self.assertGreaterEqual(s.width, req.min_width)
                    self.assertGreaterEqual(s.fps, req.min_fps)
                    self.assertGreaterEqual(s.colors, req.min_colors)
                    self.assertTrue(Path(result.best.path).is_file())

    def test_fit_respects_priority_fps(self):
        src = make_source()
        req = make_req(
            target_bytes=12 * MB,
            max_width=1280,
            min_width=320,
            max_fps=30,
            min_fps=2,
            max_colors=256,
            min_colors=32,
            priority="fps",
        )
        with tempfile.TemporaryDirectory() as tmp:
            def encode(settings, out_path, cb):
                Path(out_path).write_bytes(b"GIF89a")
                return model_size(settings)

            result = fit_gif(src, req, Path(tmp), encode)
        self.assertTrue(result.ok)
        # Frame rate should absorb the cut before resolution or colors move.
        self.assertLess(result.best.settings.fps, 30)
        self.assertEqual(result.best.settings.width, 1280)
        self.assertEqual(result.best.settings.colors, 256)

    def test_fit_reports_failure_at_floors(self):
        src = make_source()
        req = make_req(
            target_bytes=1,
            max_width=320,
            min_width=320,
            max_fps=10,
            min_fps=10,
            max_colors=64,
            min_colors=64,
            dither=True,
        )
        with tempfile.TemporaryDirectory() as tmp:
            def encode(settings, out_path, cb):
                Path(out_path).write_bytes(b"GIF89a")
                return model_size(settings)

            result = fit_gif(src, req, Path(tmp), encode)
            self.assertFalse(result.ok)
            self.assertEqual(result.reason, "limits")
            self.assertEqual(result.best.settings.width, 320)
            self.assertEqual(result.best.settings.fps, 10)
            self.assertEqual(result.best.settings.colors, 64)
            self.assertLessEqual(len(result.attempts), 3)
            self.assertTrue(Path(result.best.path).is_file())

    def test_cleanup_keeps_only_best_attempt(self):
        src = make_source()
        req = make_req(target_bytes=8 * MB, priority="fps")
        with tempfile.TemporaryDirectory() as tmp:
            def encode(settings, out_path, cb):
                Path(out_path).write_bytes(b"GIF89a")
                return model_size(settings)

            result = fit_gif(src, req, Path(tmp), encode)
            self.assertTrue(result.ok)
            remaining = list(Path(tmp).iterdir())
            self.assertEqual(remaining, [result.best.path])


if __name__ == "__main__":
    unittest.main()