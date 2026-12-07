"""Options of the album video: container (and with it the audio codec), transition length, parallel workers. The frame size, codec and
encoder come from the Editor's export settings, so a single place decides them."""
from __future__ import annotations

import os
from dataclasses import dataclass

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QSpinBox, QVBoxLayout

from marea.ui import lang
from marea.ui.widgets import ToggleSwitch

MAX_WORKERS = 4  # the GPU's encoder sessions and memory (each worker holds a full set of decoded video frames) cap the useful number


@dataclass(frozen=True)
class VideoOptions:
    container: str
    transition_ms: float
    workers: int
    reduce_motion: bool = False
    bridge_moments: bool = False


def bridge_moments_setting(settings: QSettings) -> bool:
    """Whether a song's last emotional moment may run through the track change (off unless the user turned it on)."""
    return settings.value("album/bridge_moments", False, type=bool)


def reduce_motion_setting(settings: QSettings) -> bool:
    """The Album's Reduced motion: what the user last chose, first seeded from the system setting (as the Style tab does)."""
    from marea.ui.editor.page import system_reduces_motion
    return settings.value("album/reduce_motion", system_reduces_motion(), type=bool)


def default_workers() -> int:
    return max(1, min(2, (os.cpu_count() or 2) // 2))


class AlbumVideoDialog(QDialog):
    def __init__(self, settings: QSettings, size: tuple[int, int], parent=None):
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle(lang.t("album.video.title"))
        self.setMinimumWidth(420)
        col = QVBoxLayout(self)
        frame = QLabel(lang.t("album.video.frame", size=f"{size[0]}×{size[1]}"))
        frame.setObjectName("Muted")
        col.addWidget(frame)
        form = QFormLayout()
        self.container = QComboBox()
        for key, label in (("mp4", lang.t("album.video.mp4")), ("mkv", lang.t("album.video.mkv")), ("mov", lang.t("album.video.mov"))):
            self.container.addItem(label, key)
        saved = str(settings.value("album/container", "mp4"))
        self.container.setCurrentIndex(max(0, self.container.findData(saved)))
        self.transition = QDoubleSpinBox()
        self.transition.setRange(0.0, 6.0)
        self.transition.setSingleStep(0.5)
        self.transition.setDecimals(1)
        self.transition.setValue(float(settings.value("album/transition_s", 2.0)))
        self.workers = QSpinBox()
        self.workers.setRange(1, MAX_WORKERS)
        self.workers.setValue(int(settings.value("album/workers", default_workers())))
        form.addRow(lang.t("album.video.container"), self.container)
        form.addRow(lang.t("album.video.transition"), self.transition)
        form.addRow(lang.t("album.video.workers"), self.workers)
        self.reduce_motion = ToggleSwitch()
        self.reduce_motion.setText(lang.t("album.video.reduceMotion"))
        self.reduce_motion.setToolTip(lang.t("album.video.reduceMotionTip"))
        self.reduce_motion.setChecked(reduce_motion_setting(settings))
        form.addRow(self.reduce_motion)
        self.bridge_moments = ToggleSwitch()
        self.bridge_moments.setText(lang.t("album.video.bridgeMoments"))
        self.bridge_moments.setToolTip(lang.t("album.video.bridgeMomentsTip"))
        self.bridge_moments.setChecked(bridge_moments_setting(settings))
        form.addRow(self.bridge_moments)
        col.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        col.addWidget(buttons)

    def options(self) -> VideoOptions:
        return VideoOptions(str(self.container.currentData()), self.transition.value() * 1000.0, self.workers.value(), self.reduce_motion.isChecked(),
                            self.bridge_moments.isChecked())

    def accept(self):
        o = self.options()
        self.settings.setValue("album/container", o.container)
        self.settings.setValue("album/transition_s", o.transition_ms / 1000.0)
        self.settings.setValue("album/workers", o.workers)
        self.settings.setValue("album/reduce_motion", o.reduce_motion)
        self.settings.setValue("album/bridge_moments", o.bridge_moments)
        super().accept()
