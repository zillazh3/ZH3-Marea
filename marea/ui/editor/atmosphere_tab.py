"""«Atmósfera» tab of the Editor (Chroma mode only): semantic sky, glitch on the lyrics and a VHS look. See marea.render.atmosphere."""
import random
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QScrollArea,
                               QSpinBox, QVBoxLayout, QWidget)

from marea.model.chroma import FX_IDS, GLITCH_MODES, MOODS, AtmosphereOptions
from marea.render.atmosphere import PRESETS, detect_mood
from marea.render.intensity import Intensity
from marea.ui import lang, theme
from marea.ui.editor.span_timeline import SpanTimeline
from marea.ui.editor.style_tab import form_row, section
from marea.ui.widgets import CoalescedAction, SliderRow, ToggleSwitch, blocked_signals, make_button

MOOD_KEYS = {"auto": "atmosphere.mood.auto", "stellar": "atmosphere.mood.stellar", "love": "atmosphere.mood.love",
             "fire": "atmosphere.mood.fire", "rain": "atmosphere.mood.rain", "void": "atmosphere.mood.void",
             "memory": "atmosphere.mood.memory", "freedom": "atmosphere.mood.freedom", "euphoria": "atmosphere.mood.euphoria"}
FX_KEYS = {"sparkles": "atmosphere.fx.sparkles", "shooting": "atmosphere.fx.shooting", "embers": "atmosphere.fx.embers", "hearts": "atmosphere.fx.hearts",
           "rain": "atmosphere.fx.rain", "bokeh": "atmosphere.fx.bokeh", "aurora": "atmosphere.fx.aurora", "orbits": "atmosphere.fx.orbits",
           "wind": "atmosphere.fx.wind", "dust": "atmosphere.fx.dust", "pulse": "atmosphere.fx.pulse"}
GLITCH_KEYS = {"off": "atmosphere.glitch.off", "auto": "atmosphere.glitch.auto", "custom": "atmosphere.glitch.custom"}
COLOR_KEYS = {"star_color": ("atmosphere.starColor", "atmosphere.pickStar"), "fx_color": ("atmosphere.fxColor", "atmosphere.pickFx")}
assert set(MOOD_KEYS) == {"auto", *MOODS} and set(FX_KEYS) == set(FX_IDS) and set(GLITCH_KEYS) == set(GLITCH_MODES)


class AtmosphereController:
    """Builds the tab and keeps its widgets in step with the editor's atmosphere."""

    def __init__(self, editor):
        self.ed = editor
        self._busy = False
        self._span_fields_dirty = False
        self._intensity = None
        self._intensity_key = None
        self._playhead = 0.0

    # ---------------- build ----------------
    def build_tab(self, colors: QWidget) -> QWidget:
        ed = self.ed
        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(0, theme.SPACE[3], 0, 0)
        box.setSpacing(theme.SPACE[2])
        pct = lambda v: f"{v} %"  # noqa: E731

        box.addWidget(colors)
        self.cb_enabled = ToggleSwitch()
        lang.bind(self.cb_enabled, "atmosphere.enable", "setToolTip")
        box.addWidget(section("atmosphere.sky", self.cb_enabled))
        self.lb_detect = QLabel()
        self.lb_detect.setObjectName("Caption")
        self.lb_detect.setWordWrap(True)
        box.addWidget(self.lb_detect)
        sky = QWidget()
        form = QFormLayout(sky)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(theme.SPACE[2])
        self.cmb_mood = QComboBox()
        lang.bind_items(self.cmb_mood, [(key, mood) for mood, key in MOOD_KEYS.items()])
        form_row(form, "atmosphere.mood.label", self.cmb_mood)
        self.sp_seed = QSpinBox()
        self.sp_seed.setRange(0, 999_999)
        lang.bind(self.sp_seed, "atmosphere.seedTip", "setToolTip")
        self.btn_dice = make_button("", "Ghost", self._randomize)
        lang.bind(self.btn_dice, "atmosphere.randomize")
        seed_row = QHBoxLayout()
        seed_row.setContentsMargins(0, 0, 0, 0)
        seed_row.addWidget(self.sp_seed, 1)
        seed_row.addWidget(self.btn_dice)
        form_row(form, "atmosphere.seed", seed_row)
        self.sl_density, self.sl_intensity = SliderRow(0, 100, 50, pct), SliderRow(0, 100, 60, pct)
        form_row(form, "atmosphere.density", self.sl_density)
        form_row(form, "atmosphere.intensity", self.sl_intensity)
        self.cb_links = ToggleSwitch()
        lang.bind(self.cb_links, "atmosphere.links")
        form.addRow(self.cb_links)
        self.color_buttons = {}
        for role in COLOR_KEYS:
            btn = make_button("", "Ghost", lambda _=False, r=role: self._pick_color(r))
            self.color_buttons[role] = btn
            form.addRow(btn)
        self.btn_auto_colors = make_button("", "Ghost", self._auto_colors)
        lang.bind(self.btn_auto_colors, "atmosphere.autoColors")
        form.addRow(self.btn_auto_colors)
        form.addRow(section("editor.section.effects"))
        self.cb_fx_auto = ToggleSwitch()
        lang.bind(self.cb_fx_auto, "atmosphere.fxAuto")
        form.addRow(self.cb_fx_auto)
        self.fx_box = QWidget()
        grid = QGridLayout(self.fx_box)  # a real multi-selection: it stays as checkboxes
        grid.setContentsMargins(theme.SPACE[3], 0, 0, 0)
        grid.setSpacing(theme.SPACE[1])
        self.fx_checks = {}
        for fx, key in FX_KEYS.items():
            cb = QCheckBox()
            lang.bind(cb, key)
            self.fx_checks[fx] = cb
            grid.addWidget(cb, *divmod(len(self.fx_checks) - 1, 2))
        form.addRow(self.fx_box)
        box.addWidget(sky)
        self.sky = sky

        box.addWidget(section("atmosphere.glitchTitle"))
        gl = QWidget()
        gform = QFormLayout(gl)
        gform.setContentsMargins(0, 0, 0, 0)
        gform.setVerticalSpacing(theme.SPACE[2])
        self.cmb_glitch = QComboBox()
        lang.bind_items(self.cmb_glitch, [(key, mode) for mode, key in GLITCH_KEYS.items()])
        form_row(gform, "atmosphere.glitchMode", self.cmb_glitch)
        self.sl_glitch = SliderRow(0, 100, 50, pct)
        form_row(gform, "atmosphere.amount", self.sl_glitch)
        self.glitch_form = gform
        self.timeline = SpanTimeline()
        self.timeline.setMinimumHeight(84)
        gform.addRow(self.timeline)
        self.lb_glitch_hint = QLabel()
        self.lb_glitch_hint.setObjectName("Caption")
        self.lb_glitch_hint.setWordWrap(True)
        gform.addRow(self.lb_glitch_hint)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        self.btn_detect = make_button("", "Ghost", self._detect)
        self.btn_add_span = make_button("", "Ghost", self._add_span)
        self.btn_clear_spans = make_button("", "Ghost", self._clear_spans)
        for btn, key in ((self.btn_detect, "atmosphere.glitchDetect"), (self.btn_add_span, "atmosphere.glitchAdd"),
                         (self.btn_clear_spans, "atmosphere.glitchClear")):
            lang.bind(btn, key)
            buttons.addWidget(btn)
        gform.addRow(buttons)
        self.btn_edit_detected = make_button("", "Ghost", self._edit_detected)
        lang.bind(self.btn_edit_detected, "atmosphere.glitchEditDetected")
        gform.addRow(self.btn_edit_detected)
        self.span_box = QWidget()
        sform = QFormLayout(self.span_box)
        sform.setContentsMargins(0, 0, 0, 0)
        sform.setVerticalSpacing(theme.SPACE[2])
        self.sp_span_start, self.sp_span_end = QDoubleSpinBox(), QDoubleSpinBox()
        for spin in (self.sp_span_start, self.sp_span_end):
            spin.setDecimals(1)
            spin.setRange(0.0, 36_000.0)
            spin.setSingleStep(0.5)
            spin.setSuffix(" s")
        form_row(sform, "atmosphere.spanStart", self.sp_span_start)
        form_row(sform, "atmosphere.spanEnd", self.sp_span_end)
        self.sl_span = SliderRow(0, 100, 60, pct)
        form_row(sform, "atmosphere.spanAmount", self.sl_span)
        gform.addRow(self.span_box)
        box.addWidget(gl)

        self.cb_echo = ToggleSwitch()
        lang.bind(self.cb_echo, "atmosphere.echo", "setToolTip")
        box.addWidget(section("atmosphere.echoTitle", self.cb_echo))
        eb = self.echo_body = QWidget()
        eform = QFormLayout(eb)
        eform.setContentsMargins(0, 0, 0, 0)
        eform.setVerticalSpacing(theme.SPACE[2])
        self.sl_echo = SliderRow(0, 100, 60, pct)
        form_row(eform, "atmosphere.echoAmount", self.sl_echo)
        box.addWidget(eb)

        self.cb_vhs = ToggleSwitch()
        lang.bind(self.cb_vhs, "atmosphere.vhs", "setToolTip")
        box.addWidget(section("atmosphere.vhsTitle", self.cb_vhs))
        vh = self.vhs_body = QWidget()
        vform = QFormLayout(vh)
        vform.setContentsMargins(0, 0, 0, 0)
        vform.setVerticalSpacing(theme.SPACE[2])
        self.sl_vhs = SliderRow(0, 100, 50, pct)
        form_row(vform, "atmosphere.amount", self.sl_vhs)
        box.addWidget(vh)

        note = QLabel()
        lang.bind(note, "atmosphere.note")
        note.setObjectName("Caption")
        note.setWordWrap(True)
        box.addWidget(note)
        self.btn_reset = make_button("", "Ghost", self._reset)
        lang.bind(self.btn_reset, "atmosphere.reset")
        box.addWidget(self.btn_reset)
        box.addStretch(1)

        self._action = CoalescedAction(120, self._apply, ed)
        for cb in (self.cb_enabled, self.cb_links, self.cb_fx_auto, self.cb_vhs, self.cb_echo, *self.fx_checks.values()):
            cb.toggled.connect(lambda _v: self._apply())
        for combo in (self.cmb_mood, self.cmb_glitch):
            combo.currentIndexChanged.connect(lambda _i: self._apply())
        self.sp_seed.valueChanged.connect(lambda _v: self._action.schedule())
        self.timeline.spans_changed.connect(self._spans_edited)
        self.timeline.seek_requested.connect(self._seek)
        self.timeline.selection_changed.connect(lambda _i: self._sync_span())
        for spin in (self.sp_span_start, self.sp_span_end):
            spin.valueChanged.connect(self._schedule_span_edit)
        self.sl_span.valueChanged.connect(self._schedule_span_edit)
        self.sl_span.sliderReleased.connect(self.flush_pending)
        for row in (self.sl_density, self.sl_intensity, self.sl_glitch, self.sl_vhs, self.sl_echo):
            row.valueChanged.connect(lambda _v: self._action.schedule())
            row.sliderReleased.connect(self._action.flush)
        lang.bind_fn(body, "atmosphere", self.sync)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        scroll.setWidget(body)
        return scroll

    # ---------------- widgets -> state ----------------
    def flush_pending(self):
        if self._action.is_active():
            self._action.flush()

    def _schedule_span_edit(self, _value):
        self._span_fields_dirty = True
        self._action.schedule()

    def _reset(self):
        self._action.cancel()
        self._span_fields_dirty = False
        self.ed.set_atmosphere(AtmosphereOptions(), remember=True)
        self.sync()

    def _apply(self, *, spans=None):
        if self._busy:
            return
        self._action.cancel()
        old = self.ed.atmosphere
        timeline_edit = spans is not None
        if not timeline_edit and self._span_fields_dirty and self.timeline.selected() >= 0:
            # Collect both pending changes before the editor refreshes the widgets.
            with blocked_signals(self.timeline):
                self.timeline.update_selected(self.sp_span_start.value(), self.sp_span_end.value(), self.sl_span.value() / 100)
            spans = self.timeline.spans()
        self._span_fields_dirty = False
        fx = None if self.cb_fx_auto.isChecked() else tuple(fx for fx, cb in self.fx_checks.items() if cb.isChecked())
        self.ed.set_atmosphere(replace(
            old, enabled=self.cb_enabled.isChecked(), mood=self.cmb_mood.currentData() or "auto", seed=self.sp_seed.value(),
            density=self.sl_density.value() / 100, intensity=self.sl_intensity.value() / 100, links=self.cb_links.isChecked(), fx=fx,
            glitch="custom" if timeline_edit else (self.cmb_glitch.currentData() or "off"),
            glitch_spans=old.glitch_spans if spans is None else spans, glitch_amount=self.sl_glitch.value() / 100,
            echo=self.cb_echo.isChecked(), echo_amount=self.sl_echo.value() / 100,
            vhs=self.cb_vhs.isChecked(), vhs_amount=self.sl_vhs.value() / 100))

    # ---------------- glitch spans ----------------
    def _spans_edited(self, spans):
        self._apply(spans=spans)

    def _seek(self, seconds):
        self.ed.seek_song_ms(seconds * 1000.0)

    def set_playhead(self, seconds):
        self._playhead = seconds
        self.timeline.set_playhead(seconds)

    def _detected(self):
        """The song's intensity (rebuilt only when the plan or the lyrics change)."""
        ed = self.ed
        plan = ed._wordfx.chroma_plan if hasattr(ed, "_wordfx") else None
        lyrics = ed.project.lyrics if ed.project is not None else None
        if lyrics is None:
            return None
        key = (id(plan), id(lyrics), getattr(plan, "audio_offset_ms", 0.0))
        if key != self._intensity_key:
            self._intensity, self._intensity_key = Intensity.build(plan, lyrics), key
        return self._intensity

    def _detect(self):
        self.flush_pending()
        self.ed.set_atmosphere(replace(self.ed.atmosphere, glitch="auto"))

    def _add_span(self):
        self.flush_pending()
        a = self.ed.atmosphere
        if a.glitch != "custom":
            self.ed.set_atmosphere(replace(a, glitch="custom"))
        self.timeline.add_span(self._playhead)

    def _clear_spans(self):
        self.flush_pending()
        self.ed.set_atmosphere(replace(self.ed.atmosphere, glitch_spans=()))

    def _edit_detected(self):
        self.flush_pending()
        intensity = self._detected()
        a = self.ed.atmosphere
        spans = tuple((x, y, round(a.glitch_amount * (0.5 + 0.5 * z), 3)) for x, y, z in intensity.spans()) if intensity else ()
        self.ed.set_atmosphere(replace(a, glitch="custom", glitch_spans=spans))

    def _sync_span(self):
        index, spans = self.timeline.selected(), self.timeline.spans()
        self.span_box.setVisible(0 <= index < len(spans) and self.ed.atmosphere.glitch == "custom")
        if 0 <= index < len(spans):
            start, end, amount = spans[index]
            with blocked_signals(self.sp_span_start), blocked_signals(self.sp_span_end), blocked_signals(self.sl_span.slider):
                self.sp_span_start.setValue(start)
                self.sp_span_end.setValue(end)
                self.sl_span.slider.setValue(round(amount * 100))
            self.sl_span.label.setText(f"{round(amount * 100)} %")

    def _randomize(self):
        self.sp_seed.setValue(random.randint(1, 999_999))  # a fresh sky; the value is saved with the project
        self._action.flush()

    def _pick_color(self, role: str):
        self.flush_pending()
        current = getattr(self.ed.atmosphere, role)
        color = QColorDialog.getColor(QColor(*current) if current else QColor(255, 255, 255), self.ed, lang.t(COLOR_KEYS[role][1]))
        if color.isValid():
            self.ed.set_atmosphere(replace(self.ed.atmosphere, **{role: (color.red(), color.green(), color.blue())}))

    def _auto_colors(self):
        self.flush_pending()
        self.ed.set_atmosphere(replace(self.ed.atmosphere, star_color=None, fx_color=None))

    # ---------------- state -> widgets ----------------
    def sync(self):
        """Mirror `editor.atmosphere`, the detected mood and which controls make sense right now."""
        ed, a = self.ed, self.ed.atmosphere
        self._busy = True
        try:
            for widget, value in ((self.cb_enabled, a.enabled), (self.cb_links, a.links), (self.cb_fx_auto, a.fx is None), (self.cb_vhs, a.vhs)):
                with blocked_signals(widget):
                    widget.setChecked(value)
            for fx, cb in self.fx_checks.items():
                with blocked_signals(cb):
                    cb.setChecked(fx in (a.fx if a.fx is not None else self._mood_fx()))
            for combo, value in ((self.cmb_mood, a.mood), (self.cmb_glitch, a.glitch)):
                with blocked_signals(combo):
                    combo.setCurrentIndex(max(0, combo.findData(value)))
            with blocked_signals(self.sp_seed):
                self.sp_seed.setSpecialValueText(lang.t("atmosphere.seedAuto"))
                self.sp_seed.setValue(a.seed)
            with blocked_signals(self.cb_echo):
                self.cb_echo.setChecked(a.echo)
            for row, value in ((self.sl_density, a.density), (self.sl_intensity, a.intensity), (self.sl_glitch, a.glitch_amount),
                               (self.sl_vhs, a.vhs_amount), (self.sl_echo, a.echo_amount)):
                with blocked_signals(row.slider):
                    row.slider.setValue(round(value * 100))
                row.label.setText(f"{round(value * 100)} %")
            for role, btn in self.color_buttons.items():
                rgb = getattr(a, role)
                if rgb is None:
                    btn.setIcon(QIcon())
                    value = lang.t("atmosphere.auto")
                else:
                    swatch = QPixmap(14, 14)
                    swatch.fill(QColor(*rgb))
                    btn.setIcon(QIcon(swatch))
                    value = QColor(*rgb).name().upper()
                btn.setText(lang.t(COLOR_KEYS[role][0], value=value))
            self.sky.setEnabled(a.enabled)
            self.echo_body.setEnabled(a.echo)
            self.vhs_body.setEnabled(a.vhs)
            self.fx_box.setEnabled(a.enabled and a.fx is not None)
            self._sync_timeline(a)
            plan = ed._wordfx.chroma_plan if hasattr(ed, "_wordfx") else None
            reading = detect_mood(plan) if plan is not None else None
            if reading is None:
                self.lb_detect.setText(lang.t("atmosphere.detectedNone"))
            else:
                parts = [f"{lang.t(MOOD_KEYS[m])} {round(v * 100)} %" for m, v in list(reading.scores.items())[:3]]
                self.lb_detect.setText(lang.t("atmosphere.detected", mood=" · ".join(parts)))
        finally:
            self._busy = False

    def _sync_timeline(self, a):
        intensity = self._detected()
        shown = a.glitch != "off" and intensity is not None
        custom, auto = shown and a.glitch == "custom", shown and a.glitch == "auto"
        for widget in (self.timeline, self.lb_glitch_hint):
            widget.setVisible(shown)
        self.btn_add_span.setVisible(custom)
        self.btn_clear_spans.setVisible(custom)
        self.btn_detect.setVisible(custom)
        self.btn_edit_detected.setVisible(auto)
        self.glitch_form.setRowVisible(self.sl_glitch, a.glitch == "auto")  # its label hides with it
        hint = lang.t("atmosphere.glitchHint")
        if intensity is not None and intensity.source == "lyrics":
            hint += " " + lang.t("atmosphere.glitchEstimated")
        self.lb_glitch_hint.setText(hint)
        if intensity is not None:
            self.timeline.set_duration(intensity.duration)
            self.timeline.set_curve(intensity.curve, 20.0)
            self.timeline.set_auto_spans(tuple((x, y, round(a.glitch_amount * (0.5 + 0.5 * z), 3)) for x, y, z in intensity.spans()))
        self.timeline.set_editable(a.glitch == "custom")
        self.timeline.set_spans(a.glitch_spans if a.glitch == "custom" else ())
        self._sync_span()

    def _mood_fx(self):
        """The effects the current mood would pick (shown ticked while 'automatic' is on)."""
        a = self.ed.atmosphere
        plan = self.ed._wordfx.chroma_plan if hasattr(self.ed, "_wordfx") else None
        mood = a.mood if a.mood != "auto" else detect_mood(plan).top
        return PRESETS[mood].fx
