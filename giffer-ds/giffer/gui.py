"""Giffer desktop UI (PySide6)."""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QAction,
    QDesktopServices,
    QFontDatabase,
    QFontMetrics,
    QKeySequence,
    QMovie,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import APP_NAME
from .ffmpeg_backend import (
    FfmpegError,
    FfmpegTools,
    extract_thumbnail,
    find_ffmpeg,
    probe_source,
    verify_ffmpeg_pair,
)
from .models import COLOR_STOPS, PRIORITIES, FitRequest, FitResult, Profile, SourceInfo
from .paths import load_json, make_session_dir, save_json
from .profiles import (
    BUILTIN_PROFILES,
    builtin_names,
    describe_profile,
    load_custom_profiles,
    save_custom_profiles,
)
from .widgets import (
    STYLESHEET,
    DropZone,
    ToggleRow,
    ValueSlider,
    apply_dark_palette,
    fmt_fps,
    fmt_size,
    make_app_icon,
    repolish,
)
from .worker import EncodeWorker

SETTINGS_FILE = "settings.json"


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — GIF size fitter")
        self.setWindowIcon(make_app_icon())
        self.resize(1180, 830)
        self.setMinimumSize(1040, 730)
        self.setAcceptDrops(True)

        self.settings = load_json(SETTINGS_FILE, {}) or {}
        self.tools: FfmpegTools | None = find_ffmpeg(self.settings.get("ffmpeg_path"))

        self.custom_profiles: list[Profile] = load_custom_profiles()
        self.profiles: list[Profile] = list(BUILTIN_PROFILES) + self.custom_profiles

        self.source: SourceInfo | None = None
        self.result: FitResult | None = None
        self.saved_path: Path | None = None
        self._last_dir: str = str(Path.home())
        self._session_dir: Path = make_session_dir()
        self._work_dir: Path | None = None
        self._work_counter = 0
        self._worker: EncodeWorker | None = None
        self._applying = False
        self._busy = False

        # preview state
        self._preview_movie: QMovie | None = None
        self._preview_kind = "none"  # none | poster | movie
        self._preview_pixmap: QPixmap | None = None
        self._poster_pixmap: QPixmap | None = None
        self._movie_orig_size: tuple[int, int] = (1, 1)

        # source slider limits
        self._width_min = 16
        self._width_max = 1920
        self._fps_min = 1
        self._fps_max = 30

        self._build_ui()
        self._build_menu()
        self._connect_signals()
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(70)
        self._resize_timer.timeout.connect(self._apply_preview_scale)

        self._update_ffmpeg_ui()
        self._configure_limits_for_source(None)
        self._apply_profile(self.profiles[0])
        self._show_empty_preview()
        self._set_busy(False)
        self._update_action_states()
        self.setFocus()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("root")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(20, 14, 20, 16)
        root.setSpacing(12)

        # Header
        header = QHBoxLayout()
        header.setSpacing(12)
        title_box = QVBoxLayout()
        title_box.setSpacing(0)
        title = QLabel("Giffer")
        title.setObjectName("h1")
        subtitle = QLabel("Fit GIFs and videos under a size budget, without guessing")
        subtitle.setObjectName("subtitle")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch(1)
        self.ffmpeg_chip = QLabel("FFmpeg")
        self.ffmpeg_chip.setObjectName("ffmpegChip")
        header.addWidget(self.ffmpeg_chip, 0, Qt.AlignVCenter)
        root.addLayout(header)

        # FFmpeg missing banner
        self.banner = QFrame()
        self.banner.setObjectName("banner")
        banner_layout = QHBoxLayout(self.banner)
        banner_layout.setContentsMargins(12, 8, 12, 8)
        banner_layout.setSpacing(10)
        self.banner_label = QLabel(
            "FFmpeg was not found. Install it (macOS: brew install ffmpeg · Windows: "
            "winget install Gyan.FFmpeg), or point Giffer at your ffmpeg binary."
        )
        self.banner_label.setWordWrap(True)
        self.banner_label.setStyleSheet(
            "background: transparent; border: none; color: #ffd58a;"
        )
        banner_layout.addWidget(self.banner_label, 1)
        self.locate_button = QPushButton("Locate ffmpeg…")
        banner_layout.addWidget(self.locate_button)
        self.banner.setVisible(False)
        root.addWidget(self.banner)

        body = QHBoxLayout()
        body.setSpacing(14)
        root.addLayout(body, 1)

        # ---------------- Left column ----------------
        left_panel = QWidget()
        left_panel.setFixedWidth(328)
        left = QVBoxLayout(left_panel)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(12)
        body.addWidget(left_panel)

        # Source card
        source_card = QFrame()
        source_card.setObjectName("card")
        source_layout = QVBoxLayout(source_card)
        source_layout.setContentsMargins(14, 12, 14, 14)
        source_layout.setSpacing(9)
        source_title = QLabel("SOURCE")
        source_title.setObjectName("cardTitle")
        source_layout.addWidget(source_title)

        self.thumb_label = QLabel()
        self.thumb_label.setObjectName("preview")
        self.thumb_label.setFixedHeight(148)
        self.thumb_label.setAlignment(Qt.AlignCenter)
        self.thumb_label.setVisible(False)
        source_layout.addWidget(self.thumb_label)

        self.drop_zone = DropZone()
        source_layout.addWidget(self.drop_zone)

        self.file_name_label = QLabel("")
        self.file_name_label.setObjectName("fileName")
        self.file_name_label.setVisible(False)
        source_layout.addWidget(self.file_name_label)

        self.file_meta_label = QLabel("")
        self.file_meta_label.setObjectName("muted")
        self.file_meta_label.setVisible(False)
        source_layout.addWidget(self.file_meta_label)
        left.addWidget(source_card)

        # Profile card
        profile_card = QFrame()
        profile_card.setObjectName("card")
        profile_layout = QVBoxLayout(profile_card)
        profile_layout.setContentsMargins(14, 12, 14, 14)
        profile_layout.setSpacing(8)
        profile_title = QLabel("PROFILE")
        profile_title.setObjectName("cardTitle")
        profile_layout.addWidget(profile_title)

        self.profile_combo = QComboBox()
        self.profile_combo.setToolTip(
            "A profile bundles a sacrifice order, starting quality, and floors."
        )
        profile_layout.addWidget(self.profile_combo)

        self.profile_desc = QLabel("")
        self.profile_desc.setObjectName("muted")
        self.profile_desc.setWordWrap(True)
        profile_layout.addWidget(self.profile_desc)

        self.dirty_label = QLabel("Modified — save as a profile to keep these settings.")
        self.dirty_label.setObjectName("dirty")
        self.dirty_label.setWordWrap(True)
        self.dirty_label.setVisible(False)
        profile_layout.addWidget(self.dirty_label)

        profile_buttons = QHBoxLayout()
        profile_buttons.setSpacing(6)
        self.save_profile_button = QPushButton("Save as profile…")
        self.save_profile_button.setToolTip(
            "Save the current controls as a reusable profile."
        )
        self.delete_profile_button = QPushButton("Delete")
        self.delete_profile_button.setToolTip("Delete the selected custom profile.")
        profile_buttons.addWidget(self.save_profile_button, 1)
        profile_buttons.addWidget(self.delete_profile_button)
        profile_layout.addLayout(profile_buttons)
        left.addWidget(profile_card)
        left.addStretch(1)

        # ---------------- Right column ----------------
        right = QVBoxLayout()
        right.setSpacing(12)
        body.addLayout(right, 1)

        # Preview card
        preview_card = QFrame()
        preview_card.setObjectName("card")
        preview_layout = QVBoxLayout(preview_card)
        preview_layout.setContentsMargins(14, 12, 14, 12)
        preview_layout.setSpacing(8)
        preview_header = QHBoxLayout()
        preview_title = QLabel("PREVIEW")
        preview_title.setObjectName("cardTitle")
        self.preview_badge = QLabel("no file loaded")
        self.preview_badge.setObjectName("tiny")
        preview_header.addWidget(preview_title)
        preview_header.addStretch(1)
        preview_header.addWidget(self.preview_badge)
        preview_layout.addLayout(preview_header)

        self.preview_label = QLabel("Drop a GIF or video to get started")
        self.preview_label.setObjectName("preview")
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setMinimumHeight(210)
        self.preview_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        preview_layout.addWidget(self.preview_label, 1)

        self.stats_label = QLabel("No file loaded")
        self.stats_label.setObjectName("stats")
        self.stats_label.setWordWrap(True)
        preview_layout.addWidget(self.stats_label)
        right.addWidget(preview_card, 1)

        # Settings card
        settings_card = QFrame()
        settings_card.setObjectName("card")
        settings_layout = QVBoxLayout(settings_card)
        settings_layout.setContentsMargins(14, 12, 14, 12)
        settings_layout.setSpacing(9)
        settings_title = QLabel("OUTPUT")
        settings_title.setObjectName("cardTitle")
        settings_layout.addWidget(settings_title)

        target_row = QHBoxLayout()
        target_row.setSpacing(8)
        target_label = QLabel("Target size")
        target_label.setObjectName("colHeader")
        target_row.addWidget(target_label)
        self.target_spin = QDoubleSpinBox()
        self.target_spin.setRange(0.05, 200.0)
        self.target_spin.setDecimals(2)
        self.target_spin.setSingleStep(0.25)
        self.target_spin.setSuffix(" MB")
        self.target_spin.setValue(5.0)
        self.target_spin.setFixedWidth(110)
        self.target_spin.setToolTip("Giffer aims for at most this size (in megabytes).")
        target_row.addWidget(self.target_spin)
        target_row.addStretch(1)
        self.loop_toggle = ToggleRow(
            "Loop forever",
            "On: the GIF repeats endlessly. Off: it plays once and stops.",
        )
        target_row.addWidget(self.loop_toggle)
        settings_layout.addLayout(target_row)

        # Trade-off columns
        grid = QHBoxLayout()
        grid.setSpacing(20)

        width_col = QVBoxLayout()
        width_col.setSpacing(5)
        w_header = QLabel("Resolution")
        w_header.setObjectName("colHeader")
        width_col.addWidget(w_header)
        self.width_start = ValueSlider(
            "Start", lambda v: f"{v} px", minimum=16, maximum=1920,
            value=720, even=True, single_step=8, page_step=48,
        )
        self.width_floor = ValueSlider(
            "Floor", lambda v: f"{v} px", minimum=16, maximum=720,
            value=160, even=True, single_step=8, page_step=48,
        )
        self.width_start.setToolTip("Maximum width Giffer will encode at.")
        self.width_floor.setToolTip("Giffer will not shrink the width below this.")
        width_col.addWidget(self.width_start)
        width_col.addWidget(self.width_floor)
        grid.addLayout(width_col, 1)

        fps_col = QVBoxLayout()
        fps_col.setSpacing(5)
        f_header = QLabel("Frame rate")
        f_header.setObjectName("colHeader")
        fps_col.addWidget(f_header)
        self.fps_start = ValueSlider(
            "Start", lambda v: f"{v} fps", minimum=1, maximum=30,
            value=15, single_step=1, page_step=3,
        )
        self.fps_floor = ValueSlider(
            "Floor", lambda v: f"{v} fps", minimum=1, maximum=15,
            value=6, single_step=1, page_step=3,
        )
        self.fps_start.setToolTip("Maximum frame rate Giffer will encode at.")
        self.fps_floor.setToolTip("Giffer will not drop the frame rate below this.")
        fps_col.addWidget(self.fps_start)
        fps_col.addWidget(self.fps_floor)
        grid.addLayout(fps_col, 1)

        colors_col = QVBoxLayout()
        colors_col.setSpacing(5)
        c_header = QLabel("Colors")
        c_header.setObjectName("colHeader")
        colors_col.addWidget(c_header)
        self.colors_start = ValueSlider(
            "Start", lambda v: f"{v}", value=256, stops=COLOR_STOPS
        )
        self.colors_floor = ValueSlider(
            "Floor", lambda v: f"{v}", value=16, stops=COLOR_STOPS
        )
        self.colors_start.setToolTip("Palette size at the start (GIF supports up to 256).")
        self.colors_floor.setToolTip("Smallest palette Giffer may reduce to.")
        colors_col.addWidget(self.colors_start)
        colors_col.addWidget(self.colors_floor)
        grid.addLayout(colors_col, 1)
        settings_layout.addLayout(grid)

        extra_row = QHBoxLayout()
        extra_row.setSpacing(8)
        priority_label = QLabel("Sacrifice first")
        priority_label.setObjectName("colHeader")
        extra_row.addWidget(priority_label)
        self.priority_combo = QComboBox()
        for value, label in PRIORITIES:
            self.priority_combo.addItem(label, userData=value)
        self.priority_combo.setToolTip(
            "Which quality axis Giffer should give up first when it needs to shrink the file."
        )
        self.priority_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        extra_row.addWidget(self.priority_combo, 1)
        self.dither_toggle = ToggleRow(
            "Dithering",
            "On: smoother gradients that use more space. Off: smaller files with visible banding.",
        )
        extra_row.addWidget(self.dither_toggle)
        settings_layout.addLayout(extra_row)

        hint = QLabel(
            "Start values are the ceilings; floors are the limits the fitter may not cross."
        )
        hint.setObjectName("tiny")
        hint.setWordWrap(True)
        settings_layout.addWidget(hint)
        right.addWidget(settings_card)

        # Action area
        self.status_label = QLabel("Ready")
        self.status_label.setObjectName("status")
        self.status_label.setWordWrap(True)
        right.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setVisible(False)
        right.addWidget(self.progress_bar)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.fit_button = QPushButton("Fit GIF")
        self.fit_button.setObjectName("primary")
        self.fit_button.setMinimumHeight(42)
        self.fit_button.setToolTip("Encode and shrink until it fits (Ctrl/Cmd+Enter).")
        actions.addWidget(self.fit_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setMinimumHeight(42)
        self.cancel_button.setVisible(False)
        actions.addWidget(self.cancel_button)
        actions.addStretch(1)
        self.reveal_button = QPushButton("Show in folder")
        self.reveal_button.setObjectName("link")
        self.reveal_button.setVisible(False)
        actions.addWidget(self.reveal_button)
        self.save_button = QPushButton("Save GIF…")
        self.save_button.setObjectName("saveButton")
        self.save_button.setMinimumHeight(42)
        self.save_button.setToolTip("Save the finished GIF wherever you like (Ctrl/Cmd+S).")
        actions.addWidget(self.save_button)
        right.addLayout(actions)

        self._controls: list[QWidget] = [
            self.drop_zone,
            self.profile_combo,
            self.save_profile_button,
            self.delete_profile_button,
            self.target_spin,
            self.loop_toggle,
            self.width_start,
            self.width_floor,
            self.fps_start,
            self.fps_floor,
            self.colors_start,
            self.colors_floor,
            self.priority_combo,
            self.dither_toggle,
        ]

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        self.open_action = QAction("Open…", self)
        self.open_action.setShortcut(QKeySequence.StandardKey.Open)
        self.open_action.triggered.connect(self._browse)
        file_menu.addAction(self.open_action)

        self.fit_action = QAction("Fit GIF", self)
        self.fit_action.setShortcut(QKeySequence("Ctrl+Return"))
        self.fit_action.triggered.connect(self._start_fit)
        file_menu.addAction(self.fit_action)

        self.save_action = QAction("Save GIF As…", self)
        self.save_action.setShortcut(QKeySequence.StandardKey.Save)
        self.save_action.triggered.connect(self._save_result)
        file_menu.addAction(self.save_action)

        file_menu.addSeparator()
        quit_action = QAction("Quit", self)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)

    def _connect_signals(self) -> None:
        self.drop_zone.clicked.connect(self._browse)
        self.drop_zone.fileDropped.connect(self.load_file)
        self.locate_button.clicked.connect(self._locate_ffmpeg)

        self.profile_combo.currentIndexChanged.connect(self._on_profile_selected)
        self.save_profile_button.clicked.connect(self._save_profile)
        self.delete_profile_button.clicked.connect(self._delete_profile)

        self.target_spin.valueChanged.connect(self._mark_modified)
        self.loop_toggle.toggled.connect(self._mark_modified)
        self.dither_toggle.toggled.connect(self._mark_modified)
        self.priority_combo.currentIndexChanged.connect(self._mark_modified)

        self.width_start.changed.connect(self._on_width_start)
        self.width_floor.changed.connect(self._on_width_floor)
        self.fps_start.changed.connect(self._on_fps_start)
        self.fps_floor.changed.connect(self._on_fps_floor)
        self.colors_start.changed.connect(self._on_colors_start)
        self.colors_floor.changed.connect(self._on_colors_floor)

        self.fit_button.clicked.connect(self._start_fit)
        self.cancel_button.clicked.connect(self._cancel_fit)
        self.save_button.clicked.connect(self._save_result)
        self.reveal_button.clicked.connect(self._reveal_saved)

        self._rebuild_profile_combo(select_name=self.profiles[0].name)

    # ---------------------------------------------------------- profiles UI
    def _rebuild_profile_combo(self, select_name: str | None = None) -> None:
        self.profiles = list(BUILTIN_PROFILES) + list(self.custom_profiles)
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for prof in self.profiles:
            label = prof.name if not prof.custom else f"★ {prof.name}"
            self.profile_combo.addItem(label, userData=prof.name)
        index = 0
        if select_name:
            for i, prof in enumerate(self.profiles):
                if prof.name == select_name:
                    index = i
                    break
        self.profile_combo.setCurrentIndex(index)
        self.profile_combo.blockSignals(False)

    def _profile_by_name(self, name: str | None) -> Profile:
        if name:
            for prof in self.profiles:
                if prof.name == name:
                    return prof
        return self.profiles[0]

    def _current_profile(self) -> Profile:
        return self._profile_by_name(self.profile_combo.currentData())

    def _find_profile(self, name: str) -> Profile:
        return self._profile_by_name(name)

    def _on_profile_selected(self, index: int) -> None:
        if index < 0:
            return
        self._apply_profile(self.profiles[index])

    def _configure_limits_for_source(self, source: SourceInfo | None) -> None:
        if source is None:
            self._width_min, self._width_max = 16, 1920
            self._fps_min, self._fps_max = 1, 30
        else:
            self._width_max = max(8, int(source.width))
            self._width_min = min(16, self._width_max)
            if self._width_min % 2:
                self._width_min = max(2, self._width_min - 1)
            self._fps_max = max(1, min(60, int(math.ceil(source.fps - 1e-6))))
            self._fps_min = 1

    def _clamp_controls_to_source(self, source: SourceInfo) -> None:
        """Keep current control values but clamp them to what the source allows."""
        self._configure_limits_for_source(source)
        self._applying = True
        try:
            ws = min(self.width_start.value(), self._width_max)
            ws = max(self._width_min, ws - (ws % 2))
            wf = min(self.width_floor.value(), ws)
            wf = max(self._width_min, wf - (wf % 2))
            # Widen ranges first, otherwise values clamp against stale bounds.
            self.width_start.set_range(self._width_min, self._width_max)
            self.width_floor.set_range(self._width_min, self._width_max)
            self.width_start.set_value(ws, emit=False)
            self.width_floor.set_value(wf, emit=False)
            self.width_start.set_range(wf, self._width_max)
            self.width_floor.set_range(self._width_min, ws)

            fs = max(self._fps_min, min(self.fps_start.value(), self._fps_max))
            ff = max(self._fps_min, min(self.fps_floor.value(), fs))
            self.fps_start.set_range(self._fps_min, self._fps_max)
            self.fps_floor.set_range(self._fps_min, self._fps_max)
            self.fps_start.set_value(fs, emit=False)
            self.fps_floor.set_value(ff, emit=False)
            self.fps_start.set_range(ff, self._fps_max)
            self.fps_floor.set_range(self._fps_min, fs)

            start_raw = self.colors_start.raw()
            floor_raw = min(self.colors_floor.raw(), start_raw)
            self.colors_start.set_raw_bounds(0, len(COLOR_STOPS) - 1)
            self.colors_floor.set_raw_bounds(0, len(COLOR_STOPS) - 1)
            self.colors_start.set_raw(start_raw, emit=False)
            self.colors_floor.set_raw(floor_raw, emit=False)
            self.colors_floor.set_raw_bounds(0, start_raw)
            self.colors_start.set_raw_bounds(floor_raw, len(COLOR_STOPS) - 1)
        finally:
            self._applying = False

    def _apply_profile(self, profile: Profile) -> None:
        self._applying = True
        try:
            # width
            w_start = min(int(profile.max_width), self._width_max)
            w_start = max(self._width_min, w_start - (w_start % 2))
            w_floor = min(int(profile.min_width), w_start)
            w_floor = max(self._width_min, w_floor - (w_floor % 2))
            # Widen ranges first, otherwise values clamp against stale bounds.
            self.width_start.set_range(self._width_min, self._width_max)
            self.width_floor.set_range(self._width_min, self._width_max)
            self.width_start.set_value(w_start, emit=False)
            self.width_floor.set_value(w_floor, emit=False)
            self.width_start.set_range(w_floor, self._width_max)
            self.width_floor.set_range(self._width_min, w_start)

            # fps
            fps_start = max(self._fps_min, min(int(profile.max_fps), self._fps_max))
            fps_floor = max(self._fps_min, min(int(profile.min_fps), fps_start))
            self.fps_start.set_range(self._fps_min, self._fps_max)
            self.fps_floor.set_range(self._fps_min, self._fps_max)
            self.fps_start.set_value(fps_start, emit=False)
            self.fps_floor.set_value(fps_floor, emit=False)
            self.fps_start.set_range(fps_floor, self._fps_max)
            self.fps_floor.set_range(self._fps_min, fps_start)

            # colors (discrete stops, slider positions are indexes)
            start_raw = self.colors_start._raw_for_value(int(profile.max_colors))
            floor_raw = min(
                start_raw, self.colors_floor._raw_for_value(int(profile.min_colors))
            )
            self.colors_start.set_raw_bounds(0, len(COLOR_STOPS) - 1)
            self.colors_floor.set_raw_bounds(0, len(COLOR_STOPS) - 1)
            self.colors_start.set_raw(start_raw, emit=False)
            self.colors_floor.set_raw(floor_raw, emit=False)
            self.colors_floor.set_raw_bounds(0, start_raw)
            self.colors_start.set_raw_bounds(floor_raw, len(COLOR_STOPS) - 1)

            self.target_spin.setValue(max(0.05, min(200.0, float(profile.target_mb))))
            self.loop_toggle.setChecked(bool(profile.loop))
            self.dither_toggle.setChecked(bool(profile.dither))
            idx = self.priority_combo.findData(profile.priority)
            self.priority_combo.setCurrentIndex(idx if idx >= 0 else 0)

            self.profile_desc.setText(describe_profile(profile))
            self.dirty_label.setVisible(False)
        finally:
            self._applying = False
        self._update_delete_button()

    def _update_delete_button(self) -> None:
        profile = self._current_profile()
        self.delete_profile_button.setEnabled(bool(profile.custom) and not self._busy)

    def _mark_modified(self, *args) -> None:
        if self._applying:
            return
        self.dirty_label.setVisible(True)

    def _snapshot_profile(self, name: str) -> Profile:
        return Profile(
            name=name,
            target_mb=round(float(self.target_spin.value()), 2),
            max_width=int(self.width_start.value()),
            min_width=int(self.width_floor.value()),
            max_fps=int(self.fps_start.value()),
            min_fps=int(self.fps_floor.value()),
            max_colors=int(self.colors_start.value()),
            min_colors=int(self.colors_floor.value()),
            dither=bool(self.dither_toggle.isChecked()),
            loop=bool(self.loop_toggle.isChecked()),
            priority=str(self.priority_combo.currentData()),
            description="",
            custom=True,
        )

    def _save_profile(self) -> None:
        if self._busy:
            return
        name, ok = QInputDialog.getText(
            self, "Save profile", "Profile name:", text="My profile"
        )
        if not ok:
            return
        name = name.strip()
        if not name:
            QMessageBox.warning(self, "Save profile", "Please give the profile a name.")
            return
        if name in builtin_names():
            QMessageBox.warning(
                self,
                "Save profile",
                f"“{name}” is a built-in profile name. Pick another name.",
            )
            return
        existing = next((p for p in self.custom_profiles if p.name == name), None)
        if existing is not None:
            answer = QMessageBox.question(
                self,
                "Overwrite profile",
                f"A profile called “{name}” already exists. Replace it?",
            )
            if answer != QMessageBox.Yes:
                return
        profile = self._snapshot_profile(name)
        if existing is not None:
            self.custom_profiles = [
                profile if p.name == name else p for p in self.custom_profiles
            ]
        else:
            self.custom_profiles.append(profile)
        save_custom_profiles(self.custom_profiles)
        self._rebuild_profile_combo(select_name=name)
        self._apply_profile(self._find_profile(name))
        self._set_status(f"Saved profile “{name}”.", "ok")

    def _delete_profile(self) -> None:
        if self._busy:
            return
        profile = self._current_profile()
        if not profile.custom:
            return
        answer = QMessageBox.question(
            self, "Delete profile", f"Delete the custom profile “{profile.name}”?"
        )
        if answer != QMessageBox.Yes:
            return
        self.custom_profiles = [
            p for p in self.custom_profiles if p.name != profile.name
        ]
        save_custom_profiles(self.custom_profiles)
        self._rebuild_profile_combo(select_name=self.profiles[0].name)
        self._apply_profile(self.profiles[0])
        self._set_status(f"Deleted profile “{profile.name}”.", "")

    # ------------------------------------------------------- slider handlers
    def _on_width_start(self) -> None:
        if self._applying:
            return
        start = self.width_start.value()
        if self.width_floor.value() > start:
            self.width_floor.set_value(start, emit=False)
        self.width_floor.set_range(self._width_min, start)
        self._mark_modified()

    def _on_width_floor(self) -> None:
        if self._applying:
            return
        floor = self.width_floor.value()
        if self.width_start.value() < floor:
            self.width_start.set_value(floor, emit=False)
        self.width_start.set_range(floor, self._width_max)
        self._mark_modified()

    def _on_fps_start(self) -> None:
        if self._applying:
            return
        start = self.fps_start.value()
        if self.fps_floor.value() > start:
            self.fps_floor.set_value(start, emit=False)
        self.fps_floor.set_range(self._fps_min, start)
        self._mark_modified()

    def _on_fps_floor(self) -> None:
        if self._applying:
            return
        floor = self.fps_floor.value()
        if self.fps_start.value() < floor:
            self.fps_start.set_value(floor, emit=False)
        self.fps_start.set_range(floor, self._fps_max)
        self._mark_modified()

    def _on_colors_start(self) -> None:
        if self._applying:
            return
        start_raw = self.colors_start.raw()
        if self.colors_floor.raw() > start_raw:
            self.colors_floor.set_raw(start_raw, emit=False)
        self.colors_floor.set_raw_bounds(0, start_raw)
        self._mark_modified()

    def _on_colors_floor(self) -> None:
        if self._applying:
            return
        floor_raw = self.colors_floor.raw()
        if self.colors_start.raw() < floor_raw:
            self.colors_start.set_raw(floor_raw, emit=False)
        self.colors_start.set_raw_bounds(floor_raw, len(COLOR_STOPS) - 1)
        self._mark_modified()

    # -------------------------------------------------------- ffmpeg status
    def _update_ffmpeg_ui(self) -> None:
        if self.tools:
            self.ffmpeg_chip.setText("● FFmpeg ready")
            self.ffmpeg_chip.setProperty("state", "ok")
            self.banner.setVisible(False)
        else:
            self.ffmpeg_chip.setText("● FFmpeg missing")
            self.ffmpeg_chip.setProperty("state", "missing")
            self.banner.setVisible(True)
        repolish(self.ffmpeg_chip)
        self._update_action_states()

    def _locate_ffmpeg(self) -> None:
        filters = "Executables (*.exe);;All files (*)" if os.name == "nt" else "All files (*)"
        path, _ = QFileDialog.getOpenFileName(
            self, "Select the ffmpeg executable", str(Path.home()), filters
        )
        if not path:
            return
        tools = verify_ffmpeg_pair(path)
        if not tools:
            QMessageBox.warning(
                self,
                "FFmpeg not found",
                "Choose the ffmpeg binary itself (not ffprobe or another file). "
                "ffprobe must sit in the same folder as ffmpeg.",
            )
            return
        self.tools = tools
        self.settings["ffmpeg_path"] = str(tools.ffmpeg)
        save_json(SETTINGS_FILE, self.settings)
        self._update_ffmpeg_ui()
        self._update_action_states()
        self._set_status(f"Using FFmpeg at {tools.ffmpeg}", "ok")

    # ---------------------------------------------------------- source load
    def _browse(self) -> None:
        if self._busy:
            return
        start_dir = self._last_dir if Path(self._last_dir).is_dir() else str(Path.home())
        filters = (
            "Media files (*.gif *.GIF *.mp4 *.MP4 *.m4v *.M4V *.mov *.MOV *.webm *.WEBM "
            "*.mkv *.MKV *.avi *.AVI *.wmv *.WMV *.flv *.FLV);;All files (*)"
        )
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a GIF or video", start_dir, filters
        )
        if path:
            self.load_file(path)

    def load_file(self, path: str) -> None:
        if self._busy:
            self._set_status("Wait for the current fit to finish (or cancel it) first.", "warn")
            return
        if not self.tools:
            self._set_status(
                "FFmpeg is required before loading files. Use “Locate ffmpeg…”.", "warn"
            )
            self.banner.setVisible(True)
            return
        path_obj = Path(path).expanduser()
        try:
            source = probe_source(self.tools, path_obj)
        except FfmpegError as exc:
            QMessageBox.warning(self, "Could not read that file", str(exc))
            self._set_status("Could not read that file.", "error")
            return

        # Clear any previous result before swapping sources.
        self._stop_preview()
        self.result = None
        self.saved_path = None
        self.source = source
        self._last_dir = str(path_obj.parent)

        # Thumbnail + source preview
        poster_path = self._session_dir / "poster.png"
        try:
            if poster_path.exists():
                poster_path.unlink()
        except OSError:
            pass
        ok = extract_thumbnail(self.tools, source, poster_path, width=560)
        self._poster_pixmap = QPixmap(str(poster_path)) if ok else None
        if self._poster_pixmap is not None and self._poster_pixmap.isNull():
            self._poster_pixmap = None

        # Left panel contents
        self.drop_zone.set_compact(True)
        self.thumb_label.setVisible(self._poster_pixmap is not None)
        if self._poster_pixmap is not None:
            scaled = self._poster_pixmap.scaled(
                QSize(296, 140), Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
            self.thumb_label.setPixmap(scaled)
        metrics = QFontMetrics(self.file_name_label.font())
        self.file_name_label.setText(
            metrics.elidedText(path_obj.name, Qt.ElideMiddle, 292)
        )
        self.file_name_label.setToolTip(str(path_obj))
        kind = "GIF" if source.is_gif else (path_obj.suffix.upper().lstrip(".") or "Video")
        self.file_meta_label.setText(
            f"{source.duration_label}  ·  {source.width}×{source.height}  ·  {fmt_fps(source.fps)}\n"
            f"{kind}  ·  {fmt_size(source.size_bytes)}"
        )
        self.file_name_label.setVisible(True)
        self.file_meta_label.setVisible(True)

        # Keep manual tweaks (clamped to the new source); otherwise re-apply
        # the selected profile's defaults clamped to this source.
        modified = not self.dirty_label.isHidden()
        if modified:
            self._clamp_controls_to_source(source)
        else:
            self._configure_limits_for_source(source)
            self._apply_profile(self._current_profile())

        self._show_source_preview()
        self._set_source_stats()
        self._set_status("Ready — press Fit GIF to build it.", "")
        self._update_action_states()

    # ------------------------------------------------------------- preview
    def _stop_preview(self) -> None:
        if self._preview_movie is not None:
            movie = self._preview_movie
            self._preview_movie = None
            try:
                movie.stop()
            except RuntimeError:
                pass
            self.preview_label.setMovie(None)
            movie.deleteLater()
        self._preview_kind = "none"

    def _show_empty_preview(self) -> None:
        self._stop_preview()
        self._preview_pixmap = None
        self.preview_label.setPixmap(QPixmap())
        self.preview_label.setText("Drop a GIF or video to get started")
        self.preview_badge.setText("no file loaded")
        self._set_stats("No file loaded", "")

    def _show_source_preview(self) -> None:
        self._stop_preview()
        if self.source is None:
            self._show_empty_preview()
            return
        self._preview_pixmap = self._poster_pixmap
        self._preview_kind = "poster"
        self.preview_badge.setText("source preview")
        if self._preview_pixmap is not None and not self._preview_pixmap.isNull():
            self.preview_label.setText("")
            self._apply_preview_scale()
        else:
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText("No preview available for this file")

    def _set_source_stats(self) -> None:
        if self.source is None:
            self._set_stats("No file loaded", "")
            return
        src = self.source
        self._set_stats(
            f"Source  ·  {src.duration_label}  ·  {src.width}×{src.height}  ·  "
            f"{fmt_fps(src.fps)}  ·  {fmt_size(src.size_bytes)}",
            "",
        )

    def _show_result_preview(self, gif_path: Path, width: int, height: int) -> None:
        self._stop_preview()
        self._movie_orig_size = (max(1, width), max(1, height))
        try:
            movie = QMovie(str(gif_path))
        except Exception:
            movie = None
        if movie is not None and movie.isValid():
            movie.setCacheMode(QMovie.CacheNone)
            self._preview_movie = movie
            self._preview_kind = "movie"
            self.preview_label.setText("")
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setMovie(movie)
            self.preview_badge.setText("result preview")
            self._apply_preview_scale()
            movie.start()
        else:
            self._preview_kind = "poster"
            self._preview_pixmap = self._poster_pixmap
            self.preview_badge.setText("result preview")
            self._apply_preview_scale()

    def _apply_preview_scale(self) -> None:
        if self._preview_kind == "movie" and self._preview_movie is not None:
            avail = self.preview_label.size()
            if avail.width() < 60 or avail.height() < 60:
                avail = QSize(680, 300)
            pad = 18
            w, h = self._movie_orig_size
            scale = max(0.05, min((avail.width() - pad) / w, (avail.height() - pad) / h))
            try:
                self._preview_movie.setScaledSize(
                    QSize(max(1, int(w * scale)), max(1, int(h * scale)))
                )
            except RuntimeError:
                pass
        elif self._preview_kind == "poster":
            if self._preview_pixmap is None or self._preview_pixmap.isNull():
                return
            avail = self.preview_label.size()
            if avail.width() < 60 or avail.height() < 60:
                avail = QSize(680, 300)
            pad = 18
            scaled = self._preview_pixmap.scaled(
                QSize(max(1, avail.width() - pad), max(1, avail.height() - pad)),
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
            self.preview_label.setPixmap(scaled)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "_resize_timer"):
            self._resize_timer.start()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._busy:
            event.ignore()
            return
        if event.mimeData().hasUrls() and any(u.isLocalFile() for u in event.mimeData().urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802
        if self._busy:
            event.ignore()
            return
        for url in event.mimeData().urls():
            if url.isLocalFile():
                event.acceptProposedAction()
                self.load_file(url.toLocalFile())
                return
        event.ignore()

    # ------------------------------------------------------ status helpers
    def _set_status(self, text: str, tone: str = "") -> None:
        self.status_label.setText(text)
        self.status_label.setProperty("tone", tone)
        repolish(self.status_label)

    def _set_stats(self, text: str, tone: str = "") -> None:
        self.stats_label.setText(text)
        self.stats_label.setProperty("tone", tone)
        repolish(self.stats_label)

    def _update_action_states(self) -> None:
        can_fit = not self._busy and self.source is not None and self.tools is not None
        self.fit_button.setEnabled(can_fit)
        self.fit_action.setEnabled(can_fit)
        self.cancel_button.setVisible(self._busy)
        self.cancel_button.setEnabled(self._busy)
        can_save = (not self._busy) and self.result is not None
        self.save_button.setEnabled(can_save)
        self.save_action.setEnabled(can_save)
        reveal = can_save and self.saved_path is not None and self.saved_path.exists()
        self.reveal_button.setVisible(bool(reveal))
        self.reveal_button.setEnabled(bool(reveal))

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in self._controls:
            widget.setEnabled(not busy)
        self.locate_button.setEnabled(not busy)
        self.progress_bar.setVisible(busy)
        if not busy:
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
        self._update_delete_button()
        self._update_action_states()

    # ----------------------------------------------------------- fit flow
    def _start_fit(self) -> None:
        if self._busy or self.source is None or self.tools is None:
            return
        if self._worker is not None and self._worker.isRunning():
            return

        req = FitRequest(
            target_bytes=int(round(self.target_spin.value() * 1024 * 1024)),
            max_width=int(self.width_start.value()),
            min_width=int(self.width_floor.value()),
            max_fps=float(self.fps_start.value()),
            min_fps=float(self.fps_floor.value()),
            max_colors=int(self.colors_start.value()),
            min_colors=int(self.colors_floor.value()),
            dither=bool(self.dither_toggle.isChecked()),
            loop=bool(self.loop_toggle.isChecked()),
            priority=str(self.priority_combo.currentData()),
        )

        # New work directory for this run.
        self._stop_preview()
        if self._work_dir is not None:
            shutil.rmtree(self._work_dir, ignore_errors=True)
        self._work_counter += 1
        self._work_dir = self._session_dir / f"work_{self._work_counter}"
        self._work_dir.mkdir(parents=True, exist_ok=True)

        self.result = None
        self.saved_path = None
        self._preview_pixmap = self._poster_pixmap
        self._preview_kind = "poster" if self._poster_pixmap is not None else "none"
        if self._preview_pixmap is not None and not self._preview_pixmap.isNull():
            self.preview_label.setText("")
            self.preview_label.setPixmap(QPixmap())
            self._apply_preview_scale()
        self.preview_badge.setText("fitting…")
        self._set_stats(f"Fitting to ≤ {fmt_size(req.target_bytes)}…", "")

        self._set_busy(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self._set_status("Fitting — starting ffmpeg…", "")

        worker = EncodeWorker(self.tools, self.source, req, self._work_dir, self)
        self._worker = worker
        worker.progress.connect(self._on_fit_progress)
        worker.done.connect(self._on_fit_done)
        worker.failed.connect(self._on_fit_failed)
        worker.cancelled.connect(self._on_fit_cancelled)
        worker.finished.connect(self._on_worker_finished)
        worker.start()

    def _on_worker_finished(self) -> None:
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.deleteLater()

    def _on_fit_progress(self, pass_index: int, fraction: float) -> None:
        fraction = max(0.0, min(1.0, float(fraction)))
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(int(round(fraction * 100)))
        if fraction >= 1.0:
            self._set_status(f"Fitting — pass {pass_index} encoded, checking size…", "")
        else:
            self._set_status(f"Fitting — pass {pass_index} · {int(fraction * 100)}%", "")

    def _on_fit_done(self, result: FitResult) -> None:
        self.result = result
        self._set_busy(False)
        best = result.best
        settings = best.settings

        out_w, out_h, out_fps = settings.width, 0, float(settings.fps)
        if self.tools is not None:
            try:
                info = probe_source(self.tools, best.path)
                out_w, out_h = info.width, info.height
                if info.duration > 0 and info.nb_frames:
                    out_fps = info.nb_frames / info.duration
                else:
                    out_fps = info.fps
            except FfmpegError:
                pass
        if out_h <= 0:
            if self.source is not None and self.source.width > 0:
                out_h = max(1, int(round(settings.width * self.source.height / self.source.width)))
            else:
                out_h = settings.width

        passes = len(result.attempts)
        stats = (
            f"{fmt_size(best.size_bytes)} / {fmt_size(result.target_bytes)}  ·  "
            f"{out_w}×{out_h}  ·  {fmt_fps(out_fps)}  ·  {settings.colors} colors  ·  "
            f"{passes} pass{'es' if passes != 1 else ''}"
        )
        if not settings.dither:
            stats += "  ·  dither off"
        if not settings.loop:
            stats += "  ·  plays once"

        self._show_result_preview(best.path, out_w, out_h)

        if result.ok:
            self._set_stats(stats, "ok")
            self._set_status(
                f"Fits! {fmt_size(best.size_bytes)} is under your {fmt_size(result.target_bytes)} target — "
                "save it wherever you like.",
                "ok",
            )
        else:
            self._set_stats("Best: " + stats, "warn")
            self._set_status(
                f"Couldn't reach {fmt_size(result.target_bytes)} within your minimums — the smallest "
                f"attempt was {fmt_size(best.size_bytes)}. Lower a floor or raise the target, "
                "or save this best attempt anyway.",
                "warn",
            )
        self._update_action_states()

    def _on_fit_failed(self, message: str) -> None:
        self._set_busy(False)
        self._show_source_preview()
        self._set_source_stats()
        self._set_status(f"FFmpeg failed: {message}", "error")
        self._update_action_states()
        QMessageBox.warning(self, "Encoding failed", message or "FFmpeg failed.")

    def _on_fit_cancelled(self) -> None:
        self._set_busy(False)
        self._show_source_preview()
        self._set_source_stats()
        self._set_status("Cancelled — nothing was changed.", "")
        self._update_action_states()

    def _cancel_fit(self) -> None:
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.cancel()
            self.cancel_button.setEnabled(False)
            self._set_status("Cancelling…", "")

    # ------------------------------------------------------------- saving
    def _default_save_name(self) -> str:
        if self.source is None:
            return "output.gif"
        src = self.source.path
        if src.suffix.lower() == ".gif":
            return f"{src.stem}-small.gif"
        return f"{src.stem}.gif"

    def _save_result(self) -> None:
        if self.result is None or self._busy:
            return
        best = self.result.best
        if not best.path.is_file():
            QMessageBox.warning(
                self, "Save GIF", "The temporary GIF is no longer available. Fit again."
            )
            return
        start_dir = Path(self._last_dir)
        if not start_dir.is_dir():
            start_dir = Path.home()
        suggested = str(start_dir / self._default_save_name())
        path, _ = QFileDialog.getSaveFileName(
            self, "Save GIF", suggested, "GIF image (*.gif);;All files (*)"
        )
        if not path:
            return
        dest = Path(path)
        if dest.suffix.lower() != ".gif":
            dest = dest.with_suffix(dest.suffix + ".gif") if dest.suffix else dest.with_suffix(".gif")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(best.path, dest)
        except OSError as exc:
            QMessageBox.critical(self, "Could not save GIF", f"{dest}\n\n{exc}")
            self._set_status(f"Could not save to {dest}: {exc}", "error")
            return
        self.saved_path = dest
        self._last_dir = str(dest.parent)
        self._set_status(f"Saved to {dest}", "ok")
        self._update_action_states()

    def _reveal_saved(self) -> None:
        path = self.saved_path
        if path is None or not path.exists():
            return
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-R", str(path)])
            elif os.name == "nt":
                subprocess.Popen(["explorer", f"/select,{path}"])
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
        except OSError:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    # ------------------------------------------------------------- closing
    def closeEvent(self, event) -> None:  # noqa: N802
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.cancel()
            if not worker.wait(2500):
                worker.terminate()
                worker.wait(500)
        self._stop_preview()
        shutil.rmtree(self._session_dir, ignore_errors=True)
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)
    app.setStyle("Fusion")
    font = QFontDatabase.systemFont(QFontDatabase.GeneralFont)
    app.setFont(font)
    apply_dark_palette(app)
    app.setStyleSheet(STYLESHEET)
    window = MainWindow()
    window.show()
    return app.exec()
