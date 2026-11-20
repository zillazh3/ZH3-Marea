"""Qt side of the album render: the same signals as `ExportRunner`, so the export queue drives both. The orchestration is mostly waiting
(chunk workers are separate processes, ffmpeg runs on its own), so it lives in a plain thread of the app."""
from __future__ import annotations

import threading
import traceback

from PySide6.QtCore import QObject, Signal

from marea.album.render import AlbumJob, AlbumProgress, AlbumRenderCancelled, render_album


class AlbumRunner(QObject):
    progress = Signal(int, int, float)  # frames done, total, seconds left (-1: not known yet)
    detail = Signal(object)  # AlbumProgress: stage, song, fps, speed
    finished = Signal(str)
    failed = Signal(str, str)  # user message, technical detail
    cancelled = Signal()
    _event = Signal(object)  # worker thread -> UI thread

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self._cancel: threading.Event | None = None
        self._event.connect(self._dispatch)

    @property
    def running(self) -> bool:
        return self._thread is not None

    def start(self, job: AlbumJob):
        self._cancel = cancel = threading.Event()

        def work():
            try:
                path = render_album(job, lambda p: self._event.emit(p), cancel.is_set)
                self._event.emit(("done", str(path)))
            except AlbumRenderCancelled:
                self._event.emit(("cancelled",))
            except Exception as e:  # the message reaches the UI; the traceback goes to the console
                self._event.emit(("error", str(e), traceback.format_exc()))

        self._thread = threading.Thread(target=work, daemon=True, name="album-render")
        self._thread.start()

    def cancel(self):
        if self._cancel is not None:
            self._cancel.set()  # the orchestrator stops the workers; finished chunks stay for a later resume

    def shutdown(self, timeout: float = 10.0):
        if self._thread is None:
            return
        self.cancel()
        self._thread.join(timeout=timeout)

    def _dispatch(self, msg):
        if isinstance(msg, AlbumProgress):
            self.detail.emit(msg)
            self.progress.emit(msg.done, max(1, msg.total), -1.0 if msg.eta is None else float(msg.eta))
            return
        self._thread = self._cancel = None
        kind = msg[0]
        {"done": lambda: self.finished.emit(msg[1]), "cancelled": self.cancelled.emit,
         "error": lambda: self.failed.emit(msg[1], msg[2])}[kind]()
