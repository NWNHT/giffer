"""End-to-end tests against a real ffmpeg (skipped if ffmpeg is unavailable)."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from giffer.ffmpeg_backend import encode_gif, find_ffmpeg, probe_source
from giffer.models import FitRequest, GifSettings
from giffer.solver import fit_gif

TOOLS = find_ffmpeg()
MB = 1024 * 1024


@unittest.skipUnless(TOOLS is not None, "ffmpeg/ffprobe not installed")
class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls._tmp.name)
        cls.clip = cls.dir / "clip.mp4"
        subprocess.run(
            [
                str(TOOLS.ffmpeg),
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=320x180:rate=10:duration=1.2",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-preset",
                "ultrafast",
                str(cls.clip),
            ],
            check=True,
            capture_output=True,
        )
        cls.source = probe_source(TOOLS, cls.clip)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_probe_reports_metadata(self):
        self.assertEqual(self.source.width, 320)
        self.assertEqual(self.source.height, 180)
        self.assertAlmostEqual(self.source.fps, 10.0, places=2)
        self.assertAlmostEqual(self.source.duration, 1.2, places=1)
        self.assertFalse(self.source.is_gif)

    def test_loop_flag_controls_netscape_extension(self):
        loop_path = self.dir / "loop.gif"
        once_path = self.dir / "once.gif"
        base = dict(width=160, fps=8, colors=32, dither=False)
        encode_gif(TOOLS, self.source, GifSettings(loop=True, **base), loop_path)
        encode_gif(TOOLS, self.source, GifSettings(loop=False, **base), once_path)
        self.assertIn(b"NETSCAPE", loop_path.read_bytes())
        self.assertNotIn(b"NETSCAPE", once_path.read_bytes())
        info = probe_source(TOOLS, once_path)
        self.assertEqual(info.width, 160)

    def test_fit_reaches_size_target(self):
        target = 40 * 1024
        req = FitRequest(
            target_bytes=target,
            max_width=320,
            min_width=64,
            max_fps=10,
            min_fps=2,
            max_colors=128,
            min_colors=8,
            dither=True,
            loop=True,
            priority="balanced",
        )
        with tempfile.TemporaryDirectory() as tmp:
            def encode(settings, out_path, progress_cb):
                return encode_gif(
                    TOOLS,
                    self.source,
                    settings,
                    out_path,
                    progress_cb=progress_cb,
                )

            result = fit_gif(self.source, req, Path(tmp), encode)
            self.assertTrue(result.ok, "expected the solver to fit the small target")
            self.assertLessEqual(result.best.size_bytes, target)
            self.assertTrue(result.best.path.is_file())
            info = probe_source(TOOLS, result.best.path)
            self.assertGreater(info.width, 0)

    def test_impossible_target_reports_failure_and_keeps_best(self):
        req = FitRequest(
            target_bytes=1,
            max_width=320,
            min_width=320,
            max_fps=10,
            min_fps=10,
            max_colors=128,
            min_colors=128,
            dither=True,
            loop=True,
            priority="balanced",
        )
        with tempfile.TemporaryDirectory() as tmp:
            def encode(settings, out_path, progress_cb):
                return encode_gif(TOOLS, self.source, settings, out_path)

            result = fit_gif(self.source, req, Path(tmp), encode)
            self.assertFalse(result.ok)
            self.assertTrue(result.best.path.is_file())
            self.assertGreater(result.best.size_bytes, 1)


if __name__ == "__main__":
    unittest.main()