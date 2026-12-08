"""Cinematic background tab controller for the Editor."""
import copy
import traceback
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMenu,
    QVBoxLayout,
    QWidget,
)

from marea.async_util import run_async
from marea.audio import local
from marea.audio.analysis import analyze_audio, cached_audio_analysis
from marea.model.moments import MARKS, MomentSettings, build_moments, mark_keys, score_lines
from marea.model.cinematic import (
    DEFAULT_INTERVAL_MS,
    MIN_INTERVAL_MS,
    CinematicInterval,
    CinematicTreatment,
    compute_opening_trim_ms,
    suggest_intervals,
)
from marea.render.cinematic import VideoError, probe_video
from marea.ui import lang, theme
from marea.ui.editor._pkg import pkg_attr
from marea.ui.editor.style_tab import form_row, section
from marea.ui.widgets import CoalescedAction, SliderRow, ToggleSwitch, blocked_signals, fmt_ms, make_button, scrollable

VIDEO_FILTER = "cinematic.videoFilter"  # i18n key


class _VerseMenuFilter(QObject):
    """Right-click on a verse opens the moment-marking menu. The press and release are consumed so the list never sees a click (that
    would move the clip range)."""

    def __init__(self, controller, view):
        super().__init__(view)
        self._c, self._view = controller, view

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease) and ev.button() == Qt.RightButton:
            if ev.type() == QEvent.MouseButtonRelease:
                row = self._view.indexAt(ev.position().toPoint()).row()
                if row >= 0:
                    self._c.show_mark_menu(row, ev.globalPosition().toPoint())
            return True
        return False


INTENSITY_PRESETS = {"subtle": (0.25, "rare"), "balanced": (0.5, "balanced"), "dramatic": (0.85, "frequent")}  # key -> (intensity, frequency)
PRESET_KEYS = {"subtle": "cinematic.moments.preset.subtle", "balanced": "cinematic.moments.preset.balanced",
               "dramatic": "cinematic.moments.preset.dramatic"}
# literal keys (tools/check_i18n.py rejects keys built at runtime): why a line did or did not get a moment, and the signal names
WHY_KEYS = {"trigger": "cinematic.moments.why.trigger", "covered": "cinematic.moments.why.covered", "muted": "cinematic.moments.why.muted",
            "below_min_score": "cinematic.moments.why.belowMinScore", "no_room_start": "cinematic.moments.why.noRoomStart",
            "too_short_after_limit": "cinematic.moments.why.tooShort", "cooldown": "cinematic.moments.why.cooldown",
            "coverage": "cinematic.moments.why.coverage", "below_priority": "cinematic.moments.why.belowPriority"}
SIGNAL_KEYS = {"emotion": "cinematic.moments.signal.emotion", "energy": "cinematic.moments.signal.energy", "chorus": "cinematic.moments.signal.chorus",
               "held": "cinematic.moments.signal.held", "climax": "cinematic.moments.signal.climax", "break": "cinematic.moments.signal.break",
               "silence": "cinematic.moments.signal.silence", "build": "cinematic.moments.signal.build"}


def _dspin(lo: float, hi: float, val: float, step: float = 0.2) -> QDoubleSpinBox:
    sp = QDoubleSpinBox()
    sp.setRange(lo, hi)
    sp.setDecimals(2)
    sp.setSingleStep(step)
    sp.setSuffix(" s")
    sp.setValue(val)
    return sp


class CinematicController:
    """Manage the Editor cinematic background tab state, controls, and actions."""

    def __init__(self, editor):
        self.editor = editor
        self._video_busy = False
        self._suggest_gen = 0
        self._suggest_waiting = None  # project whose "suggest" is waiting for the audio analysis
        self._mom_key = None  # what the cached moments plan was built from
        self._mom_plan = None
        self._mom_scores = None  # (key, scores, signals of every line over the whole song): independent of the clip range
        self._mom_report: list = []  # (line, reason) of the plan the preview shows: what the verse tooltips explain
        self._mom_project = None
        self._mom_text = None  # (lyrics, wordfx library, matches): the emotion input, matched once per lyrics
        self._analysis_busy = False
        self._analysis_failed: set[int] = set()  # id(samples) whose analysis raised: not retried on every edit

    def reset_generation(self):
        self._suggest_gen = 0
        self._auto_trim_before = None  # (id of the project, whether its opening trim was automatic) when "whole video" was switched on

    def build_section(self) -> QWidget:
        """The cinematic video controls; the editor places them in the Background tab."""
        ed = self.editor
        inner = self.section_widget = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(theme.SPACE[2])

        ed.cb_cinematic = ToggleSwitch()
        lang.bind(ed.cb_cinematic, "cinematic.enable", "setToolTip")
        ed.cb_cinematic.toggled.connect(self.toggled)
        lay.addWidget(section("editor.section.cinematic", ed.cb_cinematic))
        ed.btn_video = make_button("", "Ghost", self.choose_video)
        lang.bind(ed.btn_video, "cinematic.importVideo")
        lay.addWidget(ed.btn_video)

        ed.lb_video_info = QLabel()
        lang.bind(ed.lb_video_info, "cinematic.noVideo")
        ed.lb_video_info.setObjectName("Caption")
        ed.lb_video_info.setWordWrap(True)
        lay.addWidget(ed.lb_video_info)

        ed.cb_whole = ToggleSwitch()
        lang.bind(ed.cb_whole, "cinematic.whole")
        lang.bind(ed.cb_whole, "cinematic.wholeTip", "setToolTip")
        ed.cb_whole.toggled.connect(self.whole_toggled)
        lay.addWidget(ed.cb_whole)
        ed.lb_whole_info = QLabel()
        ed.lb_whole_info.setObjectName("Caption")
        ed.lb_whole_info.setWordWrap(True)
        lay.addWidget(ed.lb_whole_info)

        actions = QHBoxLayout()
        actions.setSpacing(theme.SPACE[2])
        ed.btn_suggest = make_button("", "Ghost", self.suggest)
        lang.bind(ed.btn_suggest, "cinematic.suggest")
        lang.bind(ed.btn_suggest, "cinematic.suggestTip", "setToolTip")
        ed.btn_add_iv = make_button("", "Ghost", self.add_interval)
        lang.bind(ed.btn_add_iv, "cinematic.addMoment")
        lang.bind(ed.btn_add_iv, "cinematic.addMomentTip", "setToolTip")
        ed.btn_del_iv = make_button("", "Ghost", self.remove_interval)
        lang.bind(ed.btn_del_iv, "cinematic.remove")
        lang.bind(ed.btn_del_iv, "cinematic.removeTip", "setToolTip")
        for b in (ed.btn_suggest, ed.btn_add_iv, ed.btn_del_iv):
            actions.addWidget(b)
        lay.addLayout(actions)

        ed.iv_list = QListWidget()
        ed.iv_list.setObjectName("Intervals")
        ed.iv_list.setMinimumHeight(88)
        ed.iv_list.setMaximumHeight(112)
        ed.iv_list.currentRowChanged.connect(self._on_interval_selected)
        ed.iv_list.itemDoubleClicked.connect(self._on_interval_double_clicked)
        lay.addWidget(ed.iv_list)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(theme.SPACE[1])

        ed.sp_open_trim = _dspin(0, 36000, 0)
        lang.bind(ed.sp_open_trim, "cinematic.openTrimTip", "setToolTip")
        ed.sp_open_trim.valueChanged.connect(self.opening_trim_edited)
        ed.btn_open_auto = make_button("", "Ghost", self.auto_opening_trim)
        lang.bind(ed.btn_open_auto, "cinematic.auto")
        lang.bind(ed.btn_open_auto, "cinematic.autoTip", "setToolTip")
        open_row = QHBoxLayout()
        open_row.setSpacing(theme.SPACE[1])
        open_row.addWidget(ed.sp_open_trim, 1)
        open_row.addWidget(ed.btn_open_auto)
        form_row(form, "cinematic.openTrim", open_row)

        ed.sp_whole_end = _dspin(0, 36000, 0)
        lang.bind(ed.sp_whole_end, "cinematic.wholeEndTip", "setToolTip")
        ed.sp_whole_end.valueChanged.connect(self.whole_end_edited)
        ed.btn_whole_end_auto = make_button("", "Ghost", self.whole_end_auto)
        lang.bind(ed.btn_whole_end_auto, "cinematic.wholeEndAuto")
        lang.bind(ed.btn_whole_end_auto, "cinematic.wholeEndAutoTip", "setToolTip")
        end_row = QHBoxLayout()
        end_row.setSpacing(theme.SPACE[1])
        end_row.addWidget(ed.sp_whole_end, 1)
        end_row.addWidget(ed.btn_whole_end_auto)
        form_row(form, "cinematic.wholeEnd", end_row)

        ed.sp_iv_start, ed.sp_iv_end = _dspin(0, 36000, 0), _dspin(0.2, 36000, 4.5)
        ed.sp_vid_start, ed.sp_vid_end = _dspin(0, 36000, 0), _dspin(0, 36000, 4.5)
        ed.sp_fade_in, ed.sp_fade_out = _dspin(0, 15, 0.9, 0.1), _dspin(0, 15, 1.1, 0.1)
        for sp in (ed.sp_iv_start, ed.sp_iv_end, ed.sp_vid_start, ed.sp_vid_end, ed.sp_fade_in, ed.sp_fade_out):
            sp.valueChanged.connect(self.interval_edited)

        form.addRow(section("editor.section.selectedMoment"))
        for label, a, b in (
            ("cinematic.song", ed.sp_iv_start, ed.sp_iv_end),
            ("cinematic.video", ed.sp_vid_start, ed.sp_vid_end),
            ("cinematic.fades", ed.sp_fade_in, ed.sp_fade_out),
        ):
            r = QHBoxLayout()
            r.setSpacing(theme.SPACE[1])
            sep = QLabel("→")
            sep.setObjectName("Caption")
            r.addWidget(a, 1)
            r.addWidget(sep)
            r.addWidget(b, 1)
            form_row(form, label, r)

        ed._cine_timer = CoalescedAction(16, ed.preview.update_cinematic, ed)
        specs = (
            ("cinematic.opacity", "sl_cine_op", "lb_cine_op", 20, 100, 100),
            ("cinematic.blur", "sl_cine_blur", "lb_cine_blur", 0, 100, 35),
            ("cinematic.scrim", "sl_cine_dim", "lb_cine_dim", 0, 75, 32),
            ("cinematic.vignette", "sl_cine_vig", "lb_cine_vig", 0, 100, 45),
            ("cinematic.grain", "sl_cine_grain", "lb_cine_grain", 0, 35, 8),
            ("cinematic.saturation", "sl_cine_sat", "lb_cine_sat", 0, 140, 82),
            ("cinematic.contrast", "sl_cine_con", "lb_cine_con", 60, 130, 92),
        )
        sliders = []
        form.addRow(section("editor.section.momentTreatment"))
        for title, sl_attr, lb_attr, lo, hi, val in specs:
            srow = SliderRow(lo, hi, val, lambda v: f"{v} %", min_label_width=42)
            setattr(ed, sl_attr, srow.slider)
            setattr(ed, lb_attr, srow.label)
            sliders.append((title, srow.slider, srow.label))
            form_row(form, title, srow)
            srow.valueChanged.connect(self.treatment_changed)
            srow.sliderReleased.connect(self.flush_treatment)
        ed._cine_sliders = tuple(sliders)

        lay.addLayout(form)
        return inner

    def build_moments_tab(self) -> QWidget:
        """Emotional moments: slow, lyric-driven beats on any background (marea.model.moments)."""
        ed = self.editor
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, theme.SPACE[3], theme.SPACE[1], 0)
        lay.setSpacing(theme.SPACE[2])
        ed.cb_moments = ToggleSwitch()
        lang.bind(ed.cb_moments, "cinematic.moments.enableTip", "setToolTip")
        ed.cb_moments.toggled.connect(self.moments_edited)
        lay.addWidget(section("cinematic.moments.enable", ed.cb_moments, first=True))
        hint = QLabel()
        lang.bind(hint, "cinematic.moments.markHint")
        hint.setObjectName("Caption")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        body = self._mom_body = QWidget()
        form = QFormLayout(body)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(theme.SPACE[2])
        body.setEnabled(False)
        ed.cb_moments.toggled.connect(body.setEnabled)
        prow = QHBoxLayout()
        ed.btn_mom_presets = {}
        for key, tkey in PRESET_KEYS.items():
            btn = make_button("", "Ghost", lambda _=False, k=key: self.preset_clicked(k))
            btn.setCheckable(True)
            lang.bind(btn, tkey)
            prow.addWidget(btn)
            ed.btn_mom_presets[key] = btn
        ed.btn_mom_prev = make_button("", "IconBtn", lambda: self.jump_moment(-1))
        ed.btn_mom_next = make_button("", "IconBtn", lambda: self.jump_moment(1))
        for btn, tip in ((ed.btn_mom_prev, "cinematic.moments.prevTip"), (ed.btn_mom_next, "cinematic.moments.nextTip")):
            lang.bind(btn, tip, "setToolTip")
            btn.setEnabled(False)
            prow.addWidget(btn)
        self._jump_icons()
        theme.signals.changed.connect(self._jump_icons)
        lang.signals.changed.connect(self.refresh_tips)
        form.addRow(prow)
        mrow = SliderRow(0, 100, 50, lambda v: f"{v} %", min_label_width=42)
        lang.bind(mrow, "cinematic.moments.intensityTip", "setToolTip")
        ed.sl_mom_intensity = mrow.slider
        ed.lb_mom_intensity = mrow.label
        form_row(form, "cinematic.moments.intensity", mrow)
        mrow.valueChanged.connect(self.moments_edited)
        mrow.sliderReleased.connect(self.flush_moments)
        ed.cmb_mom_freq = QComboBox()
        lang.bind_items(ed.cmb_mom_freq, [("cinematic.moments.freq.rare", "rare"), ("cinematic.moments.freq.balanced", "balanced"),
                                       ("cinematic.moments.freq.frequent", "frequent")])
        ed.cmb_mom_freq.currentIndexChanged.connect(self.moments_edited)
        form_row(form, "cinematic.moments.frequency", ed.cmb_mom_freq)
        ed.cmb_mom_length = QComboBox()
        lang.bind_items(ed.cmb_mom_length, [("cinematic.moments.lengthOpt.phrase", "phrase"), ("cinematic.moments.lengthOpt.stanza", "stanza")])
        lang.bind(ed.cmb_mom_length, "cinematic.moments.lengthTip", "setToolTip")
        ed.cmb_mom_length.currentIndexChanged.connect(self.moments_edited)
        form_row(form, "cinematic.moments.length", ed.cmb_mom_length)
        ed.sp_mom_min = _dspin(3, 15, 6, 0.5)
        lang.bind(ed.sp_mom_min, "cinematic.moments.minDurationTip", "setToolTip")
        ed.sp_mom_min.valueChanged.connect(self.moments_edited)
        form_row(form, "cinematic.moments.minDuration", ed.sp_mom_min)
        form.addRow(section("editor.section.effects"))
        ed.cb_mom_letterbox, ed.cb_mom_dilation, ed.cb_mom_grade = ToggleSwitch(), ToggleSwitch(), ToggleSwitch()
        for cb, key in ((ed.cb_mom_letterbox, "cinematic.moments.letterbox"), (ed.cb_mom_dilation, "cinematic.moments.timeDilation"),
                        (ed.cb_mom_grade, "cinematic.moments.grade")):
            lang.bind(cb, key)
            cb.toggled.connect(self.moments_edited)
            form.addRow(cb)
        lay.addWidget(body)
        lay.addWidget(section("editor.section.view"))
        ed.cb_mom_timeline = ToggleSwitch()
        lang.bind(ed.cb_mom_timeline, "cinematic.moments.timeline")
        lang.bind(ed.cb_mom_timeline, "cinematic.moments.timelineTip", "setToolTip")
        ed.cb_mom_timeline.setChecked(ed.settings.value("cinematic/momentsTimeline", False, type=bool))
        ed.cb_mom_timeline.toggled.connect(self.timeline_toggled)
        lay.addWidget(ed.cb_mom_timeline)
        ed.preview.set_moments_timeline(ed.cb_mom_timeline.isChecked())
        ed.list.viewport().installEventFilter(_VerseMenuFilter(self, ed.list))
        ed._mom_timer = CoalescedAction(80, self.sync_moments, ed)

        lay.addStretch()
        return scrollable(inner)

    def selected_interval(self) -> CinematicInterval | None:
        ed = self.editor
        if not ed.project:
            return None
        row = ed.iv_list.currentRow()
        ivs = ed.project.cinematic.intervals
        return ivs[row] if 0 <= row < len(ivs) else None

    @staticmethod
    def _fmt_interval_row(idx: int, iv: CinematicInterval) -> str:
        return (
            f"{idx + 1} · {fmt_ms(iv.start_ms, tenths=True)}–{fmt_ms(iv.end_ms, tenths=True)}"
            f"  ←  video {fmt_ms(iv.video_start_ms, tenths=True)}–{fmt_ms(iv.video_end_ms, tenths=True)}"
        )

    def sync_auto_opening_trim(self):
        ed = self.editor
        p = ed.project
        if not p or not p.cinematic.primary_video or not p.cinematic.auto_opening_trim or p.cinematic.whole_video:
            return  # the whole video starts where the user says and is cut by "Video end": the trim that ends it with the song would fight that
        res = p.cinematic.primary_video
        p.cinematic.opening_trim_ms = compute_opening_trim_ms(res.duration_ms, ed._song_duration_ms(), resource=res)

    def opening_trim_edited(self, *_):
        ed = self.editor
        p = ed.project
        if not p or not p.cinematic.primary_video:
            return
        res = p.cinematic.primary_video
        max_open = max(0.0, float(res.duration_ms) - MIN_INTERVAL_MS) if res.duration_ms > 0 else 36_000_000.0
        p.cinematic.auto_opening_trim = False
        p.cinematic.opening_trim_ms = min(max_open, max(0.0, round(ed.sp_open_trim.value() * 1000.0, 1)))
        self.refresh()

    def whole_toggled(self, on: bool):
        ed = self.editor
        p = ed.project
        if not p or not p.cinematic.primary_video:
            return
        cfg = p.cinematic
        if on:
            self._auto_trim_before = (id(p), cfg.auto_opening_trim)
            if cfg.auto_opening_trim:  # the automatic trim aims the video's END at the song's end: from the start is what "whole video" means
                cfg.auto_opening_trim, cfg.opening_trim_ms = False, 0.0
            cfg.enabled = True
        elif self._auto_trim_before == (id(p), True):
            cfg.auto_opening_trim = True
        cfg.whole_video = on
        if not on:
            self.sync_auto_opening_trim()
        self.refresh()
        ed.preview.update_cinematic()

    def whole_end_edited(self, *_):
        ed = self.editor
        p = ed.project
        if not p or not p.cinematic.primary_video:
            return
        p.cinematic.video_end_ms = max(0.0, round(ed.sp_whole_end.value() * 1000.0, 1))
        self.refresh()
        ed.preview.update_cinematic()

    def whole_end_auto(self):
        ed = self.editor
        if ed.project and ed.project.cinematic.primary_video:
            ed.project.cinematic.video_end_ms = 0.0
            self.refresh()
            ed.preview.update_cinematic()

    def _whole_info(self) -> str:
        """Caption of the whole-video option: the part of the video this clip shows, in step with the song."""
        ed = self.editor
        cfg = ed.project.cinematic
        v0, v1 = cfg.whole_video_bounds()
        c0, c1 = ed._clip_range()
        if v0 + c0 >= v1:
            return lang.t("cinematic.wholeEnded", end=fmt_ms(v1, tenths=True))
        tail = lang.t("cinematic.wholeTailFade") if v0 + c1 > v1 + 50.0 else ""
        return lang.t("cinematic.wholeInfo", start=fmt_ms(v0 + c0, tenths=True), end=fmt_ms(min(v1, v0 + c1), tenths=True), tail=tail)

    def auto_opening_trim(self):
        ed = self.editor
        p = ed.project
        if not p or not p.cinematic.primary_video:
            return
        p.cinematic.auto_opening_trim = True
        self.sync_auto_opening_trim()
        self.refresh()
        ed.notify(lang.t("cinematic.trimSet", time=fmt_ms(p.cinematic.opening_trim_ms, tenths=True)), "ok")

    def refresh(self, keep_id: str | None = None):
        ed = self.editor
        p = ed.project
        if not p:
            return
        cfg = p.cinematic
        with blocked_signals(ed.cb_cinematic):
            ed.cb_cinematic.setChecked(cfg.enabled)

        res = cfg.primary_video
        if res:
            lang.bind(ed.btn_video, "cinematic.replaceVideo")
            fps_txt = f"{int(round(res.fps))} fps" if abs(res.fps - round(res.fps)) < 0.01 else f"{res.fps:.2f} fps"
            has_trim, is_missing = cfg.opening_trim_ms >= 50.0, not Path(res.path).is_file()
            trim_ms = cfg.opening_trim_ms

            def info_text():
                trim_txt = lang.t("cinematic.infoTrim", time=fmt_ms(trim_ms, tenths=True)) if has_trim else ""
                missing = lang.t("cinematic.infoMissing") if is_missing else ""
                return (f"{Path(res.path).name} · {fmt_ms(res.duration_ms, tenths=True)} · {res.width}×{res.height} · {fps_txt}"
                        f"{trim_txt}{missing}")

            lang.bind_fn(ed.lb_video_info, "setText", lambda: ed.lb_video_info.setText(info_text()))
        else:
            lang.bind(ed.btn_video, "cinematic.importVideo")
            lang.bind(ed.lb_video_info, "cinematic.noVideo")

        prev_id = keep_id or (self.selected_interval().id if self.selected_interval() else "")
        with blocked_signals(ed.iv_list):
            ed.iv_list.clear()
            sel_row = -1
            for i, iv in enumerate(cfg.intervals):
                ed.iv_list.addItem(self._fmt_interval_row(i, iv))
                if iv.id == prev_id:
                    sel_row = i
            if sel_row < 0 and cfg.intervals:
                sel_row = 0
            if sel_row >= 0:
                ed.iv_list.setCurrentRow(sel_row)

        has_video = res is not None
        whole = has_video and cfg.whole_video
        for w in (ed.btn_suggest, ed.btn_add_iv):
            w.setEnabled(has_video and not whole)  # the separate moments are ignored while the whole video plays
        ed.iv_list.setEnabled(not whole)
        ed.sp_open_trim.setEnabled(has_video)
        ed.btn_open_auto.setEnabled(has_video and not whole)
        for w in (ed.sp_whole_end, ed.btn_whole_end_auto):
            w.setEnabled(whole)
        ed.cb_whole.setEnabled(has_video)
        with blocked_signals(ed.cb_whole):
            ed.cb_whole.setChecked(whole)
        end_max = max(0.2, cfg.usable_end_ms() / 1000.0) if has_video else 36000.0
        with blocked_signals(ed.sp_whole_end):
            ed.sp_whole_end.setMaximum(end_max)
            ed.sp_whole_end.setValue(min(cfg.video_end_ms / 1000.0, end_max) if has_video else 0.0)
        ed.lb_whole_info.setVisible(whole)
        if whole:
            lang.bind_fn(ed.lb_whole_info, "setText", lambda: ed.lb_whole_info.setText(self._whole_info()))
        max_open_s = max(0.0, (res.duration_ms - MIN_INTERVAL_MS) / 1000.0) if (res and res.duration_ms > 0) else 36000.0
        with blocked_signals(ed.sp_open_trim):
            ed.sp_open_trim.setMaximum(max(0.2, max_open_s))
            ed.sp_open_trim.setValue(cfg.opening_trim_ms / 1000.0 if has_video else 0.0)
        self.sync_controls()
        self.sync_moment_controls()
        self.sync_moments()

    def sync_controls(self):
        ed = self.editor
        p = ed.project
        iv = self.selected_interval()
        has_iv = iv is not None
        whole = bool(p and p.cinematic.whole_video and p.cinematic.primary_video)
        ed.btn_del_iv.setEnabled(has_iv and not whole)
        for sp in (ed.sp_iv_start, ed.sp_iv_end, ed.sp_vid_start, ed.sp_vid_end, ed.sp_fade_in, ed.sp_fade_out):
            sp.setEnabled(has_iv and not whole)
        res = p.cinematic.video_for(iv) if (p and iv) else (p.cinematic.primary_video if p else None)
        max_v = res.duration_ms / 1000.0 if (res and res.duration_ms > 0) else 36000.0
        if iv is not None:
            for sp, val, hi in (
                (ed.sp_iv_start, iv.start_ms / 1000.0, 36000.0),
                (ed.sp_iv_end, iv.end_ms / 1000.0, 36000.0),
                (ed.sp_vid_start, iv.video_start_ms / 1000.0, max_v),
                (ed.sp_vid_end, iv.video_end_ms / 1000.0, max_v),
                (ed.sp_fade_in, iv.fade_in_ms / 1000.0, 15.0),
                (ed.sp_fade_out, iv.fade_out_ms / 1000.0, 15.0),
            ):
                with blocked_signals(sp):
                    sp.setMaximum(max(0.2, hi))
                    sp.setValue(val)
        tr = (iv.treatment if iv is not None else (p.cinematic.default_treatment if p else CinematicTreatment())).clamped()
        vals = (
            round(tr.opacity * 100),
            round(tr.blur * 100),
            round(tr.dim * 100),
            round(tr.vignette * 100),
            round(tr.grain * 100),
            round(tr.saturation * 100),
            round(tr.contrast * 100),
        )
        for (_, sl, lb), v in zip(ed._cine_sliders, vals):
            with blocked_signals(sl):
                sl.setValue(v)
            lb.setText(f"{v} %")

    def toggled(self, on: bool):
        ed = self.editor
        if not ed.project:
            return
        ed.project.cinematic.enabled = on
        ed.preview.update_cinematic()
        self.sync_moments()

    def choose_video(self):
        ed = self.editor
        if not ed.project or self._video_busy:
            return
        path, _ = QFileDialog.getOpenFileName(ed, lang.t("cinematic.chooseTitle"), "", lang.t(VIDEO_FILTER))
        if path:
            self.import_video(path)

    def import_video(self, path: str | Path):
        ed = self.editor
        if not ed.project or self._video_busy:
            return
        project = ed.project
        vid_id = project.cinematic.next_video_id()
        had_video = project.cinematic.primary_video is not None
        self._video_busy = True
        ed.btn_video.setEnabled(False)
        ed.notify(lang.t("cinematic.probing"))

        def done(resource):
            self._video_busy = False
            ed.btn_video.setEnabled(True)
            if ed.project is not project:
                return
            project.cinematic.set_primary_video(resource)
            self.sync_auto_opening_trim()
            if not had_video:
                project.cinematic.enabled = True
            self.refresh()
            ed.preview.update_cinematic()
            ed.notify(lang.t("cinematic.videoReady", name=Path(resource.path).name, size=f"{resource.width}×{resource.height}"), "ok")

        def failed(err):
            self._video_busy = False
            ed.btn_video.setEnabled(True)
            msg = str(err) if isinstance(err, VideoError) else lang.t("cinematic.openFailed")
            ed.notify(msg, "error")

        pkg_attr("run_async", run_async)(lambda: probe_video(path, vid_id), done, failed)

    def suggest(self):
        ed = self.editor
        p = ed.project
        if not p or not p.cinematic.primary_video:
            ed.notify(lang.t("cinematic.importFirst"), "error")
            return
        self.sync_auto_opening_trim()
        res = p.cinematic.primary_video
        samples = p.audio_samples if ed.cmb_source.currentData() == "local" else None
        if samples is not None and cached_audio_analysis(samples, local.RATE) is None:
            self._suggest_after_analysis(p, samples)
            return
        song_dur = ed._song_duration_ms()
        gen_seed = self._suggest_gen if self._suggest_gen > 0 else None
        suggested = suggest_intervals(
            p.lyrics,
            res.duration_ms,
            audio_samples=samples,
            sample_rate=local.RATE,
            audio_offset_ms=p.audio_offset_ms if samples is not None else 0.0,
            range_ms=(0.0, song_dur),
            treatment=p.cinematic.default_treatment,
            video_id=res.id,
            resource=res,
            opening_trim_ms=p.cinematic.opening_trim_ms,
            song_duration_ms=song_dur,
            seed=gen_seed,
        )
        self._suggest_gen += 1
        if not suggested:
            ed.notify(lang.t("cinematic.noMoments"), "info")
            return
        p.cinematic.intervals = suggested
        p.cinematic.enabled = True
        c_start, c_end = ed._clip_range()
        focus_iv = next((iv for iv in suggested if iv.end_ms > c_start and iv.start_ms < c_end), suggested[0])
        self.refresh(keep_id=focus_iv.id)
        ed.preview.update_cinematic()
        ed.notify(lang.t("cinematic.suggested", count=len(suggested)), "ok")

    def _suggest_after_analysis(self, p, samples):
        """Analyse off the UI thread, then suggest for whatever `p` is by then; another click meanwhile does nothing."""
        if self._suggest_waiting is p:
            return
        self._suggest_waiting = p
        ed = self.editor
        ed.btn_suggest.setEnabled(False)

        def finish() -> bool:
            if self._suggest_waiting is p:
                self._suggest_waiting = None
            if ed.project is not p or p.cinematic.whole_video:  # the project changed, or separate moments no longer apply
                return False
            ed.btn_suggest.setEnabled(True)
            return True

        def done(_a):
            if finish():
                self.suggest()

        def failed(err):
            finish()
            traceback.print_exception(err)

        pkg_attr("run_async", run_async)(lambda: analyze_audio(samples, local.RATE), done, failed)

    def add_interval(self):
        ed = self.editor
        p = ed.project
        if not p or not p.cinematic.primary_video:
            return
        c_start, c_end = ed._clip_range()
        cur_ms = ed.preview.scene.engine.t * 1000.0 if ed.preview.scene else c_start
        start_ms = max(0.0, cur_ms)
        end_ms = min(max(c_end, start_ms + MIN_INTERVAL_MS), start_ms + DEFAULT_INTERVAL_MS)
        if end_ms - start_ms < MIN_INTERVAL_MS:
            start_ms = max(0.0, end_ms - DEFAULT_INTERVAL_MS)
        res = p.cinematic.primary_video
        dur = end_ms - start_ms
        open_ms = p.cinematic.opening_trim_ms
        song_dur = max(1.0, ed._song_duration_ms())
        v_max = max(0.0, float(res.duration_ms or DEFAULT_INTERVAL_MS))
        v_usable = max(0.0, v_max - open_ms - dur)
        v_offset = open_ms + min(1.0, start_ms / max(1.0, song_dur - dur)) * v_usable if v_max > dur else 0.0
        iv = p.cinematic.add_interval(start_ms, end_ms, video_start_ms=v_offset, video_end_ms=v_offset + dur)
        p.cinematic.enabled = True
        self.refresh(keep_id=iv.id)
        ed.preview.update_cinematic()

    def remove_interval(self):
        ed = self.editor
        p, iv = ed.project, self.selected_interval()
        if not p or not iv:
            return
        p.cinematic.remove_interval(iv.id)
        self.refresh()
        ed.preview.update_cinematic()

    def _on_interval_selected(self, _row: int):
        self.sync_controls()

    def _on_interval_double_clicked(self, _item):
        ed = self.editor
        iv = self.selected_interval()
        if not iv or not ed.project:
            return
        c_start, c_end = ed._clip_range()
        if c_start <= iv.start_ms <= c_end:
            ed.preview.seek(iv.start_ms - c_start)

    def interval_edited(self, *_):
        ed = self.editor
        p, iv = ed.project, self.selected_interval()
        if not p or not iv:
            return
        start_ms = round(ed.sp_iv_start.value() * 1000.0, 1)
        end_ms = round(ed.sp_iv_end.value() * 1000.0, 1)
        if end_ms < start_ms + 200.0:
            end_ms = start_ms + 200.0
            with blocked_signals(ed.sp_iv_end):
                ed.sp_iv_end.setValue(end_ms / 1000.0)
        res = p.cinematic.video_for(iv)
        max_v = float(res.duration_ms) if (res and res.duration_ms > 0) else 36_000_000.0
        v_start = min(max_v, round(ed.sp_vid_start.value() * 1000.0, 1))
        v_end = min(max_v, max(v_start, round(ed.sp_vid_end.value() * 1000.0, 1)))
        if abs(v_end - ed.sp_vid_end.value() * 1000.0) > 50:
            with blocked_signals(ed.sp_vid_end):
                ed.sp_vid_end.setValue(v_end / 1000.0)
        iv.start_ms, iv.end_ms = start_ms, end_ms
        iv.video_start_ms, iv.video_end_ms = v_start, v_end
        iv.fade_in_ms = round(ed.sp_fade_in.value() * 1000.0, 1)
        iv.fade_out_ms = round(ed.sp_fade_out.value() * 1000.0, 1)
        keep_id = iv.id
        p.cinematic.sort_intervals()
        self.refresh(keep_id=keep_id)
        ed.preview.update_cinematic()

    def treatment_changed(self, *_):
        ed = self.editor
        if not ed.project:
            return
        tr = CinematicTreatment(
            opacity=ed.sl_cine_op.value() / 100.0,
            blur=ed.sl_cine_blur.value() / 100.0,
            dim=ed.sl_cine_dim.value() / 100.0,
            vignette=ed.sl_cine_vig.value() / 100.0,
            grain=ed.sl_cine_grain.value() / 100.0,
            saturation=ed.sl_cine_sat.value() / 100.0,
            contrast=ed.sl_cine_con.value() / 100.0,
        ).clamped()
        for _, sl, lb in ed._cine_sliders:
            lb.setText(f"{sl.value()} %")
        ed.project.cinematic.default_treatment = copy.copy(tr)
        iv = self.selected_interval()
        if iv is not None:
            iv.treatment = tr
        if any(sl.isSliderDown() for _, sl, _ in ed._cine_sliders):
            if not ed._cine_timer.is_active():
                ed._cine_timer.schedule()
        else:
            ed.preview.update_cinematic()

    def flush_treatment(self):
        ed = self.editor
        if ed._cine_timer.is_active():
            ed._cine_timer.flush()

    # ---------------- emotional moments ----------------
    def moments_edited(self, *_):
        """A moments control changed: store it in the project and rebuild the plan (coalesced while the slider is held)."""
        ed = self.editor
        if not ed.project:
            return
        ed.project.cinematic.moments = MomentSettings(
            enabled=ed.cb_moments.isChecked(),
            intensity=ed.sl_mom_intensity.value() / 100.0,
            frequency=ed.cmb_mom_freq.currentData() or "balanced",
            min_duration_s=ed.sp_mom_min.value(),
            letterbox=ed.cb_mom_letterbox.isChecked(),
            time_dilation=ed.cb_mom_dilation.isChecked(),
            grade=ed.cb_mom_grade.isChecked(),
            marks=dict(ed.project.cinematic.moments.marks),  # the controls never own the marks
            length=ed.cmb_mom_length.currentData() or "phrase",
        ).clamped()
        ed.lb_mom_intensity.setText(f"{ed.sl_mom_intensity.value()} %")
        self._mark_presets()
        if ed.sl_mom_intensity.isSliderDown():
            if not ed._mom_timer.is_active():
                ed._mom_timer.schedule()
        else:
            self.sync_moments()

    def timeline_toggled(self, on: bool):
        ed = self.editor
        ed.settings.setValue("cinematic/momentsTimeline", bool(on))
        ed.preview.set_moments_timeline(on)

    def mark_of(self, row: int) -> str | None:
        """'on' (forced), 'off' (silenced) or None (automatic) for verse `row`."""
        p = self.editor.project
        if p is None or not 0 <= row < len(p.lyrics.lines):
            return None
        return p.cinematic.moments.marks.get(mark_keys(p.lyrics.lines)[row])

    def set_mark(self, row: int, state: str | None):
        ed = self.editor
        p = ed.project
        if p is None or not 0 <= row < len(p.lyrics.lines):
            return
        key = mark_keys(p.lyrics.lines)[row]
        if state in MARKS:
            p.cinematic.moments.marks[key] = state
        else:
            p.cinematic.moments.marks.pop(key, None)
        self.sync_moments()
        ed.list.viewport().update()

    def show_mark_menu(self, row: int, global_pos):
        ed = self.editor
        if ed.project is None:
            return
        menu, group, cur = QMenu(ed), None, self.mark_of(row)
        group = QActionGroup(menu)
        for state, key in (("on", "cinematic.moments.mark.force"), ("off", "cinematic.moments.mark.mute"), (None, "cinematic.moments.mark.auto")):
            act = QAction(lang.t(key), menu)
            act.setCheckable(True)
            act.setChecked(state == cur)
            act.setData(state or "")
            group.addAction(act)
            menu.addAction(act)
        chosen = menu.exec(global_pos)
        if chosen is not None:
            self.set_mark(row, chosen.data() or None)

    def flush_moments(self):
        ed = self.editor
        if ed._mom_timer.is_active():
            ed._mom_timer.flush()

    def sync_moment_controls(self):
        ed = self.editor
        if not ed.project:
            return
        ms = ed.project.cinematic.moments
        widgets = (ed.cb_moments, ed.sl_mom_intensity, ed.cmb_mom_freq, ed.cmb_mom_length, ed.sp_mom_min,
                   ed.cb_mom_letterbox, ed.cb_mom_dilation, ed.cb_mom_grade)
        for w in widgets:
            w.blockSignals(True)
        ed.cb_moments.setChecked(ms.enabled)
        self._mom_body.setEnabled(ms.enabled)  # signals are blocked here
        ed.sl_mom_intensity.setValue(round(ms.intensity * 100))
        ed.cmb_mom_freq.setCurrentIndex(max(0, ed.cmb_mom_freq.findData(ms.frequency)))
        ed.cmb_mom_length.setCurrentIndex(max(0, ed.cmb_mom_length.findData(ms.length)))
        ed.sp_mom_min.setValue(ms.min_duration_s)
        ed.cb_mom_letterbox.setChecked(ms.letterbox)
        ed.cb_mom_dilation.setChecked(ms.time_dilation)
        ed.cb_mom_grade.setChecked(ms.grade)
        for w in widgets:
            w.blockSignals(False)
        ed.lb_mom_intensity.setText(f"{ed.sl_mom_intensity.value()} %")
        self._mark_presets()

    def moments_for_range(self, start_ms: float, end_ms: float, settings: MomentSettings | None = None):
        """The plan for one exported range (None while the moments are off): every moment lies inside the range, and it is the
        same plan the preview shows when it is previewing that range. `settings`: a Corriente's moments instead of the project's."""
        return self._plan(self.editor.project, (float(start_ms), float(end_ms)), settings, wait=True)[1]

    def settings_from_look(self, fx) -> MomentSettings:
        """The project's moments settings with the look's `mom_*` values on top (its marks stay: they belong to the song)."""
        return MomentSettings(
            enabled=fx.mom_enabled, intensity=fx.mom_intensity, frequency=fx.mom_frequency, min_duration_s=fx.mom_min_duration_s,
            letterbox=fx.mom_letterbox, time_dilation=fx.mom_time_dilation, grade=fx.mom_grade, length=fx.mom_length,
            marks=dict(self.editor.project.cinematic.moments.marks)).clamped()

    def apply_look(self, fx):
        """A look (Corriente) was applied: store its moments settings in the project and show them."""
        if self.editor.project is None:
            return
        new = self.settings_from_look(fx)
        if new == self.editor.project.cinematic.moments:
            return  # a look that says nothing new about moments (e.g. restoring the saved state)
        self.editor.project.cinematic.moments = new
        self.sync_moment_controls()
        self.sync_moments()

    def _moment_text(self, p):
        """(wordfx library, matches) of the lyrics for the emotion score; (None, None) when the library cannot load."""
        if self._mom_text is None or self._mom_text[0] is not p.lyrics:
            from marea.wordfx import library
            from marea.wordfx.matcher import match_lyrics
            from marea.wordfx.rules import RulesError
            try:
                lib = library.load()
                self._mom_text = (p.lyrics, lib, match_lyrics(p.lyrics, lib))
            except (library.LibraryError, RulesError):
                self._mom_text = (p.lyrics, None, None)
        return self._mom_text[1], self._mom_text[2]

    def _moment_analysis(self, p, samples, wait: bool = False):
        """Audio analysis for the energy and the beat grid: from the cache, else computed off the UI thread and the plan rebuilt after.
        `wait`: an export must plan with the audio the preview will have, so it analyses now (the result is cached for the preview too)."""
        if samples is None or id(samples) in self._analysis_failed:
            return None
        got = cached_audio_analysis(samples, local.RATE)
        if got is None and wait:
            try:
                return analyze_audio(samples, local.RATE)
            except Exception:  # noqa: BLE001 - no audio analysis must not stop an export: its plan falls back to lyrics only
                self._analysis_failed.add(id(samples))
                return None
        if got is None and not self._analysis_busy:
            self._analysis_busy = True
            ed = self.editor

            def done(_a):
                self._analysis_busy = False
                if ed.project is not None:  # the project may have changed meanwhile: whichever is current asks again
                    self.sync_moments()

            def failed(_e):
                self._analysis_busy = False
                self._analysis_failed.add(id(samples))

            pkg_attr("run_async", run_async)(lambda: analyze_audio(samples, local.RATE), done, failed)
        return got

    def _plan(self, p, rng, settings: MomentSettings | None = None, explain: bool = False, wait: bool = False):
        """(cache key, plan) for `p` over the clip range `rng`. The scores are over the whole song and cached apart: only the cheap
        selection reruns when the range changes."""
        ed = self.editor
        cfg = p.cinematic
        ms = settings or cfg.moments
        if not ms.enabled:
            return None, None
        samples = p.audio_samples if ed.cmb_source.currentData() == "local" else None
        analysis = self._moment_analysis(p, samples, wait)
        offset = float(p.audio_offset_ms) if samples is not None else 0.0
        song_ms = ed._song_duration_ms() or None
        key = (id(p.lyrics), id(samples), analysis is not None, offset, song_ms, tuple(ms.to_dict().values()), rng)
        if key == self._mom_key and self._mom_project is p:
            return key, self._mom_plan
        lib, matches = self._moment_text(p)
        skey = (id(p.lyrics), id(analysis), offset, song_ms, id(lib))
        if self._mom_scores is None or self._mom_scores[0] != skey:
            signals: list = []
            self._mom_scores = (skey, score_lines(p.lyrics, analysis, offset, lib, matches, song_ms, signals), signals)
        report: list = []
        plan = build_moments(p.lyrics, ms, analysis=analysis, audio_offset_ms=offset, lib=lib, matches=matches,
                             song_ms=song_ms, range_ms=rng, scores=self._mom_scores[1], report=report)
        if explain:  # only the plan the preview shows is explained (not an export's, which may cover another range)
            self._mom_report = report
        return key, plan

    def sync_moments(self, push: bool = True):
        """Rebuild the moments plan when its inputs (or the clip range) changed and hand it to the preview; cheap when nothing changed."""
        ed = self.editor
        p = ed.project
        if p is None:
            return None
        cfg = p.cinematic
        key = plan = None
        if cfg.moments.enabled:
            rng = ed._clip_range()
            key, plan = self._plan(p, rng, explain=True)
        self._mom_key, self._mom_plan, self._mom_project = key, plan, p
        if push:
            ed.preview.set_moments(plan)
            self.refresh_tips()
            ed.btn_mom_prev.setEnabled(bool(plan))
            ed.btn_mom_next.setEnabled(bool(plan))
        return plan

    def refresh_tips(self):
        """Verse tooltips: the line, and while moments are on, why it did or did not get one (score, outcome, strongest signals)."""
        ed = self.editor
        p = ed.project
        if p is None:
            return
        on = self._mom_plan is not None or p.cinematic.moments.enabled
        why = dict(self._mom_report) if on and self._mom_scores is not None else {}
        scores, signals = (self._mom_scores[1], self._mom_scores[2]) if self._mom_scores is not None else ([], [])
        for i, line in enumerate(p.lyrics.lines):
            item = ed.list.item(i)
            if item is None:
                break
            tip = line.text
            if i in why and i < len(scores):
                top = sorted(((v, k) for k, v in signals[i].items() if v is not None and v >= 0.3), reverse=True)[:2]
                tip += "\n" + lang.t("cinematic.moments.why.line", score=f"{scores[i]:.2f}", reason=lang.t(WHY_KEYS.get(why[i], WHY_KEYS["below_priority"])))
                if top:
                    tip += "\n" + lang.t("cinematic.moments.why.top", signals=", ".join(f"{lang.t(SIGNAL_KEYS[k])} {v:.2f}" for v, k in top))
            item.setToolTip(tip)

    def _jump_icons(self):
        ed = self.editor
        ed.btn_mom_prev.setIcon(theme.icon("skip-back", theme.current.text, 16))
        ed.btn_mom_next.setIcon(theme.icon("skip-forward", theme.current.text, 16))

    def jump_moment(self, step: int):
        """Seek the preview to the anticipation of the previous (-1) or next (+1) moment of the clip and play."""
        ed = self.editor
        plan = self._mom_plan
        if not plan:
            return
        start0 = ed._clip_range()[0]
        now = start0 + ed._pos_ms
        starts = [m.start_ms for m in plan.moments]
        target = next((s for s in starts if s > now + 50.0), None) if step > 0 else next((s for s in reversed(starts) if s < now - 500.0), None)
        if target is None:
            return
        ed.preview.seek(target - start0)
        ed.preview.set_playing(True)

    def preset_clicked(self, key: str):
        ed = self.editor
        if not ed.project:
            return
        intensity, freq = INTENSITY_PRESETS[key]
        with blocked_signals(ed.sl_mom_intensity), blocked_signals(ed.cmb_mom_freq):
            ed.sl_mom_intensity.setValue(round(intensity * 100))
            ed.cmb_mom_freq.setCurrentIndex(max(0, ed.cmb_mom_freq.findData(freq)))
        self.moments_edited()

    def _mark_presets(self):
        ed = self.editor
        for key, (intensity, freq) in INTENSITY_PRESETS.items():
            on = abs(ed.sl_mom_intensity.value() / 100.0 - intensity) < 0.011 and ed.cmb_mom_freq.currentData() == freq
            ed.btn_mom_presets[key].setChecked(on)
