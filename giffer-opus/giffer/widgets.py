"""Custom widgets: a two-handled slider and a GIF/video preview."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QMovie, QPainter, QPainterPath, QPalette
from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
from PySide6.QtWidgets import QSizePolicy, QWidget

ACCENT = QColor("#ff7a3d")
TRACK = QColor("#3a3d45")
HANDLE = QColor("#f4f4f5")


class RangeSlider(QWidget):
    """Slider over integer positions 0..count-1 with a low and a high handle."""

    changed = Signal(int, int)
    handleMoved = Signal(int)  # position of the handle the user just moved

    R = 8

    def __init__(self, count: int = 2):
        super().__init__()
        self._count = max(2, count)
        self._lo, self._hi = 0, self._count - 1
        self._single = False
        self._active = "hi"
        self._dragging = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:
        return QSize(180, 2 * self.R + 8)

    minimumSizeHint = sizeHint

    def values(self) -> tuple[int, int]:
        return self._lo, self._hi

    def setCount(self, count: int) -> None:
        self._count = max(2, count)
        self._lo, self._hi = 0, self._count - 1
        self.update()

    def setValues(self, lo: int, hi: int) -> None:
        """Set both handles without emitting signals."""
        top = self._count - 1
        self._lo, self._hi = sorted((max(0, min(lo, top)), max(0, min(hi, top))))
        self.update()

    def setSingle(self, single: bool) -> None:
        """Hide the low handle, leaving an ordinary slider."""
        self._single = single
        self._active = "hi" if single else self._active
        self.update()

    def _x(self, value: int) -> float:
        usable = self.width() - 2 * self.R - 4
        return self.R + 2 + usable * value / (self._count - 1)

    def _value_at(self, x: float) -> int:
        usable = max(1, self.width() - 2 * self.R - 4)
        raw = round((x - self.R - 2) / usable * (self._count - 1))
        return max(0, min(self._count - 1, raw))

    def _move(self, value: int) -> None:
        before = self.values()
        value = max(0, min(self._count - 1, value))
        if self._active == "lo":
            self._lo = min(value, self._hi)
        else:
            self._hi = value if self._single else max(value, self._lo)
            self._lo = min(self._lo, self._hi)
        if self.values() != before:
            self.update()
            self.changed.emit(self._lo, self._hi)
            self.handleMoved.emit(self._lo if self._active == "lo" else self._hi)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        x = event.position().x()
        lo_x, hi_x = self._x(self._lo), self._x(self._hi)
        if self._single:
            self._active = "hi"
        elif self._lo == self._hi:  # stacked: pull whichever way was clicked
            at_top = self._hi == self._count - 1
            self._active = "lo" if x < hi_x or at_top else "hi"
        else:
            self._active = "lo" if abs(x - lo_x) < abs(x - hi_x) else "hi"
        self._dragging = True
        self._move(self._value_at(x))
        self.update()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self._move(self._value_at(event.position().x()))

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False

    def keyPressEvent(self, event) -> None:
        step = {
            Qt.Key.Key_Left: -1, Qt.Key.Key_Down: -1,
            Qt.Key.Key_Right: 1, Qt.Key.Key_Up: 1,
        }.get(event.key())  # fmt: skip
        if step:
            self._move((self._lo if self._active == "lo" else self._hi) + step)
        elif event.key() == Qt.Key.Key_Space and not self._single:
            self._active = "hi" if self._active == "lo" else "lo"
            self.update()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.35)
        y = self.height() / 2
        left, right = self._x(0), self._x(self._count - 1)
        start = left if self._single else self._x(self._lo)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(TRACK)
        p.drawRoundedRect(QRectF(left, y - 2, right - left, 4), 2, 2)
        p.setBrush(ACCENT)
        p.drawRoundedRect(QRectF(start, y - 2, self._x(self._hi) - start, 4), 2, 2)
        for name, value in (("lo", self._lo), ("hi", self._hi)):
            if name == "lo" and self._single:
                continue
            center = QPointF(self._x(value), y)
            if self.hasFocus() and name == self._active:
                p.setBrush(QColor(255, 122, 61, 90))
                p.drawEllipse(center, self.R + 2, self.R + 2)
            p.setBrush(HANDLE)
            p.drawEllipse(center, self.R - 1, self.R - 1)


class Preview(QWidget):
    """Plays a GIF or a (muted) video, scaled to fit. Click to replay."""

    def __init__(self, placeholder: str):
        super().__init__()
        self._placeholder = placeholder
        self._message = placeholder
        self._image = QImage()
        self._movie: QMovie | None = None
        self._start_ms, self._end_ms = 0, 0
        self._sink = QVideoSink(self)
        self._player = QMediaPlayer(self)
        self._player.setVideoSink(self._sink)
        self._sink.videoFrameChanged.connect(self._on_frame)
        self._player.positionChanged.connect(self._on_position)
        self._player.mediaStatusChanged.connect(self._on_status)
        self._player.errorOccurred.connect(self._on_error)
        self.setMinimumSize(360, 240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def load(self, path: str, is_gif: bool) -> None:
        self.clear()
        self._message = ""
        if is_gif:
            self._movie = QMovie(path, parent=self)
            self._movie.frameChanged.connect(self._on_movie_frame)
            self._movie.start()
        else:
            self._player.setSource(QUrl.fromLocalFile(path))
            self._player.play()

    def clear(self) -> None:
        """Stop and release the file."""
        if self._movie:
            self._movie.stop()
            self._movie.setFileName("")
            self._movie.deleteLater()
            self._movie = None
        self._player.stop()
        self._player.setSource(QUrl())
        self._start_ms = self._end_ms = 0
        self._image = QImage()
        self._message = self._placeholder
        self.update()

    def setRange(self, start: float, end: float) -> None:
        """Limit video playback to start..end seconds."""
        self._start_ms, self._end_ms = round(start * 1000), round(end * 1000)

    def seek(self, seconds: float) -> None:
        if not self._movie:
            self._player.setPosition(round(seconds * 1000))

    def setActive(self, active: bool) -> None:
        """Pause while hidden so two decoders don't run at once."""
        if self._movie:
            if active and self._movie.state() == QMovie.MovieState.NotRunning:
                self._movie.start()
            else:
                self._movie.setPaused(not active)
        elif not self._player.source().isEmpty():
            self._player.play() if active else self._player.pause()

    def _on_movie_frame(self, _index: int) -> None:
        if self._movie:
            self._image = self._movie.currentImage()
            self.update()

    def _on_frame(self, frame) -> None:
        if frame.isValid() and not self._player.source().isEmpty():
            self._image = frame.toImage()
            self.update()

    def _on_position(self, ms: int) -> None:
        if self._end_ms and ms >= self._end_ms:
            self._player.setPosition(self._start_ms)

    def _on_status(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._player.setPosition(self._start_ms)
            self._player.play()

    def _on_error(self, *_args) -> None:
        self._message = "No preview for this format.\nIt can still be converted."
        self.update()

    def mousePressEvent(self, event) -> None:
        if self._movie:
            self._movie.stop()
            self._movie.start()
        else:
            self._player.setPosition(self._start_ms)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        area = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(area, 10, 10)
        p.fillPath(clip, QColor("#101114"))
        if self._image.isNull():
            p.setPen(self.palette().color(QPalette.ColorRole.PlaceholderText))
            p.drawText(area, Qt.AlignmentFlag.AlignCenter, self._message)
            return
        p.setClipPath(clip)
        size = self._image.size()
        # Fit the view, but don't blow small files up past 2x.
        scale = min(area.width() / size.width(), area.height() / size.height(), 2.0)
        w, h = size.width() * scale, size.height() * scale
        p.drawImage(
            QRectF((area.width() - w) / 2, (area.height() - h) / 2, w, h), self._image
        )
