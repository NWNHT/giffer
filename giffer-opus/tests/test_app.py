"""Drives the real window end to end, without showing it."""

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog

from giffer.app import Window, style
from giffer.engine import probe
from giffer.widgets import RangeSlider
from test_engine import media  # noqa: F401  (fixture)


@pytest.fixture(scope="session")
def app():
    app = QApplication.instance() or QApplication([])
    style(app)
    return app


@pytest.fixture
def window(app, tmp_path):
    w = Window(tmp_path / "cfg", QSettings(str(tmp_path / "p.ini"), QSettings.Format.IniFormat))
    w.show()
    yield w
    w.close()


def wait(condition, timeout=30):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        QApplication.processEvents()
        time.sleep(0.01)


def shot(window, name):
    folder = os.environ.get("GIFFER_SHOTS")
    if folder:
        QApplication.processEvents()
        window.grab().save(f"{folder}/{name}.png")


def test_convert_and_save(window, media, tmp_path):  # noqa: F811
    shot(window, "empty")
    window.open_file(str(media / "clip.mp4"))
    wait(lambda: not window.original._image.isNull())
    window.target.setValue(1.0)
    window._edited()
    assert window.profiles.currentText() == ""  # no longer matches the preset
    window.convert_button.click()
    assert window.convert_button.text() == "Cancel" and not window.open_button.isEnabled()
    wait(lambda: window.thread_ is None)
    assert window.result.fits, window.status.text()
    wait(lambda: not window.preview._image.isNull())
    shot(window, "result")
    out = tmp_path / "saved.gif"
    window.save_to(str(out))
    assert out.stat().st_size == window.result.size <= 1_000_000


def test_mp4_out_of_reach_then_cancel(window, media):  # noqa: F811
    window.open_file(str(media / "in.gif"))
    window.mp4_button.click()
    window.target.setValue(0.1)
    window.quality.setValues((95, 100))
    window.edge.setValues((3840, 3840))
    window.convert_button.click()
    wait(lambda: window.thread_ is None)
    assert not window.result.fits and "smallest" in window.status.text()
    wait(lambda: not window.preview._image.isNull())
    shot(window, "mp4")
    window.convert_button.click()
    window.convert_button.click()
    wait(lambda: window.thread_ is None)
    assert window.status.text() == "Cancelled."
    assert window.result and os.path.exists(window.result.path)  # old one survives


def test_trim_controls(window, media):  # noqa: F811
    window.open_file(str(media / "clip.mp4"))
    window.trim_start.setValue(1.0)
    window.trim_end.setValue(2.0)
    assert window.trim.values() == (10, 20)
    window.fit.setChecked(False)
    window.convert_button.click()
    wait(lambda: window.thread_ is None)
    assert probe(window.result.path).duration == pytest.approx(1, abs=0.15)


def test_bad_file(window, tmp_path):
    bad = tmp_path / "x.txt"
    bad.write_text("no")
    window.open_file(str(bad))
    assert "Couldn't open" in window.status.text() and window.info is None


def test_profile_buttons(window, monkeypatch):
    window.loop.setChecked(False)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Mine", True))
    window.save_profile()
    assert window.profiles.currentText() == "Mine" and window.profile_delete.isEnabled()
    window.profiles.setCurrentText("MP4 · Balanced")
    window._profile_picked(0)
    assert window.mp4_button.isChecked()
    window.profiles.setCurrentText("Mine")
    window._profile_picked(0)
    assert window.gif_button.isChecked() and not window.loop.isChecked()


def test_every_builtin_survives_the_controls(window):
    """Each preset's values must sit on slider stops, or it'd show as unsaved."""
    for name in window.store.names():
        window.apply(window.store.get(name))
        assert window.settings() == window.store.get(name), name


def test_range_slider_handles(app):
    s = RangeSlider(11)
    s.resize(220, 24)
    s.show()

    def click(v):
        QTest.mouseClick(s, Qt.MouseButton.LeftButton, pos=QPoint(round(s._x(v)), 12))

    click(3)
    click(8)
    assert s.values() == (3, 8)
    QTest.keyClick(s, Qt.Key.Key_Right)
    assert s.values() == (3, 9)
    s.setValues(10, 10)
    click(10)
    QTest.keyClick(s, Qt.Key.Key_Left)
    assert s.values() == (9, 10)
