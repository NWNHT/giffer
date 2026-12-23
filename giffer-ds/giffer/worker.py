"""Background encoder thread."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QWidget

from .ffmpeg_backend import CancelledError, FfmpegError, FfmpegTools, encode_gif
from .models import FitRequest, GifSettings, SourceInfo
from .solver import fit_gif


class EncodeWorker(QThread):
    progress = Signal(int, float)
    done = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        tools: FfmpegTools,
        source: SourceInfo,
        req: FitRequest,
        work_dir: Path,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.tools = tools
        self.source = source
        self.req = req
        self.work_dir = work_dir
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._proc = None

    def cancel(self) -> None:
        self._cancel.set()
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _register_process(self, proc) -> None:
        with self._lock:
            self._proc = proc
        if self._cancel.is_set() and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _encode(self, settings: GifSettings, out_path: Path, progress_cb) -> int:
        return encode_gif(
            self.tools,
            self.source,
            settings,
            out_path,
            progress_cb=progress_cb,
            on_process=self._register_process,
            is_cancelled=self._cancel.is_set,
        )

    def run(self) -> None:
        try:
            def on_pass_progress(index: int, fraction: float) -> None:
                self.progress.emit(index, fraction)

            result = fit_gif(
                self.source,
                self.req,
                self.work_dir,
                self._encode,
                is_cancelled=self._cancel.is_set,
                on_progress=on_pass_progress,
            )
            if self._cancel.is_set():
                self.cancelled.emit()
                return
            self.done.emit(result)
        except CancelledError:
            self.cancelled.emit()
        except FfmpegError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # pragma: no cover - defensive
            self.failed.emit(f"Unexpected error: {exc}")