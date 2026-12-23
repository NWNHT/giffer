"""The giffer window."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QThread, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QFrame, QHBoxLayout, QInputDialog, QLabel, QMessageBox, QProgressBar,
    QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)  # fmt: skip

from .engine import MB, Cancelled, EncodeError, Encoder, MediaInfo, Result, Settings, probe
from .profiles import BUILTIN, ProfileStore
from .widgets import Preview, RangeSlider

VIDEO_GLOB = "*.gif *.mp4 *.mov *.m4v *.mkv *.webm *.avi *.wmv *.mpg *.mpeg *.mts *.m2ts *.ts *.mxf *.flv *.3gp"

EDGE_STOPS = [120, 160, 200, 240, 280, 320, 360, 400, 480, 540, 600, 640, 720, 800,
              960, 1080, 1280, 1440, 1600, 1920, 2560, 3840]  # fmt: skip
FPS_STOPS = [5, 6, 8, 10, 12, 15, 18, 20, 24, 25, 30, 40, 50, 60]
COLOR_STOPS = [8, 16, 32, 48, 64, 96, 128, 160, 192, 224, 256]
QUALITY_STOPS = list(range(5, 101, 5))

STYLE = """
QWidget { color: #e8e8ea; font-size: 13px; }
QWidget#window { background: #1b1c20; }
QFrame#panel { background: #24262b; border-radius: 12px; }
QLabel { background: transparent; }
QLabel#heading { color: #9a9da6; font-size: 11px; font-weight: 600; }
QLabel#value, QLabel#muted { color: #a9acb5; }
QLabel#status[tone="good"] { color: #6fd08c; font-weight: 600; }
QLabel#status[tone="bad"] { color: #ffb454; font-weight: 600; }
QPushButton { background: #33363d; border: 1px solid #41444d; border-radius: 7px;
              padding: 6px 14px; }
QPushButton:hover { background: #3c4048; }
QPushButton:focus { border-color: #ff7a3d; }
QPushButton:disabled { color: #6c6f78; background: #292b31; border-color: #30333a; }
QPushButton#primary { background: #ff7a3d; border-color: #ff7a3d; color: #1b1c20;
                      font-weight: 700; padding: 9px 14px; }
QPushButton#primary:hover { background: #ff9058; }
QPushButton#primary:focus { border-color: #ffffff; }
QPushButton#primary:disabled { background: #4d3a31; border-color: #4d3a31; color: #8d7a70; }
QPushButton#segment { padding: 5px 18px; }
QPushButton#segment:checked { background: #e8e8ea; color: #1b1c20; border-color: #e8e8ea; }
QCheckBox::indicator:unchecked { width: 13px; height: 13px; background: #1b1c20;
                                 border: 1px solid #6c6f78; border-radius: 3px; }
QProgressBar { background: #33363d; border: none; border-radius: 3px; max-height: 6px; }
QProgressBar::chunk { background: #ff7a3d; border-radius: 3px; }
"""


class EncodeThread(QThread):
    progressed = Signal(str, float)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, encoder: Encoder):
        super().__init__()
        self.encoder = encoder
        encoder.progress = self.progressed.emit

    def run(self) -> None:
        try:
            self.succeeded.emit(self.encoder.run())
        except Cancelled:
            self.failed.emit("")
        except (EncodeError, OSError) as error:
            self.failed.emit(str(error))


class StopRange(QWidget):
    """A RangeSlider over a list of meaningful values, with a readout."""

    changed = Signal()

    def __init__(self, title: str, stops: list[int], unit: str, tip: str):
        super().__init__()
        self.stops, self.unit = stops, unit
        self.single = False
        self.slider = RangeSlider(len(stops))
        self.slider.setAccessibleName(title)
        self.readout = QLabel(objectName="value")
        head = QHBoxLayout()
        head.addWidget(QLabel(title))
        head.addStretch()
        head.addWidget(self.readout)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addLayout(head)
        box.addWidget(self.slider)
        self.setToolTip(tip)
        self.slider.changed.connect(self._on_change)
        self._refresh()

    def values(self) -> tuple[int, int]:
        lo, hi = self.slider.values()
        return self.stops[lo], self.stops[hi]

    def setValues(self, values: tuple[int, int]) -> None:
        def nearest(v: int) -> int:
            return min(range(len(self.stops)), key=lambda i: abs(self.stops[i] - v))

        self.slider.setValues(nearest(values[0]), nearest(values[1]))
        self._refresh()

    def setSingle(self, single: bool) -> None:
        self.single = single
        self.slider.setSingle(single)
        self._refresh()

    def _on_change(self, *_args) -> None:
        self._refresh()
        self.changed.emit()

    def _refresh(self) -> None:
        lo, hi = self.values()
        same = self.single or lo == hi
        self.readout.setText(f"{hi}{self.unit}" if same else f"{lo} – {hi}{self.unit}")


def heading(text: str) -> QLabel:
    return QLabel(text.upper(), objectName="heading")


def megabytes(size: int) -> str:
    return f"{size / MB:.2f} MB" if size < 100 * MB else f"{size / MB:.0f} MB"


class Window(QWidget):
    def __init__(self, config_dir: Path, prefs: QSettings):
        super().__init__(objectName="window")
        self.prefs = prefs
        self.store = ProfileStore(config_dir / "profiles.json")
        self.temp = tempfile.TemporaryDirectory(prefix="giffer-", ignore_cleanup_errors=True)
        self.info: MediaInfo | None = None
        self.result: Result | None = None
        self.result_source = ""
        self.thread_: EncodeThread | None = None
        self._loading = False  # true while controls are being set from code

        self.setWindowTitle("giffer")
        self.setAcceptDrops(True)
        self.resize(1080, 740)
        root = QHBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(16)
        root.addLayout(self._build_left(), 1)
        root.addWidget(self._build_panel())

        self._fill_profiles()
        self._restore_last()
        self._sync()

    # ------------------------------------------------------------------ layout

    def _build_left(self) -> QVBoxLayout:
        self.open_button = QPushButton("Open…")
        self.open_button.clicked.connect(self.choose_file)
        self.file_label = QLabel("Drop a GIF or video anywhere in this window")
        self.file_label.setTextFormat(Qt.TextFormat.PlainText)
        self.file_label.setMinimumWidth(1)  # let long names clip, not stretch
        self.tab_original = QPushButton("Original", objectName="segment", checkable=True)
        self.tab_result = QPushButton("Result", objectName="segment", checkable=True)
        self.tabs = QButtonGroup(self)
        self.tabs.addButton(self.tab_original, 0)
        self.tabs.addButton(self.tab_result, 1)
        self.tab_original.setChecked(True)
        self.tabs.idClicked.connect(self.show_tab)
        top = QHBoxLayout()
        top.addWidget(self.open_button)
        top.addWidget(self.file_label, 1)
        top.addWidget(self.tab_original)
        top.addWidget(self.tab_result)

        self.original = Preview("Drop a GIF or video here")
        self.preview = Preview("Nothing converted yet")
        self.stack = QStackedWidget()
        self.stack.addWidget(self.original)
        self.stack.addWidget(self.preview)

        self.trim = RangeSlider()
        self.trim.setAccessibleName("Trim")
        self.trim_start, self.trim_end = QDoubleSpinBox(), QDoubleSpinBox()
        for spin in (self.trim_start, self.trim_end):
            spin.setDecimals(1)
            spin.setSingleStep(0.1)
            spin.setSuffix(" s")
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(self._trim_typed)
        self.trim.changed.connect(self._trim_dragged)
        self.trim.handleMoved.connect(lambda v: self.original.seek(v / 10))
        self.trim_row = QWidget()
        row = QHBoxLayout(self.trim_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel("Trim"))
        row.addWidget(self.trim_start)
        row.addWidget(self.trim, 1)
        row.addWidget(self.trim_end)

        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.status = QLabel(objectName="status")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.save_button = QPushButton("Save as…")
        self.save_button.clicked.connect(self.save_result)
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.save_button)

        left = QVBoxLayout()
        left.setSpacing(12)
        left.addLayout(top)
        left.addWidget(self.stack, 1)
        left.addWidget(self.trim_row)
        left.addWidget(self.bar)
        left.addLayout(bottom)
        return left

    def _build_panel(self) -> QFrame:
        panel = QFrame(objectName="panel")
        panel.setFixedWidth(330)
        box = QVBoxLayout(panel)
        box.setContentsMargins(18, 16, 18, 18)
        box.setSpacing(10)

        self.profiles = QComboBox()
        self.profiles.setPlaceholderText("Custom (unsaved)")
        self.profiles.activated.connect(self._profile_picked)
        self.profile_save = QPushButton("Save…")
        self.profile_save.clicked.connect(self.save_profile)
        self.profile_delete = QPushButton("Delete")
        self.profile_delete.clicked.connect(self.delete_profile)
        row = QHBoxLayout()
        row.addWidget(self.profile_save)
        row.addWidget(self.profile_delete)
        row.addStretch()
        box.addWidget(heading("Profile"))
        box.addWidget(self.profiles)
        box.addLayout(row)

        self.gif_button = QPushButton("GIF", objectName="segment", checkable=True)
        self.mp4_button = QPushButton("MP4", objectName="segment", checkable=True)
        self.formats = QButtonGroup(self)
        row = QHBoxLayout()
        for button in (self.gif_button, self.mp4_button):
            self.formats.addButton(button)
            row.addWidget(button, 1)
        self.formats.buttonClicked.connect(self._edited)
        self.fit = QCheckBox("Keep it under")
        self.fit.toggled.connect(self._edited)
        self.target = QDoubleSpinBox()
        self.target.setRange(0.1, 2000)
        self.target.setDecimals(1)
        self.target.setSingleStep(0.5)
        self.target.setSuffix(" MB")
        self.target.valueChanged.connect(self._edited)
        fit_row = QHBoxLayout()
        fit_row.addWidget(self.fit)
        fit_row.addWidget(self.target, 1)
        box.addSpacing(4)
        box.addWidget(heading("Output"))
        box.addLayout(row)
        box.addLayout(fit_row)

        self.hint = QLabel(objectName="muted")
        self.hint.setWordWrap(True)
        self.edge = StopRange("Longest side", EDGE_STOPS, " px",
                              "Never enlarged beyond the original.")  # fmt: skip
        self.fps = StopRange("Frame rate", FPS_STOPS, " fps",
                             "Never raised above the original. GIFs top out at 50.")  # fmt: skip
        self.colors = StopRange("Colours", COLOR_STOPS, "",
                                "Fewer colours make a smaller GIF.")  # fmt: skip
        self.quality = StopRange("Quality", QUALITY_STOPS, "%",
                                 "Compression quality of the MP4.")  # fmt: skip
        self.priority = QComboBox()
        for label, key in (("A bit of everything", "balanced"), ("Resolution", "size"),
                           ("Frame rate", "fps"), ("Colours / quality", "quality")):  # fmt: skip
            self.priority.addItem(label, key)
        self.priority.activated.connect(self._edited)
        self.priority_label = QLabel("Give up first")
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.addRow(self.priority_label, self.priority)
        self.dither = QComboBox()
        for label, key in (("Smooth", "smooth"), ("Pattern (smaller)", "pattern"),
                           ("Off (smallest)", "none")):  # fmt: skip
            self.dither.addItem(label, key)
        self.dither.activated.connect(self._edited)
        self.dither_label = QLabel("Dithering")
        form.addRow(self.dither_label, self.dither)
        box.addSpacing(4)
        box.addWidget(heading("What you'll give up"))
        box.addWidget(self.hint)
        for control in (self.edge, self.fps, self.colors, self.quality):
            control.changed.connect(self._edited)
            box.addWidget(control)
        box.addLayout(form)

        self.denoise = QCheckBox("Reduce noise")
        self.denoise.setToolTip("Softens grain, which is expensive to store.")
        self.loop = QCheckBox("Loop forever")
        self.audio = QCheckBox("Keep audio")
        for check in (self.denoise, self.loop, self.audio):
            check.toggled.connect(self._edited)
            box.addWidget(check)
        box.addStretch()
        self.convert_button = QPushButton("Convert", objectName="primary")
        self.convert_button.clicked.connect(self.convert_or_cancel)
        box.addWidget(self.convert_button)
        return panel

    # ---------------------------------------------------------------- settings

    def settings(self) -> Settings:
        return Settings(
            fmt="gif" if self.gif_button.isChecked() else "mp4",
            fit=self.fit.isChecked(),
            target_mb=round(self.target.value(), 1),
            edge=self.edge.values(),
            fps=self.fps.values(),
            colors=self.colors.values(),
            quality=self.quality.values(),
            priority=self.priority.currentData(),
            dither=self.dither.currentData(),
            denoise=self.denoise.isChecked(),
            loop=self.loop.isChecked(),
            audio=self.audio.isChecked(),
        )

    def apply(self, s: Settings) -> None:
        self._loading = True
        (self.gif_button if s.fmt == "gif" else self.mp4_button).setChecked(True)
        self.fit.setChecked(s.fit)
        self.target.setValue(s.target_mb)
        for name in ("edge", "fps", "colors", "quality"):
            getattr(self, name).setValues(getattr(s, name))
        self.priority.setCurrentIndex(self.priority.findData(s.priority))
        self.dither.setCurrentIndex(self.dither.findData(s.dither))
        self.denoise.setChecked(s.denoise)
        self.loop.setChecked(s.loop)
        self.audio.setChecked(s.audio)
        self._loading = False
        self._sync()

    def _edited(self, *_args) -> None:
        if self._loading:
            return
        name = self.profiles.currentText()
        if name and self.store.get(name) != self.settings():
            self.profiles.setCurrentIndex(-1)
        self._sync()

    def _sync(self) -> None:
        """Make every control's visibility and enabled state match the situation."""
        busy = self.thread_ is not None
        gif, fit = self.gif_button.isChecked(), self.fit.isChecked()
        self.colors.setVisible(gif)
        self.dither.setVisible(gif)
        self.dither_label.setVisible(gif)
        self.loop.setVisible(gif)  # MP4 has no loop flag; the player decides
        self.quality.setVisible(not gif)
        self.audio.setVisible(not gif)
        self.target.setEnabled(fit)
        self.priority.setVisible(fit)
        self.priority_label.setVisible(fit)
        for control in (self.edge, self.fps, self.colors, self.quality):
            control.setSingle(not fit)
        self.hint.setText(
            "Right handle: what you'd like. Left handle: the lowest you'd accept."
            if fit else "Used exactly as set, whatever the file size."
        )  # fmt: skip
        self.profile_delete.setEnabled(self.profiles.currentText() in self.store.custom)
        self.open_button.setEnabled(not busy)
        self.trim_row.setEnabled(not busy)
        self.trim_row.setVisible(bool(self.info and self.info.duration > 0.2))
        self.tab_result.setEnabled(self.result is not None)
        self.save_button.setEnabled(self.result is not None and not busy)
        self.convert_button.setEnabled(self.info is not None)
        self.convert_button.setText("Cancel" if busy else "Convert")
        self.bar.setVisible(busy)

    # ---------------------------------------------------------------- profiles

    def _fill_profiles(self, select: str = "") -> None:
        self.profiles.clear()
        self.profiles.addItems(self.store.names())
        self.profiles.setCurrentIndex(self.profiles.findText(select) if select else -1)

    def _profile_picked(self, _index: int) -> None:
        self.apply(self.store.get(self.profiles.currentText()))

    def save_profile(self) -> None:
        name, ok = QInputDialog.getText(
            self, "Save profile", "Profile name:",
            text=self.profiles.currentText() if self.profile_delete.isEnabled() else "",
        )  # fmt: skip
        name = name.strip()
        if not ok or not name:
            return
        if name in BUILTIN:
            QMessageBox.information(
                self, "Save profile", "That's a built-in profile. Pick another name."
            )
            return
        if name in self.store.custom and QMessageBox.question(
            self, "Save profile", f"Replace the profile “{name}”?"
        ) != QMessageBox.StandardButton.Yes:  # fmt: skip
            return
        try:
            self.store.save(name, self.settings())
        except OSError as error:
            QMessageBox.warning(self, "Couldn't save profile", str(error))
        self._fill_profiles(name)
        self._sync()

    def delete_profile(self) -> None:
        name = self.profiles.currentText()
        if QMessageBox.question(
            self, "Delete profile", f"Delete the profile “{name}”?"
        ) != QMessageBox.StandardButton.Yes:  # fmt: skip
            return
        try:
            self.store.delete(name)
        except OSError as error:
            QMessageBox.warning(self, "Couldn't delete profile", str(error))
        self._fill_profiles()
        self._sync()

    def _restore_last(self) -> None:
        try:
            data = json.loads(str(self.prefs.value("last", "")))
            settings = Settings.from_dict(data)
        except (ValueError, AttributeError):
            settings = Settings()
        self.apply(settings)
        current = self.settings()
        for name in self.store.names():
            if self.store.get(name) == current:
                self.profiles.setCurrentText(name)
                break

    # ------------------------------------------------------------------- input

    def choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open a GIF or video", str(self.prefs.value("open_dir", "")),
            f"GIFs and videos ({VIDEO_GLOB});;All files (*)",
        )  # fmt: skip
        if path:
            self.open_file(path)

    def open_file(self, path: str) -> None:
        try:
            info = probe(path)
        except (EncodeError, OSError) as error:
            self._say(f"Couldn't open {Path(path).name}: {error}", "bad")
            return
        self.info = info
        self.prefs.setValue("open_dir", str(Path(path).parent))
        self._drop_result()
        self.file_label.setText(
            f"{Path(path).name}  ·  {megabytes(info.size)}  ·  "
            f"{info.width}×{info.height}  ·  {info.fps:g} fps  ·  {info.duration:.1f} s"
        )
        self.file_label.setToolTip(path)
        self._set_trim_length(info.duration)
        self.original.load(path, info.is_gif)
        self.show_tab(0)
        self._say("")
        self._sync()

    def dragEnterEvent(self, event) -> None:
        if self.thread_ is None and any(u.isLocalFile() for u in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        for url in event.mimeData().urls():
            if url.isLocalFile():
                event.acceptProposedAction()
                self.open_file(url.toLocalFile())
                break

    # -------------------------------------------------------------------- trim

    def _set_trim_length(self, duration: float) -> None:
        # Positions are tenths of a second; the last one covers any remainder.
        self.trim.setCount(int(duration * 10 + 0.999) + 1)
        self._show_trim()

    def _show_trim(self) -> None:
        lo, hi = self.trim.values()
        self._loading = True
        self.trim_start.setRange(0, max(0, hi - 1) / 10)
        self.trim_end.setRange((lo + 1) / 10, (self.trim._count - 1) / 10)
        self.trim_start.setValue(lo / 10)
        self.trim_end.setValue(hi / 10)
        self._loading = False

    def _trim_dragged(self, lo: int, hi: int) -> None:
        if lo == hi:  # keep at least a tenth of a second
            lo, hi = (lo - 1, hi) if lo else (0, 1)
            self.trim.setValues(lo, hi)
        self._show_trim()
        self.original.setRange(lo / 10, hi / 10)

    def _trim_typed(self, *_args) -> None:
        if self._loading:
            return
        lo, hi = round(self.trim_start.value() * 10), round(self.trim_end.value() * 10)
        self.trim.setValues(lo, hi)
        self._show_trim()
        self.original.setRange(lo / 10, hi / 10)
        self.original.seek(lo / 10)

    # -------------------------------------------------------------- conversion

    def convert_or_cancel(self) -> None:
        if self.thread_:
            self.convert_button.setEnabled(False)
            self.thread_.encoder.cancel()
            return
        assert self.info
        lo, hi = self.trim.values()
        try:
            encoder = Encoder(
                self.info, self.settings(), self.temp.name,
                start=lo / 10, end=min(hi / 10, self.info.duration),
            )  # fmt: skip
        except (EncodeError, OSError) as error:
            self._say(str(error), "bad")
            return
        self.thread_ = EncodeThread(encoder)
        self.thread_.progressed.connect(self._on_progress)
        self.thread_.succeeded.connect(self._on_success)
        self.thread_.failed.connect(self._on_failure)
        self.bar.setValue(0)
        self._say("Starting…")
        self._sync()
        self.thread_.start()

    def _on_progress(self, message: str, fraction: float) -> None:
        self.bar.setValue(round(fraction * 1000))
        self._say(message)

    def _finish_thread(self) -> None:
        if self.thread_:
            self.thread_.wait()
            self.thread_.deleteLater()
            self.thread_ = None

    def _on_success(self, result: Result) -> None:
        self._finish_thread()
        self._drop_result()
        assert self.info
        self.result, self.result_source = result, self.info.path
        p = result.params
        detail = f"{p.colors} colours" if result.fmt == "gif" else f"quality {p.quality}%"
        change = 100 * (1 - result.size / self.info.size)
        versus = f"{abs(change):.0f}% {'smaller' if change >= 0 else 'larger'}"
        summary = (
            f"{megabytes(result.size)} ({versus})  ·  {p.width}×{p.height}"
            f"  ·  {p.fps:g} fps  ·  {detail}"
        )
        if not result.fits:
            summary += (
                "\nThat's the smallest these limits allow. "
                "Lower a left handle or trim the clip to go further."
            )
        self.preview.load(result.path, result.fmt == "gif")
        self._say(summary, "good" if result.fits else "bad")
        self._sync()
        self.show_tab(1)

    def _on_failure(self, message: str) -> None:
        self._finish_thread()
        self._say(f"Conversion failed: {message}" if message else "Cancelled.",
                  "bad" if message else "")  # fmt: skip
        self._sync()

    def _drop_result(self) -> None:
        if self.result:
            self.preview.clear()
            shutil.rmtree(Path(self.result.path).parent, ignore_errors=True)
            self.result = None

    def show_tab(self, index: int) -> None:
        self.tabs.button(index).setChecked(True)
        self.stack.setCurrentIndex(index)
        self.original.setActive(index == 0)
        self.preview.setActive(index == 1)

    def _say(self, text: str, tone: str = "") -> None:
        self.status.setText(text)
        if self.status.property("tone") != tone:
            self.status.setProperty("tone", tone)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)

    # ------------------------------------------------------------------ saving

    def save_result(self) -> None:
        assert self.result
        source = Path(self.result_source)
        folder = str(self.prefs.value("save_dir", "")) or str(source.parent)
        dialog = QFileDialog(self, "Save", folder)
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setNameFilter(f"{self.result.fmt.upper()} (*.{self.result.fmt})")
        dialog.setDefaultSuffix(self.result.fmt)
        dialog.selectFile(f"{source.stem}-small.{self.result.fmt}")
        if dialog.exec():
            self.save_to(dialog.selectedFiles()[0])

    def save_to(self, path: str) -> None:
        assert self.result
        try:
            shutil.copyfile(self.result.path, path)
        except OSError as error:
            QMessageBox.warning(self, "Couldn't save", str(error))
            return
        self.prefs.setValue("save_dir", str(Path(path).parent))
        self._say(f"Saved {Path(path).name} ({megabytes(self.result.size)})", "good")

    def closeEvent(self, event) -> None:
        if self.thread_:
            self.thread_.encoder.cancel()
            self.thread_.wait()
        self.prefs.setValue("last", json.dumps(self.settings().to_dict()))
        self.original.clear()
        self.preview.clear()
        self.temp.cleanup()
        event.accept()


def style(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    for role, color in {
        "Window": "#24262b", "WindowText": "#e8e8ea", "Base": "#1b1c20",
        "AlternateBase": "#24262b", "Text": "#e8e8ea", "Button": "#33363d",
        "ButtonText": "#e8e8ea", "ToolTipBase": "#33363d", "ToolTipText": "#e8e8ea",
        "PlaceholderText": "#8b8e97", "Highlight": "#ff7a3d",
        "HighlightedText": "#1b1c20", "Accent": "#ff7a3d",
    }.items():  # fmt: skip
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    for role in ("Text", "WindowText", "ButtonText"):
        palette.setColor(QPalette.ColorGroup.Disabled,
                         getattr(QPalette.ColorRole, role), QColor("#6c6f78"))  # fmt: skip
    app.setPalette(palette)
    app.setStyleSheet(STYLE)


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("giffer")
    style(app)
    config = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation)
    prefs = QSettings(str(Path(config) / "prefs.ini"), QSettings.Format.IniFormat)
    window = Window(Path(config), prefs)
    window.show()
    if len(sys.argv) > 1:
        window.open_file(sys.argv[1])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
