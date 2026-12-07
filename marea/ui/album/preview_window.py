"""Album preview window: plays one song, or the seconds around a boundary, through the very `AlbumScene` the export renders."""
from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from marea.album.model import AlbumProject
from marea.album.scene import AlbumScene
from marea.engine.engine import Params
from marea.render.scene import Style
from marea.ui import lang, theme
from marea.ui.preview import PreviewWidget
from marea.ui.widgets import ClickSeekSlider, CoalescedAction, fmt_ms

SCRUB_MAX = 10000


class AlbumPreviewDialog(QDialog):
    def __init__(self, album: AlbumProject, window_ms: tuple[float, float], audio, title: str, canvas: tuple[int, int],
                 transition_ms: float = 2000.0, prefer_gpu: bool = True, parent=None, moment_plans: dict | None = None,
                 params: Params | None = None, bridge_moments: bool = False, wordfx_plans: dict | None = None):
        """`window_ms` is album time; `audio` the matching `window_audio` (48 kHz, starts at window_ms[0])."""
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(420, 640) if canvas[1] >= canvas[0] else self.resize(760, 520)
        lo, hi = window_ms
        col = QVBoxLayout(self)
        self.preview = PreviewWidget(prefer_gpu=prefer_gpu)
        col.addWidget(self.preview, 1)  # before the project: its parents decide whether it may use a GL view
        self.preview.set_canvas(canvas)
        stand_in = SimpleNamespace(audio_samples=audio, audio_offset_ms=-lo)  # file_ms = album_ms - lo
        self.preview.set_project(stand_in, Style(), Params(), window_ms, scene_factory=lambda ctx, size, asy, cb: AlbumScene(
            album, size, ctx=ctx, params=Params(**vars(params or Params())), transition_ms=transition_ms, async_video=asy, on_video_frame=cb,
            moment_plans=moment_plans, bridge_moments=bridge_moments, wordfx_plans=wordfx_plans))
        row = QHBoxLayout()
        self.btn_play = QPushButton()
        self.btn_play.setObjectName("IconBtn")
        self.btn_play.setFixedSize(36, 36)
        self.btn_play.setCursor(Qt.PointingHandCursor)
        lang.bind(self.btn_play, "editor.playPause", "setToolTip")
        self.btn_play.clicked.connect(lambda: self.preview.set_playing(not self.preview.playing))
        self.scrub = ClickSeekSlider(Qt.Horizontal)
        self.scrub.setRange(0, SCRUB_MAX)
        self._scrub_action = CoalescedAction(16, self._flush_scrub, self)
        self.scrub.valueChanged.connect(self._on_scrub)
        self.scrub.sliderReleased.connect(self._scrub_action.flush)
        self.time = QLabel(f"{fmt_ms(0)} / {fmt_ms(hi - lo)}")
        self.time.setObjectName("Caption")
        for w in (self.btn_play, self.scrub, self.time):
            row.addWidget(w, 1 if w is self.scrub else 0)
        col.addLayout(row)
        self.preview.position.connect(self._on_position)
        self.preview.playing_changed.connect(lambda _: self._icon())
        self._icon()

    def _icon(self):
        self.btn_play.setIcon(theme.icon("pause" if self.preview.playing else "play", theme.current.text, 18))

    def _on_scrub(self, v: int):
        if not self.scrub.isSliderDown():  # keyboard and page steps: a full seek at once
            self.preview.seek(v / SCRUB_MAX * self.preview.duration)
        elif not self._scrub_action.is_active():
            self._scrub_action.schedule()

    def _flush_scrub(self):  # like the Editor: short pre-roll while dragging, the full one on release
        self.preview.seek(self.scrub.value() / SCRUB_MAX * self.preview.duration, fast=self.scrub.isSliderDown())

    def _on_position(self, ms: float, total: float):
        self.time.setText(f"{fmt_ms(ms)} / {fmt_ms(total)}")
        if not self.scrub.isSliderDown():
            self.scrub.blockSignals(True)
            self.scrub.setValue(round(min(1.0, ms / total) * SCRUB_MAX))
            self.scrub.blockSignals(False)

    def done(self, r: int):
        self.preview.shutdown()  # stops the audio and frees the GL context before the window goes
        super().done(r)
