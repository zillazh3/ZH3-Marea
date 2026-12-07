"""Oleaje: kinetic typography studio (experimental). The stage is the real preview (same Scene as the editor and the export); the rack on
the right edits a preset, saves it and assigns it. Selected line plays the open song's line with its real timing; Free text is a
playground where the simulation is live: drag letters, push or pull them with the cursor. Nothing here reaches an export except the saved
presets and assignments, which the editor reads from their files.
"""
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QMessageBox, QSlider, QTabWidget, QVBoxLayout, QWidget)

from marea.demo_cover import demo_cover
from marea.engine.engine import Params
from marea.kinetic.params import BEHAVIORS, RANGES, RELEVANT, KineticParams
from marea.kinetic.presets import SEMANTIC, PresetError, Store, load_store, save_store
from marea.kinetic.studio import AssignModel, Tween, free_lyrics, line_lyrics, plan_for, sung_lines
from marea.render.scene import Style
from marea.ui import lang, theme
from marea.ui.oleaje.assign import AssignTab
from marea.ui.preview import PreviewWidget
from marea.ui.widgets import CoalescedAction, SliderRow, ToggleSwitch, blocked_signals, make_button, scrollable
from marea.wordfx import library, rules as rules_mod
from marea.wordfx.kinetic_bridge import KinStudio
from marea.wordfx.songs import SongError

TWEEN_S = 0.9  # a preset switch glides to the new look this long (instant with reduced motion)
STEPS = 1000  # every slider is an int over its RANGES entry
SOURCES = (("oleaje.source.line", "line"), ("oleaje.source.free", "free"))
CURSORS = (("oleaje.cursor.repel", "repel"), ("oleaje.cursor.attract", "attract"), ("oleaje.cursor.off", "off"))
BEHAVIOR_KEYS = {
    "neutral": "oleaje.behavior.neutral", "elastic": "oleaje.behavior.elastic", "gravity": "oleaje.behavior.gravity",
    "fragment": "oleaje.behavior.fragment", "wave": "oleaje.behavior.wave", "impact": "oleaje.behavior.impact",
    "morph": "oleaje.behavior.morph", "float": "oleaje.behavior.float", "pulse": "oleaje.behavior.pulse", "echo": "oleaje.behavior.echo",
    "stretch": "oleaje.behavior.stretch", SEMANTIC: "oleaje.behavior.semantic",
}
PARAM_KEYS = {
    "speed": "oleaje.param.speed", "intensity": "oleaje.param.intensity", "elasticity": "oleaje.param.elasticity",
    "damping": "oleaje.param.damping", "response": "oleaje.param.response", "settle_s": "oleaje.param.settle", "bpm": "oleaje.param.bpm",
    "gravity": "oleaje.param.gravity", "bounce": "oleaje.param.bounce", "friction": "oleaje.param.friction", "cycle": "oleaje.param.cycle",
    "floor_em": "oleaje.param.floor", "dispersion": "oleaje.param.dispersion", "amp": "oleaje.param.amp", "freq": "oleaje.param.freq",
    "phase": "oleaje.param.phase", "imp_strength": "oleaje.param.impStrength", "recovery": "oleaje.param.recovery",
    "morph_hold": "oleaje.param.morphHold", "drift": "oleaje.param.drift",
}
COMMON = ("speed", "intensity", "elasticity", "damping", "response", "settle_s", "bpm")  # always shown; the rest only for their behavior


def to_int(name: str, v: float) -> int:
    lo, hi = RANGES[name]
    return round((v - lo) / (hi - lo) * STEPS)


def to_value(name: str, i: int) -> float:
    lo, hi = RANGES[name]
    return lo + (hi - lo) * i / STEPS


def visible_params(behavior: str) -> tuple[str, ...]:
    """The sliders that mean something for `behavior`: the common ones plus that behavior's own."""
    return COMMON + RELEVANT.get(behavior, ())


class OleajePage(QWidget):
    def __init__(self, settings, toast, get_project, store_path: Path | None = None, prefer_gpu: bool = True):
        super().__init__()
        self.settings, self.toast, self.get_project, self.store_path, self.prefer_gpu = settings, toast, get_project, store_path, prefer_gpu
        self.studio = KinStudio()
        self.built = False

    # ---- lifecycle ----
    def showEvent(self, e):
        super().showEvent(e)
        self.build()
        self.refresh_song()
        self.preview.set_playing(True)

    def hideEvent(self, e):
        if self.built:
            self.preview.set_playing(False)
            self._anim.stop()
        super().hideEvent(e)

    def shutdown(self):
        if self.built:
            self._anim.stop()
            self.preview.shutdown()

    def build(self):
        if self.built:
            return
        self.built = True
        self.store, self.store_error = Store(), ""
        try:
            self.store = load_store(self.store_path)
        except PresetError as e:  # a broken file is shown and never overwritten
            self.store_error = str(e)
        self.lib, self.rules = library.load(), rules_mod.load()
        self.preset_id = "heartbeat"
        self.params = self.store.get(self.preset_id).params
        self.tween = Tween(self.params, TWEEN_S)
        self._lyrics, self._range, self._plan = None, (0.0, 1.0), None
        self._cover = demo_cover()
        self.reduce = self.settings.value("oleaje/reduce_motion", theme.reduced_motion(), type=bool)

        self.preview = PreviewWidget(self, prefer_gpu=self.prefer_gpu, async_video=False)  # same Scene and context choice as the editor
        self.preview.setMinimumSize(300, 530)
        self.preview.on_scene = self._on_scene
        self.preview.set_pointer_handler(self._on_pointer)
        self.preview.position.connect(self._on_position)
        self.preview.playing_changed.connect(self._on_playing)
        self._anim = QTimer(self, interval=16)
        self._anim.timeout.connect(self._tick_tween)
        self._debounce = QTimer(self, singleShot=True, interval=300)
        self._debounce.timeout.connect(self.load_source)

        title = QLabel()
        title.setObjectName("H1")
        lang.bind(title, "nav.oleaje")
        sub = QLabel()
        sub.setObjectName("Caption")
        lang.bind(sub, "oleaje.experimental")
        root = QVBoxLayout(self)
        root.setContentsMargins(theme.SPACE[6], theme.SPACE[5], theme.SPACE[6], theme.SPACE[6])
        root.setSpacing(theme.SPACE[3])
        root.addWidget(title)
        root.addWidget(sub)
        body = QHBoxLayout()
        body.setSpacing(theme.SPACE[5])
        body.addLayout(self._stage(), 1)
        rack = QWidget()
        rack.setLayout(self._rack())
        scroll = scrollable(rack)
        scroll.setFixedWidth(400)
        body.addWidget(scroll)
        root.addLayout(body, 1)
        self.refresh_song()
        self._select(self.preset_id, animate=False)

    # ---- stage ----
    def _stage(self) -> QVBoxLayout:
        self.cmb_source, self.cmb_line, self.cmb_cursor = QComboBox(), QComboBox(), QComboBox()
        lang.bind_items(self.cmb_source, SOURCES)
        lang.bind_items(self.cmb_cursor, CURSORS)
        self.txt_free = QLineEdit("")
        lang.bind(self.txt_free, "oleaje.freePlaceholder", "setPlaceholderText")
        self.txt_free.setMaxLength(120)
        self.cb_anchors, self.cb_reduce, self.cb_loop = ToggleSwitch(), ToggleSwitch(), ToggleSwitch()
        lang.bind(self.cb_loop, "oleaje.loop")
        lang.bind(self.cb_anchors, "oleaje.anchors")
        lang.bind(self.cb_reduce, "oleaje.reducedMotion")
        self.cb_reduce.setChecked(self.reduce)
        self.cb_loop.setChecked(self.settings.value("oleaje/loop", True, type=bool))
        self.preview.loop_playback = self.cb_loop.isChecked()
        self.hint = QLabel()
        self.hint.setObjectName("Caption")
        self.hint.setWordWrap(True)
        self.btn_play = make_button("", "Ghost", self.toggle_play)
        lang.bind(self.btn_play, "oleaje.pause")
        self.scrub = QSlider(Qt.Horizontal)
        self.scrub.setRange(0, STEPS)
        self.lbl_time = QLabel("0.0 s")
        self.lbl_time.setObjectName("Caption")
        self.cmb_source.currentIndexChanged.connect(lambda _=0: self.load_source())
        self.cmb_line.currentIndexChanged.connect(lambda _=0: self.load_source())
        self.txt_free.textChanged.connect(lambda _: self._debounce.start())
        self.cmb_cursor.currentIndexChanged.connect(lambda _=0: self._flags())
        self.cb_anchors.toggled.connect(lambda _: self._flags())
        self.cb_reduce.toggled.connect(self._set_reduce)
        self.cb_loop.toggled.connect(self._set_loop)
        self._scrub_action = CoalescedAction(16, self._flush_scrub, self)
        self.scrub.valueChanged.connect(self._on_scrub)
        self.scrub.sliderReleased.connect(self._scrub_action.flush)

        lay = QVBoxLayout()
        src = QHBoxLayout()
        src.addWidget(self.cmb_source)
        src.addWidget(self.cmb_line, 1)
        src.addWidget(self.txt_free, 1)
        lay.addLayout(src)
        lay.addWidget(self.preview, 1)
        transport = QHBoxLayout()
        transport.addWidget(self.btn_play)
        transport.addWidget(self.scrub, 1)
        transport.addWidget(self.lbl_time)
        lay.addLayout(transport)
        opts = QHBoxLayout()
        for w in (self.cb_loop, self.cb_anchors, self.cb_reduce, self.cmb_cursor):
            opts.addWidget(w)
        opts.addStretch(1)
        lay.addLayout(opts)
        lay.addWidget(self.hint)
        return lay

    def refresh_song(self):
        """Re-read the open song: its sung lines go to the line picker; without one Free text is the only source."""
        p = self.get_project()
        lyrics = getattr(p, "lyrics", None)
        rows = [(i, lyrics.lines[i].text) for i in sung_lines(lyrics)] if lyrics is not None else []
        key = (id(lyrics), len(rows))
        if getattr(self, "_song_key", None) == key:
            return
        self._song_key = key
        with blocked_signals(self.cmb_line), blocked_signals(self.cmb_source):
            self.cmb_line.clear()
            for i, text in rows:
                self.cmb_line.addItem(text[:60], i)
            self.cmb_source.model().item(0).setEnabled(bool(rows))
            self.cmb_source.setCurrentIndex(0 if rows else 1)
        self._make_assign_model(p)
        self.load_source()

    def _make_assign_model(self, project):
        track = ""
        if getattr(project, "lyrics", None) is not None:
            from marea.wordfx.plan import track_key
            track = track_key(project.lyrics, project.track.id if getattr(project, "track", None) else "")
        try:
            self.model = AssignModel(self.store, track, getattr(project, "lyrics", None), self.store_path)
        except SongError as e:  # a broken song file: assignments for the song are unavailable until it is fixed
            self.toast(str(e), "error")
            self.model = AssignModel(self.store, "", None, self.store_path)
        self.assign.set_model(self.model)

    @property
    def source(self) -> str:
        return self.cmb_source.currentData()

    def load_source(self):
        """(Re)build what the stage plays from the chosen source and show it."""
        project = self.get_project()
        got = line_lyrics(project.lyrics, self.cmb_line.currentData()) if self.source == "line" and project is not None else None
        if got is None:
            with blocked_signals(self.cmb_source):
                if self.source == "line":
                    self.cmb_source.setCurrentIndex(1)
            got = free_lyrics(self.txt_free.text())
        self._lyrics, self._range = got
        live = self.source == "free"
        self.cmb_line.setVisible(not live)
        self.txt_free.setVisible(live)
        self.cmb_cursor.setEnabled(live)
        self.hint.setText(lang.t("oleaje.hint.free") if live else lang.t("oleaje.hint.line"))
        self._flags()
        self._plan = plan_for(self._lyrics, self.tween.at(time.monotonic()), self.lib, self.rules)
        pv = self.preview
        pv.set_wordfx(self._plan, False, rebuild=False)
        cover = getattr(project, "cover", None) if project is not None else None
        pv.set_project(SimpleNamespace(lyrics=self._lyrics, cover=cover or self._cover), Style(), Params(reduce=self.reduce), self._range)
        pv.set_playing(self.isVisible())

    def _on_scene(self, scene):
        scene.kin_studio = self.studio  # preview only: the editor's scene and every export never have one

    def _flags(self):
        s = self.studio
        s.live, s.anchors, s.mode = self.source == "free", self.cb_anchors.isChecked(), self.cmb_cursor.currentData() or "off"
        if not s.live:
            s.pointer, s.pressed = None, False

    def _on_pointer(self, pos, pressed: bool):
        if self.studio.live:
            self.studio.pointer, self.studio.pressed = pos, pressed and pos is not None

    def toggle_play(self):
        pv = self.preview
        if not pv.playing and self.scrub.value() >= STEPS:  # stopped at the end (Loop off): play again from the start
            pv.seek(0)
        pv.set_playing(not pv.playing)

    def _set_loop(self, on: bool):
        self.preview.loop_playback = on
        self.settings.setValue("oleaje/loop", on)

    def _set_reduce(self, on: bool):
        self.reduce = on
        self.settings.setValue("oleaje/reduce_motion", on)
        self.load_source()

    def _on_scrub(self, v: int):
        if not self.scrub.isSliderDown():  # keyboard and page steps: a full seek at once
            self.preview.seek(v / STEPS * self.preview.duration)
        elif not self._scrub_action.is_active():
            self._scrub_action.schedule()

    def _flush_scrub(self):  # like the Editor: short pre-roll while dragging, the full one on release
        self.preview.seek(self.scrub.value() / STEPS * self.preview.duration, fast=self.scrub.isSliderDown())

    def _on_position(self, ms: float, dur: float):
        if not self.scrub.isSliderDown():  # playback must not move the handle the user holds before the seek runs
            with blocked_signals(self.scrub):
                self.scrub.setValue(round(ms / max(1.0, dur) * STEPS))
        self.lbl_time.setText(f"{ms / 1000:.1f} / {dur / 1000:.1f} s")

    def _on_playing(self, on: bool):
        lang.bind(self.btn_play, "oleaje.pause" if on else "oleaje.play")

    # ---- rack ----
    def _rack(self) -> QVBoxLayout:
        tabs = QTabWidget()
        preset_tab = QWidget()
        preset_tab.setLayout(self._preset_tab())
        self.assign = AssignTab(lambda msg: self.toast(msg, "error"))
        tabs.addTab(preset_tab, "")
        tabs.addTab(self.assign, "")
        lang.bind_fn(tabs, "tabs", lambda: (tabs.setTabText(0, lang.t("oleaje.tab.preset")), tabs.setTabText(1, lang.t("oleaje.tab.assign"))))
        lay = QVBoxLayout()
        lay.addWidget(tabs)
        return lay

    def _preset_tab(self) -> QVBoxLayout:
        self.cmb_preset, self.cmb_behavior = QComboBox(), QComboBox()
        self.lbl_state = QLabel()
        self.lbl_state.setObjectName("Caption")
        self.lbl_state.setWordWrap(True)
        self.cmb_preset.activated.connect(lambda _=0: self._select(self.cmb_preset.currentData()))
        lang.bind_items(self.cmb_behavior, [(BEHAVIOR_KEYS[b], b) for b in (*BEHAVIORS, SEMANTIC)])
        self.cmb_behavior.activated.connect(lambda _=0: self._edit(behavior=self.cmb_behavior.currentData()))
        self.buttons = {}
        grid = QGridLayout()
        for n, (key, fn) in enumerate((("save", self.save), ("saveAs", self.save_as), ("revert", self.revert), ("rename", self.rename),
                                       ("duplicate", self.duplicate), ("delete", self.delete), ("import", self.import_dialog),
                                       ("export", self.export_dialog))):
            b = self.buttons[key] = make_button("", "Ghost", lambda _=False, fn=fn: fn())
            grid.addWidget(b, n // 3, n % 3)
        for key, text in (("save", "oleaje.btn.save"), ("saveAs", "oleaje.btn.saveAs"), ("revert", "oleaje.btn.revert"),
                          ("rename", "oleaje.btn.rename"), ("duplicate", "oleaje.btn.duplicate"), ("delete", "oleaje.btn.delete"),
                          ("import", "oleaje.btn.import"), ("export", "oleaje.btn.export")):
            lang.bind(self.buttons[key], text)

        self.sliders: dict[str, SliderRow] = {}
        self.slider_form = QFormLayout()
        for name in (*COMMON, *(n for fs in RELEVANT.values() for n in fs)):
            if name in self.sliders:
                continue
            row = self.sliders[name] = SliderRow(0, STEPS, to_int(name, getattr(KineticParams(), name)), lambda i, n=name: self._fmt(n, i),
                                                 min_label_width=48)
            row.valueChanged.connect(lambda i, n=name: self._edit(**{n: to_value(n, i)}))
            label = QLabel()
            lang.bind(label, PARAM_KEYS[name])
            self.slider_form.addRow(label, row)
        self.cb_trails, self.cb_blur = ToggleSwitch(), ToggleSwitch()
        lang.bind(self.cb_trails, "oleaje.trails")
        lang.bind(self.cb_blur, "oleaje.blur")
        self.cb_trails.toggled.connect(lambda on: self._edit(trails=on))
        self.cb_blur.toggled.connect(lambda on: self._edit(blur=on))

        lay = QVBoxLayout()
        lay.setSpacing(theme.SPACE[3])
        lay.addWidget(self.cmb_preset)
        lay.addWidget(self.lbl_state)
        lay.addLayout(grid)
        form = QFormLayout()
        label = QLabel()
        lang.bind(label, "oleaje.behavior.label")
        form.addRow(label, self.cmb_behavior)
        lay.addLayout(form)
        lay.addLayout(self.slider_form)
        lay.addWidget(self.cb_trails)
        lay.addWidget(self.cb_blur)
        lay.addStretch(1)
        self._fill_presets()
        return lay

    @staticmethod
    def _fmt(name: str, i: int) -> str:
        v = to_value(name, i)
        return f"{v:.0f}" if name == "bpm" else f"{v:.2f} s" if name in ("settle_s", "cycle", "morph_hold") else f"{v:.2f}"

    def _fill_presets(self):
        with blocked_signals(self.cmb_preset):
            self.cmb_preset.clear()
            for p in self.store.all():
                self.cmb_preset.addItem(p.name if not p.builtin else lang.t("oleaje.builtinName", name=p.name), p.id)
            self.cmb_preset.setCurrentIndex(max(0, self.cmb_preset.findData(self.preset_id)))

    # ---- editing ----
    @property
    def dirty(self) -> bool:
        p = self.store.get(self.preset_id)
        return p is None or p.params != self.params

    def _select(self, pid: str, animate: bool = True):
        p = self.store.get(pid)
        if p is None:
            return
        self.preset_id, self.params = pid, p.params
        self._glide(p.params, animate)
        self._sync()

    def _edit(self, **changes):
        self.params = replace(self.params, **changes).clamped()
        self._glide(self.params, False)  # sliders answer at once; only a preset switch glides
        self._sync(controls=False)

    def revert(self):
        self._select(self.preset_id)

    def _glide(self, target: KineticParams, animate: bool):
        d = TWEEN_S if animate and not self.reduce else 0.0
        self.tween.to(target, time.monotonic(), d)
        if d > 0.0:
            self._anim.start()
        else:
            self._anim.stop()
            self._apply(target)

    def _tick_tween(self):
        now = time.monotonic()
        self._apply(self.tween.at(now))
        if self.tween.done(now):
            self._anim.stop()

    def _apply(self, params: KineticParams):
        if self._lyrics is None:
            return
        self._plan = plan_for(self._lyrics, params, self.lib, self.rules)
        self.preview.update_wordfx(self._plan)

    def _sync(self, controls: bool = True):
        """Controls and buttons follow `self.params`; with `controls=False` the sliders keep the user's hand where it is."""
        p = self.params
        if controls:
            with blocked_signals(self.cmb_behavior), blocked_signals(self.cb_trails), blocked_signals(self.cb_blur):
                self.cmb_behavior.setCurrentIndex(max(0, self.cmb_behavior.findData(p.behavior)))
                self.cb_trails.setChecked(p.trails)
                self.cb_blur.setChecked(p.blur)
            for name, row in self.sliders.items():
                with blocked_signals(row):
                    row.setValue(to_int(name, getattr(p, name)))
                row.update_readout()
        shown = visible_params(p.behavior)
        for name, row in self.sliders.items():
            self.slider_form.setRowVisible(row, name in shown)
        semantic = p.behavior == SEMANTIC
        self.cb_trails.setEnabled(not semantic)
        builtin = self.store.get(self.preset_id).builtin if self.store.get(self.preset_id) else True
        writable = not self.store_error
        dirty = self.dirty
        self.buttons["save"].setEnabled(writable and dirty and not builtin)
        self.buttons["saveAs"].setEnabled(writable)
        self.buttons["revert"].setEnabled(dirty)
        for k in ("rename", "delete"):
            self.buttons[k].setEnabled(writable and not builtin)
        self.buttons["duplicate"].setEnabled(writable)
        self.buttons["import"].setEnabled(writable)
        if self.store_error:
            lang.bind(self.lbl_state, "oleaje.msg.storeBroken", error=self.store_error)
        elif dirty:
            lang.bind(self.lbl_state, "oleaje.modifiedBuiltin" if builtin else "oleaje.modified")
        else:
            lang.bind(self.lbl_state, "oleaje.builtinNote" if builtin else "oleaje.savedNote")
        self.preview.setToolTip(lang.t("oleaje.msg.semanticNote") if semantic else "")

    # ---- presets ----
    def _persist(self) -> bool:
        try:
            save_store(self.store, self.store_path)
            return True
        except (PresetError, OSError) as e:
            self.toast(lang.t("oleaje.msg.error", error=str(e)), "error")
            return False

    def _after_store_change(self):
        self._fill_presets()
        self._sync()
        self.assign.rebuild()

    def save(self):
        if self.store_error or self.store.get(self.preset_id) is None or self.store.get(self.preset_id).builtin:
            return self.save_as()
        self.store.update(self.preset_id, self.params)
        if self._persist():
            self._after_store_change()
            self.toast(lang.t("oleaje.msg.saved", name=self.store.get(self.preset_id).name), "success")

    def _ask_name(self, default: str) -> str | None:
        name, ok = QInputDialog.getText(self, lang.t("oleaje.prompt.title"), lang.t("oleaje.prompt.name"), text=default)
        return name.strip() if ok and name.strip() else None

    def save_as(self, name: str | None = None):
        cur = self.store.get(self.preset_id)
        name = name or self._ask_name(lang.t("oleaje.prompt.default", name=cur.name if cur else ""))
        if not name or self.store_error:
            return
        try:
            p = self.store.add(name, self.params)
        except PresetError as e:
            return self.toast(lang.t("oleaje.msg.error", error=str(e)), "error")
        self.preset_id = p.id
        if self._persist():
            self._after_store_change()
            self.toast(lang.t("oleaje.msg.saved", name=p.name), "success")

    def duplicate(self):
        cur = self.store.get(self.preset_id)
        self.save_as(lang.t("oleaje.copyName", name=cur.name) if cur else "")

    def rename(self, name: str | None = None):
        cur = self.store.get(self.preset_id)
        if cur is None or cur.builtin or self.store_error:
            return
        name = name or self._ask_name(cur.name)
        if name:
            self.store.rename(self.preset_id, name)
            if self._persist():
                self._after_store_change()

    def delete(self, confirm: bool = True):
        cur = self.store.get(self.preset_id)
        if cur is None or cur.builtin or self.store_error:
            return
        if confirm and QMessageBox.question(self, lang.t("oleaje.prompt.deleteTitle"), lang.t("oleaje.prompt.deleteText", name=cur.name)) != QMessageBox.Yes:
            return
        self.store.delete(self.preset_id)
        self._persist()
        self._fill_presets()
        self._select(self.store.all()[0].id, animate=False)
        self.assign.rebuild()

    def import_file(self, path) -> int:
        try:
            added = self.store.import_file(Path(path))
        except PresetError as e:
            self.toast(lang.t("oleaje.msg.error", error=str(e)), "error")
            return 0
        if added and self._persist():
            self._fill_presets()
            self._select(added[0].id)
            self.assign.rebuild()
            self.toast(lang.t("oleaje.msg.imported", count=len(added)), "success")
        return len(added)

    def export_file(self, path) -> bool:
        cur = self.store.get(self.preset_id)
        try:
            if self.dirty:  # export what is on screen, under the preset's name
                tmp = Store()
                tmp.presets[self.preset_id] = replace(cur, params=self.params)
                tmp.export_file(Path(path), self.preset_id)
            else:
                self.store.export_file(Path(path), self.preset_id)
        except (PresetError, OSError) as e:
            self.toast(lang.t("oleaje.msg.error", error=str(e)), "error")
            return False
        self.toast(lang.t("oleaje.msg.exported"), "success")
        return True

    def import_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, lang.t("oleaje.btn.import"), "", lang.t("oleaje.filter"))
        if path:
            self.import_file(path)

    def export_dialog(self):
        cur = self.store.get(self.preset_id)
        path, _ = QFileDialog.getSaveFileName(self, lang.t("oleaje.btn.export"), f"{cur.name}.json", lang.t("oleaje.filter"))
        if path:
            self.export_file(path)
