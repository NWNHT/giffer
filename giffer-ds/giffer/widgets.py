"""Custom widgets, formatting helpers and the visual theme."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPalette, QPixmap, QIcon
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSlider,
    QVBoxLayout,
    QWidget,
)


def repolish(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def fmt_mb(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def fmt_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return fmt_mb(num_bytes)
    return f"{num_bytes / 1024:.0f} KB"


def fmt_fps(fps: float) -> str:
    if abs(fps - round(fps)) < 0.06:
        return f"{int(round(fps))} fps"
    return f"{fps:.1f} fps"


def make_app_icon() -> QIcon:
    pm = QPixmap(128, 128)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#5b7cfa"))
    p.drawRoundedRect(6, 6, 116, 116, 28, 28)
    p.setBrush(QColor("#8ea6ff"))
    p.drawEllipse(78, 22, 26, 26)
    p.setPen(QColor("#ffffff"))
    font = QFont(QFontDatabase.systemFont(QFontDatabase.GeneralFont))
    font.setPixelSize(74)
    font.setBold(True)
    p.setFont(font)
    p.drawText(pm.rect().adjusted(0, 4, 0, 0), Qt.AlignCenter, "G")
    p.end()
    return QIcon(pm)


class ToggleSwitch(QAbstractButton):
    """Minimal painted switch button."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(42, 24)
        self.setFocusPolicy(Qt.TabFocus)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        checked = self.isChecked()
        enabled = self.isEnabled()
        if enabled:
            track = QColor("#5b7cfa") if checked else QColor("#353b4d")
            knob = QColor("#ffffff")
        else:
            track = QColor("#39415e") if checked else QColor("#252935")
            knob = QColor("#7b8195")
        p.setPen(Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(self.rect(), 12, 12)
        d = 18
        x = self.width() - d - 3 if checked else 3
        y = (self.height() - d) // 2
        p.setBrush(knob)
        p.drawEllipse(x, y, d, d)
        if self.hasFocus():
            p.setBrush(Qt.NoBrush)
            pen = p.pen()
            pen.setColor(QColor("#9db0ff"))
            pen.setWidth(1)
            p.setPen(pen)
            p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 12, 12)
        p.end()


class ToggleRow(QWidget):
    toggled = Signal(bool)

    def __init__(self, text: str, tooltip: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.switch = ToggleSwitch()
        self.label = QLabel(text)
        self.label.setObjectName("toggleLabel")
        layout.addWidget(self.switch)
        layout.addWidget(self.label)
        self.switch.toggled.connect(self.toggled)
        if tooltip:
            self.setToolTip(tooltip)
            self.switch.setToolTip(tooltip)
            self.label.setToolTip(tooltip)

    def isChecked(self) -> bool:  # noqa: N802
        return self.switch.isChecked()

    def setChecked(self, value: bool) -> None:  # noqa: N802
        self.switch.setChecked(value)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self.isEnabled():
            self.switch.toggle()
            event.accept()
        else:
            super().mousePressEvent(event)


class DropZone(QFrame):
    clicked = Signal()
    fileDropped = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setProperty("dragActive", False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)
        self.title = QLabel("Drop a GIF or video here")
        self.title.setObjectName("dropTitle")
        self.title.setAlignment(Qt.AlignCenter)
        self.hint = QLabel("or click to browse — GIF, MP4, MOV, WebM, MKV, AVI")
        self.hint.setObjectName("dropHint")
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.setWordWrap(True)
        layout.addStretch(1)
        layout.addWidget(self.title)
        layout.addWidget(self.hint)
        layout.addStretch(1)
        self.setMinimumHeight(148)

    def set_compact(self, compact: bool) -> None:
        if compact:
            self.title.setText("Drop or click to replace")
            self.hint.setVisible(False)
            self.setMinimumHeight(46)
            self.setMaximumHeight(54)
        else:
            self.title.setText("Drop a GIF or video here")
            self.hint.setVisible(True)
            self.setMinimumHeight(148)
            self.setMaximumHeight(16777215)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self.isEnabled():
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def _set_drag_active(self, active: bool) -> None:
        self.setProperty("dragActive", active)
        repolish(self)

    @staticmethod
    def _first_local_file(event) -> str | None:
        if not event.mimeData().hasUrls():
            return None
        for url in event.mimeData().urls():
            if url.isLocalFile():
                candidate = url.toLocalFile()
                if candidate:
                    return candidate
        return None

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self.isEnabled() and self._first_local_file(event):
            event.acceptProposedAction()
            self._set_drag_active(True)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        self._set_drag_active(False)
        path = self._first_local_file(event)
        if path and self.isEnabled():
            event.acceptProposedAction()
            self.fileDropped.emit(path)
        else:
            event.ignore()


class ValueSlider(QWidget):
    """Caption + slider + formatted value. Supports continuous or discrete stops."""

    changed = Signal()

    def __init__(
        self,
        caption: str,
        fmt,
        *,
        minimum: int = 0,
        maximum: int = 100,
        value: int = 0,
        stops: list[int] | None = None,
        even: bool = False,
        single_step: int = 8,
        page_step: int = 32,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._fmt = fmt
        self._stops = list(stops) if stops else None
        self._even = even
        self._guard = False

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.caption_label = QLabel(caption)
        self.caption_label.setObjectName("tiny")
        self.caption_label.setFixedWidth(32)
        row.addWidget(self.caption_label)

        self.slider = QSlider(Qt.Horizontal)
        self.slider.setFocusPolicy(Qt.StrongFocus)
        if self._stops:
            self.slider.setRange(0, len(self._stops) - 1)
            self.slider.setSingleStep(1)
            self.slider.setPageStep(1)
        else:
            self.slider.setRange(minimum, maximum)
            self.slider.setSingleStep(single_step)
            self.slider.setPageStep(page_step)
        row.addWidget(self.slider, 1)

        self.value_label = QLabel("")
        self.value_label.setObjectName("value")
        mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        mono.setPixelSize(12)
        self.value_label.setFont(mono)
        self.value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.value_label.setMinimumWidth(70)
        row.addWidget(self.value_label)

        self.slider.valueChanged.connect(self._on_raw_changed)
        self.set_value(value, emit=False)

    def _raw_for_value(self, value: int) -> int:
        if self._stops:
            best_idx = 0
            for idx, stop in enumerate(self._stops):
                if stop <= value:
                    best_idx = idx
            return best_idx
        return int(value)

    def raw(self) -> int:
        return int(self.slider.value())

    def value(self) -> int:
        raw = self.raw()
        if self._stops:
            return self._stops[raw]
        return raw

    def _display(self) -> None:
        self.value_label.setText(self._fmt(self.value()))

    def _on_raw_changed(self, raw: int) -> None:
        if self._guard:
            return
        if self._even and not self._stops and raw % 2 != 0:
            self._guard = True
            self.slider.setValue(raw - 1)
            self._guard = False
            self._display()
            self.changed.emit()
            return
        self._display()
        self.changed.emit()

    def set_value(self, value: int, emit: bool = False) -> None:
        raw = self._raw_for_value(value)
        if self._even and not self._stops:
            raw -= raw % 2
        self._guard = True
        self.slider.setValue(raw)
        self._guard = False
        self._display()
        if emit:
            self.changed.emit()

    def set_raw(self, raw: int, emit: bool = False) -> None:
        self._guard = True
        self.slider.setValue(raw)
        self._guard = False
        self._display()
        if emit:
            self.changed.emit()

    def set_range(self, minimum: int, maximum: int, emit: bool = False) -> None:
        """Continuous sliders only."""
        if self._stops:
            return
        minimum = int(minimum)
        maximum = int(maximum)
        if self._even:
            minimum -= minimum % 2
            maximum -= maximum % 2
        if maximum < minimum:
            maximum = minimum
        self._guard = True
        current = self.slider.value()
        self.slider.setRange(minimum, maximum)
        if current < minimum:
            self.slider.setValue(minimum)
        elif current > maximum:
            self.slider.setValue(maximum)
        self._guard = False
        self._display()
        if emit:
            self.changed.emit()

    def set_raw_bounds(self, minimum: int, maximum: int, emit: bool = False) -> None:
        minimum = int(minimum)
        maximum = max(minimum, int(maximum))
        self._guard = True
        current = self.slider.value()
        self.slider.setRange(minimum, maximum)
        if current < minimum:
            self.slider.setValue(minimum)
        elif current > maximum:
            self.slider.setValue(maximum)
        self._guard = False
        self._display()
        if emit:
            self.changed.emit()


STYLESHEET = """
* { outline: none; }
QWidget { color: #e6e8ef; font-size: 13px; }
QMainWindow { background: #111318; }
QWidget#root { background: #111318; }

QMenuBar { background: #111318; color: #c9cedb; }
QMenuBar::item { background: transparent; padding: 4px 10px; }
QMenuBar::item:selected { background: #232735; border-radius: 4px; }
QMenu { background: #181b23; border: 1px solid #2a2e3d; padding: 4px; }
QMenu::item { padding: 6px 22px; border-radius: 4px; }
QMenu::item:selected { background: #2a3350; }
QMenu::separator { height: 1px; background: #2a2e3d; margin: 4px 8px; }

QLabel#h1 { font-size: 26px; font-weight: 700; }
QLabel#subtitle { color: #8b90a0; font-size: 12px; }
QLabel#ffmpegChip { font-size: 11px; border-radius: 10px; padding: 4px 10px; }
QLabel#ffmpegChip[state="ok"] { color: #8fe3ae; background: #14261c; border: 1px solid #203f2d; }
QLabel#ffmpegChip[state="missing"] { color: #ffcf70; background: #2a2214; border: 1px solid #4a3a1c; }

QLabel#banner { background: #2b2112; border: 1px solid #4d3b17; border-radius: 10px; color: #ffd58a; padding: 10px 12px; }

QFrame#card { background: #181b23; border: 1px solid #252a37; border-radius: 12px; }
QLabel#cardTitle { color: #9aa1b4; font-size: 11px; font-weight: 700; letter-spacing: 1.2px; }
QLabel#fileName { font-size: 14px; font-weight: 600; }
QLabel#muted { color: #8b90a0; font-size: 12px; }
QLabel#tiny { color: #7c8296; font-size: 11px; }
QLabel#value { color: #cfd4e2; }
QLabel#colHeader { font-size: 12px; font-weight: 600; color: #c7ccda; }
QLabel#toggleLabel { color: #dfe3ee; font-size: 13px; }
QLabel#stats { color: #8f96a9; font-size: 12px; }
QLabel#stats[tone="ok"] { color: #9fe3b6; }
QLabel#stats[tone="warn"] { color: #ffcf70; }
QLabel#status { color: #9299ad; font-size: 12px; }
QLabel#status[tone="ok"] { color: #8fe3ae; }
QLabel#status[tone="warn"] { color: #ffcf70; }
QLabel#status[tone="error"] { color: #ff8f8f; }
QLabel#dirty { color: #e3b56b; font-size: 11px; }
QLabel#preview { background: #0b0c11; border: 1px solid #212531; border-radius: 10px; color: #5c6376; font-size: 13px; }

QFrame#dropZone { background: #141721; border: 1px dashed #39405a; border-radius: 10px; }
QFrame#dropZone:hover { border-color: #606fa8; background: #171b28; }
QFrame#dropZone[dragActive="true"] { border: 1px dashed #7c96ff; background: #1b2136; }
QLabel#dropTitle { font-size: 13px; font-weight: 600; color: #d6dae6; }
QLabel#dropHint { font-size: 11px; color: #7d8497; }

QDoubleSpinBox { background: #101218; border: 1px solid #2c3140; border-radius: 8px; padding: 6px 8px; color: #e6e8ef; selection-background-color: #5b7cfa; min-height: 22px; }
QDoubleSpinBox:focus { border-color: #6d86e8; }
QDoubleSpinBox:disabled { color: #5c6376; background: #15171f; border-color: #232733; }

QComboBox { background: #101218; border: 1px solid #2c3140; border-radius: 8px; padding: 6px 10px; min-height: 22px; }
QComboBox:hover { border-color: #3c4459; }
QComboBox:focus { border-color: #6d86e8; }
QComboBox:disabled { color: #5c6376; background: #15171f; border-color: #232733; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView { background: #181b23; border: 1px solid #2a2e3d; selection-background-color: #2a3350; selection-color: #ffffff; outline: none; padding: 4px; }

QPushButton { background: #232735; border: 1px solid #303648; border-radius: 8px; padding: 7px 13px; color: #e6e8ef; font-weight: 500; }
QPushButton:hover { background: #2a2f40; }
QPushButton:pressed { background: #202433; }
QPushButton:disabled { color: #5c6376; background: #191c25; border-color: #242936; }
QPushButton#primary { background: #5b7cfa; border: 1px solid #6e8cff; padding: 10px 22px; font-size: 14px; font-weight: 700; color: #ffffff; border-radius: 9px; }
QPushButton#primary:hover { background: #6d8bff; }
QPushButton#primary:pressed { background: #4e6be0; }
QPushButton#primary:disabled { background: #232a40; border-color: #2a3149; color: #64708f; }
QPushButton#saveButton { background: #1c2747; border: 1px solid #4259a3; border-radius: 9px; padding: 9px 18px; font-weight: 600; color: #c3d0ff; }
QPushButton#saveButton:hover { background: #24325c; border-color: #5a73c4; }
QPushButton#saveButton:pressed { background: #1a2340; }
QPushButton#saveButton:disabled { background: #191c25; border-color: #242936; color: #5c6376; }
QPushButton#link { background: transparent; border: none; color: #8fa6ff; padding: 2px 4px; font-weight: 500; }
QPushButton#link:hover { color: #becaff; }

QSlider::groove:horizontal { height: 4px; background: #2a2f3e; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #5b7cfa; border-radius: 2px; }
QSlider::handle:horizontal { width: 12px; height: 12px; margin: -5px 0; border-radius: 7px; background: #dfe4f5; }
QSlider::handle:horizontal:hover { background: #ffffff; }
QSlider::handle:horizontal:disabled { background: #59607a; }
QSlider::sub-page:horizontal:disabled { background: #3a4460; }
QSlider::groove:horizontal:disabled { background: #222634; }

QProgressBar { background: #1b1e28; border: none; border-radius: 3px; max-height: 6px; min-height: 6px; }
QProgressBar::chunk { background: #5b7cfa; border-radius: 3px; }

QToolTip { background: #232735; color: #e6e8ef; border: 1px solid #39405a; padding: 4px 6px; }
"""


def apply_dark_palette(app: QApplication) -> None:
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor("#111318"))
    pal.setColor(QPalette.WindowText, QColor("#e6e8ef"))
    pal.setColor(QPalette.Base, QColor("#0f1117"))
    pal.setColor(QPalette.AlternateBase, QColor("#181b23"))
    pal.setColor(QPalette.Text, QColor("#e6e8ef"))
    pal.setColor(QPalette.Button, QColor("#232735"))
    pal.setColor(QPalette.ButtonText, QColor("#e6e8ef"))
    pal.setColor(QPalette.Highlight, QColor("#5b7cfa"))
    pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ToolTipBase, QColor("#232735"))
    pal.setColor(QPalette.ToolTipText, QColor("#e6e8ef"))
    pal.setColor(QPalette.PlaceholderText, QColor("#6c7387"))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor("#5c6376"))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#5c6376"))
    pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor("#5c6376"))
    app.setPalette(pal)