"""«Pliegue» tab of the Editor (Pliegue mode only). The look lives in QSettings (and in presets); the chorus marks belong to the
song, so they travel with the project."""
from PySide6.QtWidgets import (QCheckBox, QFormLayout, QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget)

from marea.export.ffmpeg import ALPHA_TARGETS
from marea.model.pliegue import PliegueOptions
from marea.render.pliegue import chorus_lines
from marea.ui import lang, theme
from marea.ui.editor.style_tab import form_row
from marea.ui.widgets import CoalescedAction, SliderRow, blocked_signals, make_button

# FxSettings field -> (QSettings key, slider scale, lo, hi); a preset stores the value, QSettings the slider position
SLIDERS = {
    "pl_intensity": ("pliegue/intensity", 100, 0, 100),
    "pl_folds": ("pliegue/folds", 1, 2, 4),
    "pl_speed": ("pliegue/speed", 100, 50, 200),
    "pl_texture": ("pliegue/texture", 100, 0, 100),
    "pl_light": ("pliegue/light", 1, -80, 80),
}
CHECKS = {"pl_semantic": "pliegue/semantic", "pl_oleaje": "pliegue/oleaje", "pl_wave": "pliegue/wave"}
LABELS = {"pl_intensity": "pliegue.intensity", "pl_folds": "pliegue.folds", "pl_speed": "pliegue.speed",
          "pl_texture": "pliegue.texture", "pl_light": "pliegue.light", "pl_semantic": "pliegue.semantic",
          "pl_oleaje": "pliegue.oleaje", "pl_wave": "pliegue.wave"}


def _ranges(lines) -> str:
    """{0,1,2,5} -> "1-3, 6" (as the editor numbers the lines)."""
    out = []
    for i in sorted(lines):
        if out and i == out[-1][1] + 1:
            out[-1][1] = i
        else:
            out.append([i, i])
    return ", ".join(str(a + 1) if a == b else f"{a + 1}-{b + 1}" for a, b in out)


class PliegueController:
    def __init__(self, editor):
        self.ed = editor
        self.chorus = None  # manual line indices, or None = automatic
        self.sliders, self.checks = {}, {}
        self._action = None

    # ---------------- values ----------------
    def values(self) -> dict:
        """The look as FxSettings fields (what a preset captures)."""
        defaults, out = PliegueOptions(), {}
        names = {"pl_intensity": "intensity", "pl_folds": "folds", "pl_speed": "fold_speed", "pl_texture": "texture",
                 "pl_light": "light_deg", "pl_semantic": "semantic_on", "pl_oleaje": "oleaje_on", "pl_wave": "chorus_wave"}
        for field, (key, scale, lo, hi) in SLIDERS.items():
            fallback = round(getattr(defaults, names[field]) * scale)
            try:
                value = int(self.ed.settings.value(key, fallback, type=int))
            except (TypeError, ValueError, OverflowError):
                value = fallback
            out[field] = max(lo, min(hi, value)) / scale
        for field, key in CHECKS.items():
            out[field] = self.ed.settings.value(key, getattr(defaults, names[field]), type=bool)
        return out

    def apply_look(self, fx):
        for field, (key, scale, lo, hi) in SLIDERS.items():
            self.ed.settings.setValue(key, max(lo, min(hi, round(getattr(fx, field) * scale))))
        for field, key in CHECKS.items():
            self.ed.settings.setValue(key, bool(getattr(fx, field)))
        self.sync()

    def options(self, target: str, *, reduced: bool, palette: tuple) -> PliegueOptions:
        v = self.values()
        transparent = target in ALPHA_TARGETS
        return PliegueOptions(
            intensity=v["pl_intensity"], folds=int(v["pl_folds"]), fold_speed=v["pl_speed"], texture=v["pl_texture"],
            light_deg=v["pl_light"], chorus_wave=v["pl_wave"], semantic_on=v["pl_semantic"], oleaje_on=v["pl_oleaje"],
            chorus_lines=self.chorus,
            reduced=reduced, palette=palette, transparent=transparent,
            watermark=not transparent or self.ed.settings.value("export/alpha_watermark", True, type=bool),
        )

    # ---------------- project ----------------
    def load(self, data):
        """Project data is untrusted: only the expected types and sizes are kept."""
        data = data if isinstance(data, dict) else {}
        lines = data.get("chorus")
        self.chorus = (tuple(sorted({i for i in lines if type(i) is int and 0 <= i < 5000}))
                       if isinstance(lines, list) else None)
        self.sync()

    def state(self) -> dict:
        out = {}
        if self.chorus is not None:
            out["chorus"] = list(self.chorus)
        return out

    # ---------------- build ----------------
    def build_tab(self) -> QWidget:
        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(0, theme.SPACE[3], 0, 0)
        box.setSpacing(theme.SPACE[2])
        formats = {"pl_intensity": lambda v: f"{v} %", "pl_folds": str, "pl_speed": lambda v: f"{v} %",
                   "pl_texture": lambda v: f"{v} %", "pl_light": lambda v: f"{v}°"}
        form = self._form(box)
        for field, (_, _, lo, hi) in SLIDERS.items():
            row = self.sliders[field] = SliderRow(lo, hi, lo, formats[field])
            form_row(form, LABELS[field], row)
        for field in CHECKS:
            check = self.checks[field] = QCheckBox()
            lang.bind(check, LABELS[field])
            box.addWidget(check)

        self._title(box, "pliegue.chorus")
        self.lb_chorus = QLabel()
        self.lb_chorus.setObjectName("Caption")
        self.lb_chorus.setWordWrap(True)
        box.addWidget(self.lb_chorus)
        self.btn_mark = make_button("", "Ghost", lambda: self._mark(True))
        self.btn_unmark = make_button("", "Ghost", lambda: self._mark(False))
        self.btn_detect = make_button("", "Ghost", self._detect)
        for button, key in ((self.btn_mark, "pliegue.mark"), (self.btn_unmark, "pliegue.unmark"), (self.btn_detect, "pliegue.detect")):
            lang.bind(button, key)
            box.addWidget(button)

        box.addStretch(1)

        self._action = CoalescedAction(150, self._apply, self.ed)
        for row in self.sliders.values():
            row.valueChanged.connect(lambda _v: self._action.schedule())
            row.sliderReleased.connect(self._action.flush)
        for check in self.checks.values():
            check.toggled.connect(lambda _v: self._apply())
        lang.bind_fn(body, "pliegue", self.sync)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        scroll.setWidget(body)
        return scroll

    @staticmethod
    def _form(box) -> QFormLayout:
        holder = QWidget()
        form = QFormLayout(holder)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(theme.SPACE[2])
        box.addWidget(holder)
        return form

    @staticmethod
    def _title(box, key: str):
        label = QLabel()
        lang.bind(label, key)
        label.setObjectName("Caption")
        box.addWidget(label)

    # ---------------- widgets <-> state ----------------
    def sync(self):
        if self._action is None:
            return
        self._action.cancel()
        values = self.values()
        for field, row in self.sliders.items():
            with blocked_signals(row.slider):
                row.setValue(round(values[field] * SLIDERS[field][1]))
            row.update_readout()
        for field, check in self.checks.items():
            with blocked_signals(check):
                check.setChecked(values[field])
        self._sync_chorus()

    def _current_chorus(self) -> frozenset:
        project = self.ed.project
        return chorus_lines(project.lyrics, self.chorus) if project is not None else frozenset()

    def _sync_chorus(self):
        lines = self._current_chorus()
        key = "pliegue.chorus_manual" if self.chorus is not None else "pliegue.chorus_auto"
        self.lb_chorus.setText(lang.t(key, lines=_ranges(lines) or lang.t("pliegue.chorus_none")))
        self.btn_detect.setEnabled(self.chorus is not None)

    def flush_pending(self):
        if self._action is not None and self._action.is_active():
            self._action.flush()

    def _apply(self):
        for field, row in self.sliders.items():
            self.ed.settings.setValue(SLIDERS[field][0], row.value())
        for field, check in self.checks.items():
            self.ed.settings.setValue(CHECKS[field], check.isChecked())
        self.ed._apply_chroma_preview()

    def _mark(self, add: bool):
        if self.ed.project is None:
            return
        selected = set(range(self.ed.first, self.ed.last + 1))
        lines = set(self._current_chorus())
        self.chorus = tuple(sorted(lines | selected if add else lines - selected))
        self._sync_chorus()
        self.ed._apply_chroma_preview()

    def _detect(self):
        self.chorus = None
        self._sync_chorus()
        self.ed._apply_chroma_preview()
