"""«Pliegue» tab of the Editor (Pliegue mode only), and its color box, which lives in the Background tab. The look lives in
QSettings (and in presets); the chorus marks belong to the song, so they travel with the project."""
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPixmap
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QFormLayout, QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget)

from marea.export.ffmpeg import ALPHA_TARGETS
from marea.model.pliegue import PliegueOptions
from marea.render.pliegue import chorus_lines, pliegue_colors
from marea.ui import lang, theme
from marea.ui.editor.style_tab import form_row
from marea.ui.widgets import CoalescedAction, SliderRow, blocked_signals, make_button
from marea.wordfx.contrast import contrast

# FxSettings field -> (QSettings key, slider scale, lo, hi); a preset stores the value, QSettings the slider position
SLIDERS = {
    "pl_intensity": ("pliegue/intensity", 100, 0, 100),
    "pl_folds": ("pliegue/folds", 1, 2, 4),
    "pl_speed": ("pliegue/speed", 100, 50, 200),
    "pl_texture": ("pliegue/texture", 100, 0, 100),
    "pl_light": ("pliegue/light", 1, -80, 80),
    "pl_wet": ("pliegue/wet", 100, 0, 100),
}
CHECKS = {"pl_semantic": "pliegue/semantic", "pl_oleaje": "pliegue/oleaje", "pl_wave": "pliegue/wave",
          "pl_pen": "pliegue/pen"}
FONT_KEY, FONT_DEFAULT = "pliegue/font", "Segoe Print"
# FxSettings field -> (QSettings key, option / color role, label); an empty setting means "from the cover"
COLORS = {"pl_paper": ("pliegue/paper", "paper", "pliegue.paper_color"),
          "pl_background": ("pliegue/background", "background", "pliegue.background_color"),
          "pl_ink": ("pliegue/ink", "ink", "pliegue.ink_color"),
          "pl_accent": ("pliegue/accent", "accent", "pliegue.accent_color")}
LABELS = {"pl_intensity": "pliegue.intensity", "pl_folds": "pliegue.folds", "pl_speed": "pliegue.speed",
          "pl_texture": "pliegue.texture", "pl_light": "pliegue.light", "pl_semantic": "pliegue.semantic",
          "pl_oleaje": "pliegue.oleaje", "pl_wave": "pliegue.wave", "pl_wet": "pliegue.wet", "pl_pen": "pliegue.pen"}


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
        self.sliders, self.checks, self.color_buttons = {}, {}, {}
        self._action = None
        self.color_box = None

    # ---------------- values ----------------
    def values(self) -> dict:
        """The look as FxSettings fields (what a preset captures)."""
        defaults, out = PliegueOptions(), {}
        names = {"pl_intensity": "intensity", "pl_folds": "folds", "pl_speed": "fold_speed", "pl_texture": "texture",
                 "pl_light": "light_deg", "pl_semantic": "semantic_on", "pl_oleaje": "oleaje_on", "pl_wave": "chorus_wave",
                 "pl_wet": "wet", "pl_pen": "pen"}
        for field, (key, scale, lo, hi) in SLIDERS.items():
            fallback = round(getattr(defaults, names[field]) * scale)
            try:
                value = int(self.ed.settings.value(key, fallback, type=int))
            except (TypeError, ValueError, OverflowError):
                value = fallback
            out[field] = max(lo, min(hi, value)) / scale
        for field, key in CHECKS.items():
            out[field] = self.ed.settings.value(key, getattr(defaults, names[field]), type=bool)
        out["pl_font"] = str(self.ed.settings.value(FONT_KEY, FONT_DEFAULT) or "")
        for field, (key, _, _) in COLORS.items():
            color = QColor.fromString(str(self.ed.settings.value(key, "") or ""))
            out[field] = (color.red(), color.green(), color.blue()) if color.isValid() else None
        return out

    def apply_look(self, fx):
        for field, (key, scale, lo, hi) in SLIDERS.items():
            self.ed.settings.setValue(key, max(lo, min(hi, round(getattr(fx, field) * scale))))
        for field, key in CHECKS.items():
            self.ed.settings.setValue(key, bool(getattr(fx, field)))
        for field in COLORS:
            self._store_color(field, getattr(fx, field))
        self.ed.settings.setValue(FONT_KEY, fx.pl_font)
        self.sync()

    def _store_color(self, field: str, rgb):
        self.ed.settings.setValue(COLORS[field][0], QColor(*rgb).name() if rgb else "")

    def options(self, target: str, *, reduced: bool, palette: tuple) -> PliegueOptions:
        v = self.values()
        transparent = target in ALPHA_TARGETS
        return PliegueOptions(
            intensity=v["pl_intensity"], folds=int(v["pl_folds"]), fold_speed=v["pl_speed"], texture=v["pl_texture"],
            light_deg=v["pl_light"], chorus_wave=v["pl_wave"], semantic_on=v["pl_semantic"], oleaje_on=v["pl_oleaje"],
            chorus_lines=self.chorus,
            font=v["pl_font"], wet=v["pl_wet"], pen=v["pl_pen"],
            **{role: v[field] for field, (_, role, _) in COLORS.items()},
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
                   "pl_texture": lambda v: f"{v} %", "pl_light": lambda v: f"{v}°", "pl_wet": lambda v: f"{v} %"}
        form = self._form(box)
        self.cmb_font = QComboBox()
        self.cmb_font.addItem(lang.t("style.fontBundled"), "")
        lang.bind_fn(self.cmb_font, "bundled", lambda: self.cmb_font.setItemText(0, lang.t("style.fontBundled")))
        for family in QFontDatabase.families():
            if not family.startswith("@") and family != "Inter Tight":
                self.cmb_font.addItem(family, family)
        form_row(form, "pliegue.font", self.cmb_font)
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
        self.cmb_font.currentIndexChanged.connect(lambda _i: self._apply())
        lang.bind_fn(body, "pliegue", self.sync)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        scroll.setWidget(body)
        return scroll

    def build_colors(self) -> QWidget:
        """The color box; the editor places it in the Background tab."""
        self.color_box = QWidget()
        box = QVBoxLayout(self.color_box)
        box.setContentsMargins(0, theme.SPACE[3], 0, 0)
        box.setSpacing(theme.SPACE[2])
        self._title(box, "pliegue.colors")
        for field in COLORS:
            button = self.color_buttons[field] = make_button("", "Ghost", lambda _=False, f=field: self._pick_color(f))
            box.addWidget(button)
        self.btn_album = make_button("", "Ghost", self._album_colors)
        lang.bind(self.btn_album, "pliegue.album_colors")
        box.addWidget(self.btn_album)
        self.lb_contrast = QLabel()
        self.lb_contrast.setObjectName("Caption")
        self.lb_contrast.setWordWrap(True)
        lang.bind(self.lb_contrast, "pliegue.low_contrast")
        box.addWidget(self.lb_contrast)
        self._sync_colors()
        return self.color_box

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
        with blocked_signals(self.cmb_font):
            self.cmb_font.setCurrentIndex(max(0, self.cmb_font.findData(values["pl_font"])))
        self._sync_colors()
        self._sync_chorus()

    def _stage_colors(self, values: dict) -> dict:
        overrides = {role: values[field] for field, (_, role, _) in COLORS.items()}
        # the tab is built before the editor has read any cover
        palette = self.ed._fx_palette[1] if hasattr(self.ed, "_wordfx") else ()
        return pliegue_colors(PliegueOptions(palette=palette, **overrides))

    def _sync_colors(self):
        if self.color_box is None:
            return
        self.color_box.setVisible(self.ed.lyrics_mode() == "pliegue")
        values = self.values()
        colors = self._stage_colors(values)
        for field, (_, role, label) in COLORS.items():
            color = QColor(*colors[role])
            swatch = QPixmap(14, 14)
            swatch.fill(color)
            name = color.name().upper()
            self.color_buttons[field].setIcon(QIcon(swatch))
            self.color_buttons[field].setText(
                lang.t(label, value=name if values[field] else lang.t("pliegue.from_album", value=name)))
        self.btn_album.setEnabled(any(values[field] for field in COLORS))
        self.lb_contrast.setVisible(contrast(colors["ink"], colors["paper"]) < 4.5)

    def _pick_color(self, field: str):
        self.flush_pending()
        role = COLORS[field][1]
        current = QColor(*self._stage_colors(self.values())[role])
        color = QColorDialog.getColor(current, self.ed, lang.t("pliegue.pick_color"))
        if color.isValid():
            self._store_color(field, (color.red(), color.green(), color.blue()))
            self._colors_changed()

    def _album_colors(self):
        self.flush_pending()
        for field in COLORS:
            self._store_color(field, None)
        self._colors_changed()

    def _colors_changed(self):
        self._sync_colors()
        self.ed._apply_chroma_preview()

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
        self.ed.settings.setValue(FONT_KEY, self.cmb_font.currentData() or "")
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
