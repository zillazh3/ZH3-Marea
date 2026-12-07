"""TTML Studio: prepare (sources + tagged lyrics), sync with the audio models, then edit the result on a timeline."""
import dataclasses
import hashlib
import html
import time
from pathlib import Path

from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QKeySequence, QShortcut, QValidator
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from marea.async_util import run_async
from marea.audio import local
from marea.audio.player import PreviewAudioPlayer
from marea.lab import alignment as A
from marea.lab import env
from marea.lab.align_job import (
    IDENTITY,
    LINK_GAP_MS,
    TAGS,
    apply_result,
    format_draft_line,
    from_text_result,
    request_layers,
    split_inline_backing,
    tag_of,
    text_request_lines,
    verse_labels,
)
from marea.lab.session import Session
from marea.lab.ttml_in import from_ttml
from marea.paths import app_data, reveal_in_folder
from marea.sysutil import find_ffmpeg, is_local_path, safe_filename
from marea.ui import lang, theme
from marea.ui.lab.runner import Runner
from marea.ui.ttml_studio.prepare import HelpPopover, PrepareView
from marea.ui.ttml_studio.prereq import lab_root, layer_problem, prerequisites
from marea.ui.ttml_studio.sheet import LyricSheet
from marea.ui.ttml_studio.timeline import StudioTimeline, compute_peaks, fmt_clock, line_tag, reasons, severity, severity_color
from marea.ui.widgets import EmptyState, make_button, scrollable

JUMP_MS = 5000
NUDGE_MS, NUDGE_BIG_MS = 10, 100
EMPTY, PREPARE, EDIT = 0, 1, 2
HINT_KEY = "studio/hint_done"
SPLIT_KEY = "studio/split"
SHEET_W = 360
NEW_LINE_MS = 2000


class TimeBox(QSpinBox):
    """A time in milliseconds written as m:ss.mmm; a bare number is still read as milliseconds."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(0, 3_600_000)
        self.setSingleStep(10)

    def textFromValue(self, value: int) -> str:
        return f"{value // 60000}:{value % 60000 / 1000:06.3f}"

    def valueFromText(self, text: str) -> int:
        try:
            if ":" in text:
                minutes, seconds = text.split(":", 1)
                return int(minutes or 0) * 60000 + round(float(seconds.replace(",", ".") or 0) * 1000)
            return int(text.split()[0])
        except (ValueError, IndexError):
            return self.value()

    def validate(self, text: str, pos: int):
        ok = all(c.isdigit() or c in ":., " for c in text)
        return (QValidator.Acceptable if ok and text.strip() else QValidator.Intermediate if ok else QValidator.Invalid), text, pos


class StudioPage(QWidget):
    def __init__(self, editor, runner: Runner | None = None, player=None, parent=None):
        super().__init__(parent)
        self.setObjectName("StudioPage")
        self.editor, self.settings, self.notify = editor, editor.settings, editor.notify
        self.root = lab_root(self.settings)
        self.runner = runner or Runner(self.root, parent=self)
        self.player = player or PreviewAudioPlayer()
        self.session: Session | None = None
        self.skeleton = None
        self._original = None
        self._orig_project = None
        self._seen = object()
        self._key = None
        self._samples: dict[str, object] = {}
        self._peaks: dict[str, tuple] = {}  # waveform peaks per source, computed once on a worker thread
        self._source = "mix"
        self._draft, self._draft_overlaps, self._from_asr = [], [], False
        self._realign_id, self._busy_now = "", False
        self._stop_at, self._loop, self._cursor = None, False, 0.0
        self._msg, self._t0 = "", 0.0
        self._export_path: Path | None = None
        self._icon_buttons: list[tuple[QPushButton, str]] = []
        self._clipboard: list = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(theme.SPACE[6], theme.SPACE[5], theme.SPACE[6], theme.SPACE[4])
        lay.setSpacing(theme.SPACE[3])
        head = QHBoxLayout()
        title = QLabel()
        title.setObjectName("H1")
        lang.bind(title, "nav.ttmlStudio")
        self.btn_prepare = make_button("", "Ghost", self._to_prepare)
        lang.bind(self.btn_prepare, "studio.backToLyrics")
        self.btn_prepare.setVisible(False)
        self.btn_edit = make_button("", "Ghost", self._back_to_edit)
        lang.bind(self.btn_edit, "studio.backToEdit")
        self.btn_edit.setVisible(False)
        head.addWidget(title)
        head.addStretch()
        head.addWidget(self.btn_edit)
        head.addWidget(self.btn_prepare)
        lay.addLayout(head)

        self.stack = QStackedWidget()
        self.empty = EmptyState("studio-nav", "", "", [("", lambda *_: self.editor.search_requested.emit(), True),
                                                       ("", lambda *_: self.editor.open_requested.emit(), False)])
        lang.bind(self.empty.head, "studio.empty.title")
        lang.bind(self.empty.body, "studio.empty.body")
        lang.bind(self.empty.buttons[0], "nav.search")
        lang.bind(self.empty.buttons[1], "home.openProject")
        self.prepare = PrepareView()
        self.stack.addWidget(self.empty)
        self.stack.addWidget(scrollable(self.prepare))
        self.stack.addWidget(self._build_edit())
        self.stack.currentChanged.connect(self._view_changed)
        lay.addWidget(self.stack, 1)

        self.bar = QProgressBar()
        self.bar.setRange(0, 0)  # the sidecar reports stages, not a percentage: an honest busy bar plus the stage and elapsed time
        self.bar.setTextVisible(False)
        self.bar.setVisible(False)
        self.lb_progress = QLabel()
        self.lb_progress.setObjectName("Muted")  # muted, not the faint caption: it carries the only feedback of a minute-long job
        self.lb_progress.setWordWrap(True)
        lang.bind(self.lb_progress, "studio.progress.aria", "setAccessibleName")
        lay.addWidget(self.bar)
        lay.addWidget(self.lb_progress)

        p = self.prepare
        p.transcribe_requested.connect(self._transcribe)
        p.sync_requested.connect(self._sync)
        p.open_requested.connect(self._open_json)
        p.cancel_requested.connect(self._cancel)
        p.audio_requested.connect(self._choose_audio)
        p.settings_requested.connect(self._open_settings)
        p.options_changed.connect(self._refresh_status)
        self.runner.stage.connect(self._progress)
        self.runner.done.connect(self._on_done)
        self.runner.failed.connect(self._on_failed)
        self.runner.cancelled.connect(self._on_cancelled)
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._tick)
        self.autosave_timer = QTimer(self)  # a held arrow key must not write the whole alignment on every repeat
        self.autosave_timer.setSingleShot(True)
        self.autosave_timer.setInterval(800)
        self.autosave_timer.timeout.connect(self._write_autosave)
        self.elapsed = QTimer(self)
        self.elapsed.setInterval(1000)
        self.elapsed.timeout.connect(self._render_progress)
        self.help_keys = HelpPopover("studio.help.keys", self)
        theme.signals.changed.connect(self._theme_changed)
        lang.signals.changed.connect(self._refresh_status)
        lang.signals.changed.connect(lambda: self.session and self._after_edit())  # sheet rows and alerts are built text
        self._sync_project()

    # ---- building the editor view ----
    def _icon_btn(self, icon: str, tip_key: str, handler, checkable: bool = False) -> QPushButton:
        b = make_button("", "IconBtn", handler)
        b.setFixedSize(36, 36)
        b.setCheckable(checkable)
        b.setProperty("studio", True)  # opts into the visible focus ring and checked state of the theme
        b.setFocusPolicy(Qt.TabFocus)  # the ring shows for the keyboard, not after every click
        lang.bind(b, tip_key, "setToolTip")
        lang.bind(b, tip_key, "setAccessibleName")
        self._icon_buttons.append((b, icon))
        b.setIcon(theme.icon(icon, theme.current.text, 20))
        return b

    def _text_btn(self, icon: str, key: str, handler) -> QPushButton:
        b = make_button("", "Ghost", handler)
        lang.bind(b, key)
        self._icon_buttons.append((b, icon))
        b.setIcon(theme.icon(icon, theme.current.text, 16))
        return b

    def _theme_changed(self):
        for b, icon in self._icon_buttons:
            b.setIcon(theme.icon(icon, theme.current.text, 16 if b.text() else 20))
        for i, tag in enumerate(TAGS):
            self.cb_tag.setItemIcon(i, theme.icon(f"studio-tag-{tag}", theme.current.text, 16))
        if self.session:
            self._after_edit()  # the sheet's icons and severity colors belong to the theme

    def _label(self, key: str) -> QLabel:
        lb = QLabel()
        lb.setObjectName("Muted")
        lang.bind(lb, key)
        return lb

    def _build_edit(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(theme.SPACE[3])

        bar = QFrame()
        bar.setObjectName("Card")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(theme.SPACE[3], theme.SPACE[2], theme.SPACE[3], theme.SPACE[2])
        bl.setSpacing(theme.SPACE[1])
        self.btn_start = self._icon_btn("studio-to-start", "studio.tr.start", self._to_start)
        self.btn_back = self._icon_btn("studio-back5", "studio.tr.back", lambda: self._jump(-JUMP_MS))
        self.btn_play = self._icon_btn("studio-play", "studio.tr.play", self._toggle_play)
        self.btn_fwd = self._icon_btn("studio-fwd5", "studio.tr.fwd", lambda: self._jump(JUMP_MS))
        self.btn_loop = self._icon_btn("studio-loop", "studio.tr.loop", self._set_loop, checkable=True)
        for b in (self.btn_start, self.btn_back, self.btn_play, self.btn_fwd, self.btn_loop):
            bl.addWidget(b)
        self.lb_time = QLabel("0:00.00 / 0:00.00")
        self.lb_time.setObjectName("Body")
        self.lb_time.setMinimumWidth(150)
        self.lb_time.setAlignment(Qt.AlignCenter)
        bl.addWidget(self.lb_time)
        bl.addSpacing(theme.SPACE[3])
        self.cb_source = QComboBox()
        self.cb_source.currentIndexChanged.connect(self._source_changed)
        lang.bind(self.cb_source, "studio.tr.source", "setToolTip")
        lang.bind(self.cb_source, "studio.tr.source", "setAccessibleName")
        bl.addWidget(self.cb_source)
        bl.addStretch()
        bl.addWidget(self._label("studio.tr.offset"))
        self.sp_offset = QSpinBox()
        self.sp_offset.setRange(-10000, 10000)
        self.sp_offset.setSuffix(" ms")
        lang.bind(self.sp_offset, "studio.tr.offsetTip", "setToolTip")
        lang.bind(self.sp_offset, "studio.tr.offset", "setAccessibleName")
        self.sp_offset.editingFinished.connect(self._offset_edited)
        bl.addWidget(self.sp_offset)
        self.btn_undo = self._icon_btn("studio-undo", "studio.tr.undo", self._undo)
        self.btn_redo = self._icon_btn("studio-redo", "studio.tr.redo", self._redo)
        self.btn_zout = self._icon_btn("studio-zoom-out", "studio.tr.zoomOut", lambda: self.timeline.zoom(1.25))
        self.btn_zin = self._icon_btn("studio-zoom-in", "studio.tr.zoomIn", lambda: self.timeline.zoom(0.8))
        self.btn_fit = self._icon_btn("studio-zoom-fit", "studio.tr.fit", lambda: self.timeline.fit())
        self.btn_help = self._icon_btn("studio-help", "studio.help.keysTip", self._show_keys)
        for b in (self.btn_undo, self.btn_redo, self.btn_zout, self.btn_zin, self.btn_fit, self.btn_help):
            bl.addWidget(b)
        lay.addWidget(bar)

        edit = QHBoxLayout()
        edit.setSpacing(theme.SPACE[2])
        self.btn_insert = self._text_btn("studio-add", "studio.edit.insert", self._insert)
        self.btn_copy = self._text_btn("studio-copy", "studio.edit.copy", self._copy)
        self.btn_paste = self._text_btn("studio-paste", "studio.edit.paste", self._paste)
        self.btn_dup = self._text_btn("studio-duplicate", "studio.edit.duplicate", self._duplicate)
        self.btn_link = self._text_btn("studio-link", "studio.edit.link", self._link_menu)
        self.btn_repeat = self._text_btn("studio-repeat-timing", "studio.edit.repeat", self._apply_repeats)
        for button, key in ((self.btn_insert, "studio.edit.insertTip"), (self.btn_copy, "studio.edit.copyTip"),
                            (self.btn_paste, "studio.edit.pasteTip"), (self.btn_dup, "studio.edit.duplicateTip"),
                            (self.btn_link, "studio.edit.linkTip"), (self.btn_repeat, "studio.edit.repeatTip")):
            lang.bind(button, key, "setToolTip")
            edit.addWidget(button)
        edit.addStretch()
        lay.addLayout(edit)

        status = QHBoxLayout()  # the alerts keep their own row: beside six buttons they were cut off below 1400 px
        status.setSpacing(theme.SPACE[2])
        self.lb_review = QLabel()
        self.lb_review.setTextFormat(Qt.RichText)
        self.btn_prev_review = make_button("", "Ghost", lambda: self._review_step(-1))
        self.btn_next_review = make_button("", "Ghost", lambda: self._review_step(1))
        lang.bind(self.btn_prev_review, "studio.review.prev")
        lang.bind(self.btn_next_review, "studio.review.next")
        lang.bind(self.btn_prev_review, "studio.review.prevTip", "setToolTip")
        lang.bind(self.btn_next_review, "studio.review.nextTip", "setToolTip")
        self.hint = QLabel()
        self.hint.setObjectName("Muted")
        self.hint.setWordWrap(True)
        lang.bind(self.hint, "studio.hint")
        self.hint.setVisible(not self.settings.value(HINT_KEY, False, type=bool))
        status.addWidget(self.lb_review)
        status.addWidget(self.btn_prev_review)
        status.addWidget(self.btn_next_review)
        status.addSpacing(theme.SPACE[3])
        status.addWidget(self.hint, 1)
        status.addStretch()
        lay.addLayout(status)

        self.sheet = LyricSheet()
        self.timeline = StudioTimeline()
        self.split = QSplitter(Qt.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(theme.SPACE[2])
        self.split.addWidget(self.sheet)
        self.split.addWidget(scrollable(self.timeline))
        self.split.setStretchFactor(1, 1)
        width = int(self.settings.value(SPLIT_KEY, SHEET_W))
        self.split.setSizes([width, max(400, 1200 - width)])
        self.split.splitterMoved.connect(lambda pos, _: self.settings.setValue(SPLIT_KEY, self.split.sizes()[0]))
        lay.addWidget(self.split, 1)
        tl = self.timeline
        tl.seek_requested.connect(self._seek)
        tl.range_changed.connect(lambda _: self._refresh_inspector())
        tl.clip_selected.connect(lambda _: self._refresh_inspector())
        tl.clip_trimmed.connect(self._trimmed)
        tl.clip_moved.connect(self._moved)
        tl.clip_context.connect(self._context_menu)
        tl.clip_play.connect(self._play_clip)
        self.sheet.picked.connect(self._picked_in_sheet)
        self.sheet.text_edited.connect(self._sheet_text)
        self.sheet.play_requested.connect(self._play_clip)
        self.sheet.context_requested.connect(self._context_menu)
        self._shortcuts()

        lay.addWidget(self._build_inspector())

        foot = QHBoxLayout()
        foot.addStretch()
        self.btn_preview = make_button("", "Ghost", self._preview)
        lang.bind(self.btn_preview, "studio.preview")
        self.btn_restore = make_button("", "Ghost", self._back)
        lang.bind(self.btn_restore, "studio.restore")
        self.btn_export = make_button("", "Primary", self._approve)
        lang.bind(self.btn_export, "studio.export")
        self.btn_export.setIcon(theme.icon("studio-export", theme.current.on_accent, 18))
        for b in (self.btn_preview, self.btn_restore):
            foot.addWidget(b)
        foot.addSpacing(theme.SPACE[4])
        foot.addWidget(self.btn_export)
        lay.addLayout(foot)
        return page

    def _build_inspector(self) -> QWidget:
        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(theme.SPACE[4], theme.SPACE[3], theme.SPACE[4], theme.SPACE[3])
        cl.setSpacing(theme.SPACE[2])

        self.lb_context = QLabel()
        self.lb_context.setTextFormat(Qt.RichText)
        self.lb_context.setWordWrap(True)
        cl.addWidget(self.lb_context)

        row = QHBoxLayout()
        self.ed_line = QLineEdit()
        lang.bind(self.ed_line, "studio.insp.textPlaceholder", "setPlaceholderText")
        lang.bind(self.ed_line, "studio.insp.text", "setAccessibleName")
        self.ed_line.returnPressed.connect(self._apply_text)
        self.cb_tag = QComboBox()
        for tag in TAGS:
            self.cb_tag.addItem(theme.icon(f"studio-tag-{tag}", theme.current.text, 16), f"({tag})", tag)
        self.cb_tag.activated.connect(lambda i: self._retag(self.cb_tag.itemData(i)))
        lang.bind(self.cb_tag, "studio.insp.tag", "setToolTip")
        lang.bind(self.cb_tag, "studio.insp.tag", "setAccessibleName")
        row.addWidget(self.ed_line, 1)
        row.addWidget(self.cb_tag)
        cl.addLayout(row)

        row = QHBoxLayout()
        self.sp_start, self.sp_end = TimeBox(), TimeBox()
        for sp, key in ((self.sp_start, "studio.insp.start"), (self.sp_end, "studio.insp.end")):
            lang.bind(sp, key, "setAccessibleName")
            sp.editingFinished.connect(self._apply_times)  # same commit rule as the text: Enter or leaving the field
            row.addWidget(self._label(key))
            row.addWidget(sp)
        row.addSpacing(theme.SPACE[3])
        self.btn_split = self._text_btn("studio-split", "studio.insp.splitShort", self._split_here)
        lang.bind(self.btn_split, "studio.insp.split", "setToolTip")
        self.btn_realign = self._text_btn("studio-realign", "studio.insp.realignShort", self._realign)
        lang.bind(self.btn_realign, "studio.insp.realign", "setToolTip")
        self.btn_accept = make_button("", "Ghost", self._accept)  # always there, so the row never jumps; it just goes inactive
        lang.bind(self.btn_accept, "studio.insp.accept")
        self.btn_delete = make_button("", "Ghost", self._delete)
        lang.bind(self.btn_delete, "studio.insp.delete")
        for w in (self.btn_split, self.btn_realign, self.btn_accept):
            row.addWidget(w)
        row.addStretch()
        row.addWidget(self.btn_delete)
        cl.addLayout(row)
        self._inspector_widgets = (self.ed_line, self.cb_tag, self.sp_start, self.sp_end, self.btn_split, self.btn_realign, self.btn_delete)
        return card

    def _shortcuts(self):
        tl = self.timeline
        keys = {
            "Space": self._toggle_play, "Shift+Space": self._play_selection_loop, "Home": self._to_start,
            "J": lambda: self._jump(-JUMP_MS), "L": lambda: self._jump(JUMP_MS), "S": self._split_here,
            "Left": lambda: self._nudge(-NUDGE_MS), "Right": lambda: self._nudge(NUDGE_MS),
            "Shift+Left": lambda: self._nudge(-NUDGE_BIG_MS), "Shift+Right": lambda: self._nudge(NUDGE_BIG_MS),
            "Delete": self._delete, "Ctrl+Z": self._undo, "Ctrl+Y": self._redo, "Ctrl+Shift+Z": self._redo,
            "Ctrl+Space": self._play_selected, "Return": self._play_selected, "Enter": self._play_selected, "Escape": self._escape,
            "+": lambda: tl.zoom(0.8, self._anchor()), "=": lambda: tl.zoom(0.8, self._anchor()),
            "Ctrl+=": lambda: tl.zoom(0.8, self._anchor()), "Ctrl++": lambda: tl.zoom(0.8, self._anchor()),
            "-": lambda: tl.zoom(1.25, self._anchor()), "Ctrl+-": lambda: tl.zoom(1.25, self._anchor()), "F": tl.fit,
            "Ctrl+C": self._copy, "Ctrl+V": self._paste, "Ctrl+D": self._duplicate, "Ins": self._insert,
            "N": lambda: self._review_step(1), "Shift+N": lambda: self._review_step(-1),
            **{str(i + 1): (lambda tag=tag: self._retag(tag)) for i, tag in enumerate(TAGS)},
        }
        for target in (tl, self.sheet):  # the widgets themselves, not their children: typing in a cell stays typing
            for seq, fn in keys.items():
                QShortcut(QKeySequence(seq), target, activated=fn).setContext(Qt.WidgetShortcut)

    def _show_keys(self):
        self.help_keys.adjustSize()
        self.help_keys.move(self.btn_help.mapToGlobal(QPoint(self.btn_help.width() - self.help_keys.width(), self.btn_help.height() + 4)))
        self.help_keys.show()

    def _escape(self):
        """Esc backs out one level: first the time range, then the selected clip."""
        if self.timeline.selection:
            self.timeline.set_range(None)
            self._refresh_inspector()
        elif self.timeline.selected:
            self._select("")

    # ---- project / sources ----
    def showEvent(self, e):
        super().showEvent(e)
        self._sync_project()
        if self.stack.currentIndex() == PREPARE and not self._busy_now:
            self._refresh_status()  # something may have been installed or deleted since the last visit

    @property
    def project(self):
        return self.editor.project

    def _sync_project(self):
        proj = self.editor.project
        if proj is self._seen:
            return
        self._seen = proj
        if proj is None:
            self.session = None
            self.stack.setCurrentIndex(EMPTY)
            return
        key = (getattr(proj, "audio_file", None), getattr(proj, "title", ""))
        if self.session is not None and key == self._key:
            return  # the Editor only changed something else about the same song: keep the work in progress
        self._key, self._orig_project, self.session = key, proj, None
        self._samples = {"mix": getattr(proj, "audio_samples", None)}
        self._peaks = {}
        self._export_path = None
        self._detect_source()
        p = self.prepare
        if self.mode == "ttml":
            p.set_text_mode(False, "\n".join(self._summary_line(l) for l in self.skeleton.lines))
        else:
            p.set_text_mode(True)
            p.ed_text.setPlainText("\n".join(l.text for l in getattr(proj.lyrics, "lines", [])))
        p.set_lang(self.skeleton.language[:2] if self.skeleton and self.skeleton.language else "")
        p.set_audio_label(Path(proj.audio_file).name if getattr(proj, "audio_file", None) else None)
        # the best local setup that is actually installed is the starting point; a person with their own stems changes it
        p.set_mode("layers" if layer_problem(self.root) is None
                   else "sep" if env.separator_model_ready(self.root) and env.separation_installed(self.root) else "none")
        self.stack.setCurrentIndex(PREPARE)
        self._view_changed(PREPARE)  # also when the view was already Prepare: the session is gone, so is the way back
        self._refresh_status()

    @staticmethod
    def _summary_line(line) -> str:
        tag = tag_of({"role": line.role, "agent": line.agent, "bg": line.bg})
        return f"({tag}) {line.text}" if tag else line.text

    def _detect_source(self):
        src = getattr(self._orig_project, "source", None)
        self.mode, self.skeleton, self._original = "text", None, None
        if src and Path(src).suffix.lower() in (".ttml", ".xml") and Path(src).exists():
            data = Path(src).read_bytes()
            skeleton = from_ttml(data, 0)
            if request_layers(skeleton):
                skeleton.source_lyrics = {"kind": "ttml", "path_hint": str(src), "sha256": hashlib.sha256(data).hexdigest()}
                self.mode, self.skeleton, self._original = "ttml", skeleton, data

    def _language(self) -> str:
        return self.prepare.lang_code() or (self.skeleton.language[:2] if self.skeleton else "")

    def _problem(self, asr: bool = False, language: str | None = None) -> str | None:
        p = self.prepare
        return prerequisites(self.root, lang=self._language() if language is None else language, separate=p.want_sep(),
                             karaoke=p.want_layers(), stems=p.stems_mode, asr=asr,
                             audio=getattr(self._orig_project, "audio_file", None))

    def _refresh_status(self):
        self.prepare.set_status(self._problem(language=self._language() or "en") or "")

    def _open_settings(self):
        win = self.window()
        if hasattr(win, "open_lab_model_settings"):
            win.open_lab_model_settings(env.KARAOKE_MODEL if env.is_installed(self.root) else "")

    def _choose_audio(self):
        path, _ = QFileDialog.getOpenFileName(self, lang.t("lab.audio.chooseTitle"), "", lang.t("lab.audio.chooseFilter"))
        if not path:
            return
        self._progress(lang.t("lab.progress.readingAudio"))

        def done(samples):
            self._orig_project.audio_file, self._orig_project.audio_samples = Path(path), samples
            self._samples["mix"] = samples
            self._peaks.pop("mix", None)
            self.prepare.set_audio_label(Path(path).name)
            self._progress("")
            self._refresh_status()
            refresh = getattr(self.editor, "_refresh_audio_tab", None)
            if callable(refresh):
                refresh()

        run_async(lambda: local.decode(path), done, lambda e: self._progress(lang.t("lab.progress.cannotReadChosen", error=e)))

    # ---- progress and safety ----
    def _progress(self, text: str):
        self._msg = text
        self._render_progress()

    def _render_progress(self):
        if self._busy_now:
            seconds = int(time.monotonic() - self._t0)
            text = f"{self._msg or lang.t('studio.progress.working')} · {seconds // 60}:{seconds % 60:02d}"
        else:
            text = self._msg
        self.lb_progress.setText(text)

    def _busy(self, on: bool):
        self._busy_now = on
        self._t0 = time.monotonic()
        self.bar.setVisible(on)
        (self.elapsed.start if on else self.elapsed.stop)()
        self.prepare.set_busy(on)
        self.btn_realign.setEnabled(not on)
        self._render_progress()

    def _cancel(self):
        self.runner.cancel()
        self._progress(lang.t("lab.common.cancelling"))

    def _ask_discard(self) -> str:
        """"save", "discard" or "cancel" for work that would be replaced."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(lang.t("studio.discard.title"))
        box.setText(lang.t("studio.discard.body"))
        save = box.addButton(lang.t("studio.discard.save"), QMessageBox.AcceptRole)
        drop = box.addButton(lang.t("studio.discard.drop"), QMessageBox.DestructiveRole)
        box.addButton(lang.t("lab.common.cancel"), QMessageBox.RejectRole)
        box.exec()
        return "save" if box.clickedButton() is save else "discard" if box.clickedButton() is drop else "cancel"

    def _confirm_discard(self) -> bool:
        """True when it is fine to replace the session: nothing was edited, or the person chose to save or drop the edits."""
        if self.session is None or not self.session._undo:
            return True
        self._write_autosave()  # whatever the person answers, the edits so far are on disk
        choice = self._ask_discard()
        if choice == "save":
            path, _ = QFileDialog.getSaveFileName(self, lang.t("studio.discard.saveTitle"), str(self._autosave_path()), lang.t("studio.discard.filter"))
            if not path:
                return False
            try:
                A.save(self.session.alignment, path)
            except OSError as e:
                self._progress(lang.t("lab.progress.saveFailed", error=e))
                return False
            return True
        return choice == "discard"

    def _autosave_path(self) -> Path:
        title = getattr(self._orig_project, "title", "") or "letra"
        return app_data() / "letras" / (safe_filename(title, "letra") + ".autosave.alignment.json")

    def _autosave(self):
        """Every edit is saved beside the exports, so a crash, a re-sync or closing the app never costs the timing work."""
        if self.session is not None and self.session._undo:
            self.autosave_timer.start()

    def _write_autosave(self):
        self.autosave_timer.stop()
        if self.session is None or not self.session._undo:
            return
        try:
            path = self._autosave_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            A.save(self.session.alignment, path)
        except OSError as e:
            self._progress(lang.t("studio.autosave.failed", error=e))

    # ---- sync / transcribe ----
    def _job_params(self) -> dict:
        p = self.prepare
        stems = p.stems()
        return {
            "audio": str(self._orig_project.audio_file), "ffmpeg": find_ffmpeg(),
            "separate": env.SEPARATION_MODEL if p.want_sep() else "",
            "karaoke": env.KARAOKE_MODEL if p.want_layers() else "", **({"stems": stems} if stems else {}),
        }

    def _check_ready(self, asr: bool) -> bool:
        if not self.prepare.stems_complete():
            self._progress(lang.t("studio.stems.incomplete"))
            return False
        problem = self._problem(asr=asr)
        if problem:
            self._progress(problem)
        return not problem

    def _transcribe(self):
        if not self._check_ready(asr=True):
            return
        self._busy(True)
        self.runner.ask("asr", model=env.ASR_MODEL, lang=self.prepare.lang_code(), **self._job_params())

    def _sync(self):
        if not self._check_ready(asr=False):
            return
        if self.mode == "ttml":
            lines = request_layers(self.skeleton)
        else:
            try:
                lines = text_request_lines(self.prepare.ed_text.toPlainText().splitlines(), self._draft)
            except ValueError as e:
                self._progress(str(e))
                return
            if not lines:
                self._progress(lang.t("lab.progress.needLyrics"))
                return
        if not self._confirm_discard():
            return
        self._busy(True)
        self._realign_id = ""
        self.runner.ask("align", lang=self._language(), lines=lines, **self._job_params())

    def _on_done(self, cmd: str, data: dict):
        self._busy(False)
        p = self.prepare
        if cmd == "asr":
            self._from_asr, self._draft, self._draft_overlaps = True, split_inline_backing(data["lines"]), data.get("overlaps", [])
            p.ed_text.setPlainText("\n".join(format_draft_line(l) for l in self._draft))
            i = p.cb_lang.findData(data["language"])
            if not p.lang_code() and i >= 0:
                p.cb_lang.setCurrentIndex(i)
            sus = sum(l.get("suspect", False) for l in data["lines"])
            self._progress(lang.t("lab.progress.draft", language=data["language"], count=len(self._draft))
                           + (lang.t("lab.progress.draftSuspect", count=sus) if sus else "") + lang.t("lab.progress.draftReview"))
        elif cmd == "align" and self._realign_id:
            errors = self.session.apply_realign(self._realign_id, data, free=True)
            self._after_edit()
            self._progress(lang.t("lab.progress.realigned") if not errors else lang.t("lab.progress.realignFailed", error=errors[0]))
        elif cmd == "align":
            if self.mode == "ttml":
                al, original = apply_result(self.skeleton, data), self._original
            else:
                al, original = from_text_result(data, "asr" if self._from_asr else "text"), None
                if self._draft_overlaps:
                    al.source_lyrics["overlaps"] = self._draft_overlaps
            self.session, self._original = Session(al, original), original
            self._populate()
            n = len(self._review_lines())
            self._progress(lang.t("studio.synced", count=n) if n else lang.t("studio.syncedClean"))

    def _on_failed(self, _cmd: str, message: str):
        self._busy(False)
        self._progress(message or lang.t("lab.progress.failedGeneric"))
        self.notify(self.lb_progress.text(), "error")

    def _on_cancelled(self):
        self._busy(False)
        self._progress(lang.t("lab.common.cancelled"))

    def _view_changed(self, index: int):
        self._progress("")  # a message belongs to the view it was shown in
        self.btn_prepare.setVisible(index == EDIT)
        self.btn_edit.setVisible(index == PREPARE and self.session is not None)

    def _to_prepare(self):
        self._stop()
        self.stack.setCurrentIndex(PREPARE)

    # ---- editing ----
    def _populate(self):
        self._stop()
        self.timeline.set_session(self.session)
        self._load_sources()
        self.sp_offset.setValue(int(self.session.alignment.global_offset.get("ms", 0)))
        self.stack.setCurrentIndex(EDIT)
        self.timeline.setFocus()
        self._cursor = 0.0
        self._show_time(0.0)
        self._after_edit()

    def _after_edit(self):
        issues = self.session.review_issues() if self.session else {}  # once per edit, shared by everything below
        self.timeline.refresh(issues)
        self.sheet.fill(self.session, issues)
        self._refresh_inspector(issues)
        self.btn_undo.setEnabled(bool(self.session and self.session._undo))
        self.btn_redo.setEnabled(bool(self.session and self.session._redo))
        blockers = self._blockers(issues)
        self.btn_export.setEnabled(bool(self.session) and not blockers)
        if blockers:
            labels = verse_labels(self.session.alignment.lines)
            lang.bind(self.btn_export, "studio.review.blockedTip", "setToolTip", lines=", ".join(labels.get(i, "?") for i in blockers[:8]))
        else:
            lang.unbind(self.btn_export, "setToolTip")
            self.btn_export.setToolTip("")
        self._autosave()

    def _selected_line(self):
        found = self.session.find(self.timeline.selected) if (self.session and self.timeline.selected) else None
        return found[1] if found and found[0] == "line" else None

    def _refresh_inspector(self, issues: dict | None = None):
        line = self._selected_line()
        for w in self._inspector_widgets:
            w.setEnabled(line is not None)
        if issues is None:
            issues = self.session.review_issues() if self.session else {}
        flagged = self._review_lines(issues)
        self._show_counts(issues)
        self.btn_prev_review.setEnabled(bool(flagged))
        self.btn_next_review.setEnabled(bool(flagged))
        self.btn_accept.setEnabled(line is not None and line.id in issues)
        self.sheet.sync(self.timeline.selected_ids, self.timeline.selected)
        picked = bool(self._picked_ids())
        self.btn_copy.setEnabled(picked)
        self.btn_dup.setEnabled(picked)
        self.btn_paste.setEnabled(bool(self._clipboard))
        self.btn_insert.setEnabled(self.session is not None)
        self.btn_link.setEnabled(line is not None and line.bg and bool(self._link_candidates(line)))
        repeats = len(self.session.repeat_matches(self._repeat_source())) if self.session else 0
        self.btn_repeat.setEnabled(repeats > 0)
        lang.bind(self.btn_repeat, "studio.edit.repeatCount" if repeats else "studio.edit.repeat", count=repeats)
        self._show_context(line, issues)
        if line is None:
            self.ed_line.clear()
            return
        self.ed_line.setText(line.text)
        self.cb_tag.setCurrentIndex(max(0, self.cb_tag.findData(line_tag(line))))
        self.sp_start.setValue(line.start)
        self.sp_end.setValue(line.end)

    def _show_counts(self, issues: dict):
        block = sum(severity(v) == "block" for v in issues.values())
        warn = len(issues) - block
        parts = [f'<span style="color:{severity_color(level)}">{lang.t(key, count=n)}</span>'
                 for level, key, n in (("block", "studio.review.blocking", block), ("warn", "studio.review.count", warn)) if n]
        self.lb_review.setText(" · ".join(parts) or lang.t("studio.review.clean"))

    def _show_context(self, line, issues: dict):
        """Which verse is selected, what it is tied to, and why it is flagged."""
        if line is None:
            self.lb_context.setText(lang.t("studio.insp.none"))
            return
        lines = self.session.alignment.lines
        labels = verse_labels(lines)
        text = lang.t("studio.insp.verse", label=labels.get(line.id, ""))
        parent = self.session.find(line.ref.get("parent", "")) if line.bg else None
        if parent:
            text = lang.t("studio.insp.follows", label=labels[line.id], parent=labels[parent[1].id], text=html.escape(parent[1].text))
        else:
            children = [labels[l.id] for l in lines if l.bg and l.ref.get("parent") == line.id]
            if children:
                text += " · " + lang.t("studio.insp.backedBy", labels=", ".join(sorted(children)))
        why = reasons(issues.get(line.id))
        if why:
            text += f' · <span style="color:{severity_color(severity(issues[line.id]))}">{why}</span>'
        self.lb_context.setText(text)

    def _review_lines(self, issues: dict | None = None) -> list[str]:
        if not self.session:
            return []
        if issues is None:
            issues = self.session.review_issues()
        return [l.id for l in sorted(self.session.alignment.lines, key=lambda l: l.start) if l.id in issues]

    def _blockers(self, issues: dict) -> list[str]:
        return [i for i in self._review_lines(issues) if severity(issues[i]) == "block"]

    def _review_step(self, step: int):
        ids = self._review_lines()
        if not ids:
            return
        cur = ids.index(self.timeline.selected) if self.timeline.selected in ids else (-1 if step > 0 else 0)
        self._select(ids[(cur + step) % len(ids)], center=True)

    def _select(self, uid: str, center: bool = False):
        self.timeline.select(uid, center)
        self._refresh_inspector()

    def _picked_in_sheet(self, ids: list, primary: str):
        self.timeline.set_range(None)
        self.timeline.set_selection(ids, primary)
        found = self.session.find(primary) if (self.session and primary) else None
        if found:
            a, b = self.timeline.view
            if not a <= found[1].start < b:
                self.timeline.ensure_visible(found[1].start, center=True)
            if not self.player.is_playing:
                self._cursor = float(found[1].start)
                self.timeline.set_playhead(self._cursor)
                self._show_time(self._cursor)
        self._refresh_inspector()

    def _sheet_text(self, uid: str, text: str):
        found = self.session.find(uid) if self.session else None
        if found and text.strip() != found[1].text:
            self._report(self.session.set_text(uid, text), "lab.progress.textCorrected", uid)
        elif found:
            self._after_edit()
        self.sheet.setFocus()

    # ---- structure: insert, copy, paste, duplicate, link, repeats ----
    def _picked_ids(self) -> list[str]:
        """What copy and duplicate act on: the time range's clips or the selected ones, each main line with its backing voices."""
        if not self.session:
            return []
        rng = self.timeline.selection
        ids = ([l.id for l in self.session.alignment.lines if l.start < rng[1] and rng[0] < l.end] if rng
               else self.timeline.selected_ids)
        wanted = set(ids)
        return [l.id for l in self.session.alignment.lines if l.id in wanted or (l.bg and l.ref.get("parent") in wanted)]

    def _copy(self):
        ids = self._picked_ids()
        if ids:
            self._clipboard = self.session.copy_lines(ids)
            self._progress(lang.t("studio.edit.copied", count=len(self._clipboard)))
            self.btn_paste.setEnabled(True)

    def _added(self, errors: list[str], made: list[str], ok_key: str):
        if self._report(errors, ok_key) and made:
            self.timeline.set_range(None)
            self.timeline.set_selection(made, made[0])
            found = self.session.find(made[0])
            if found:
                self.timeline.ensure_visible(found[1].start)
            self._refresh_inspector()

    def _paste(self):
        if self.session and self._clipboard:
            self._added(*self.session.paste_lines(self._clipboard, self._position()), "studio.edit.pasted")

    def _duplicate(self):
        ids = self._picked_ids()
        if ids:
            self._added(*self.session.duplicate(ids), "studio.edit.duplicated")

    def _insert(self):
        """A new line at the playhead (or filling the time range), with its text open for typing."""
        if not self.session:
            return
        rng = self.timeline.selection
        start = rng[0] if rng else min(self._position(), self._duration() - 200)
        end = rng[1] if rng else min(self._duration(), start + NEW_LINE_MS)
        current = self._selected_line()
        errors, uid = self.session.insert_line(lang.t("studio.edit.newLine"), max(0, start), end,
                                               line_tag(current) if current else "lead")
        self._added(errors, [uid] if uid else [], "studio.edit.inserted")
        if uid:
            self.sheet.edit_text(uid)

    def _link_candidates(self, line) -> list:
        """Main lines close enough for this backing voice, nearest first."""
        def gap(m):
            return max(line.start, m.start) - min(line.end, m.end)

        near = sorted((m for m in self.session.alignment.lines if not m.bg and gap(m) <= LINK_GAP_MS), key=gap)
        return near[:6]

    def _fill_link_menu(self, menu: QMenu, line):
        labels = verse_labels(self.session.alignment.lines)
        for main in self._link_candidates(line):
            act = menu.addAction(f"{labels[main.id]}  {main.text}")
            act.setCheckable(True)
            act.setChecked(line.ref.get("parent") == main.id)
            act.triggered.connect(lambda _=False, b=line.id, m=main.id: self._report(self.session.set_parent(b, m), "studio.edit.linked", b))

    def _link_menu(self):
        line = self._selected_line()
        if line and line.bg:
            menu = QMenu(self)
            self._fill_link_menu(menu, line)
            menu.exec(self.btn_link.mapToGlobal(QPoint(0, self.btn_link.height() + 4)))

    def _repeat_source(self) -> list[str]:
        if not self.session:
            return []
        out = []
        for uid in self.timeline.selected_ids:
            found = self.session.find(uid)
            if found:
                out.append(found[1].ref.get("parent", uid) if found[1].bg else uid)
        return list(dict.fromkeys(out))

    def _apply_repeats(self):
        source = self._repeat_source()
        runs = self.session.repeat_matches(source) if source else []
        if runs:
            self._report(self.session.apply_timing(source, runs), "studio.edit.repeated")

    def _report(self, errors: list[str], ok_key: str = "", uid: str = "") -> bool:
        if errors:
            msg = errors[0]
            self._progress(lang.t("lab.progress.notApplied", error=msg))
            self.notify(msg, "error")
            if uid:
                self.timeline.flash(uid)
        elif ok_key:
            self._progress(lang.t(ok_key))
        self._after_edit()
        return not errors

    def _taught(self):
        """The first successful trim or move proves the gestures were found: the hint has done its job."""
        if self.hint.isVisible():
            self.hint.setVisible(False)
            self.settings.setValue(HINT_KEY, True)

    def _trimmed(self, uid: str, start: int, end: int):
        if self._report(self.session.trim(uid, start, end), uid=uid):
            self._taught()

    def _moved(self, uid: str, delta: int):
        if self._report(self.session.shift(uid, delta), uid=uid):
            self._taught()

    def _nudge(self, delta: int):
        if self._selected_line():
            self._report(self.session.shift(self.timeline.selected, delta), uid=self.timeline.selected)

    def _apply_times(self):
        line = self._selected_line()
        if line and (self.sp_start.value(), self.sp_end.value()) != (line.start, line.end):
            self._report(self.session.trim(line.id, self.sp_start.value(), self.sp_end.value()), uid=line.id)

    def _apply_text(self):
        line = self._selected_line()
        if line and self.ed_line.text().strip() != line.text:
            self._report(self.session.set_text(line.id, self.ed_line.text()), "lab.progress.textCorrected", line.id)

    def _retag(self, tag: str):
        line = self._selected_line()
        if line and tag in IDENTITY and tag != line_tag(line):
            role, agent = IDENTITY[tag]
            self._report(self.session.set_identity(line.id, role, agent), "lab.progress.identityUpdated", line.id)

    def _split_here(self):
        line = self._selected_line()
        if not line:
            return
        at = self._position()
        idx = min(range(1, len(line.words)), key=lambda i: abs(line.words[i].start - at), default=0)  # cut at the nearest word boundary
        self._report(self.session.split_performance(line.id, idx), "lab.progress.performanceSplit", line.id)

    def _delete(self):
        ids = self.timeline.selected_ids
        if ids:
            self._report(self.session.reject(*ids), "lab.progress.rejected")
            self._select("")

    def _accept(self):
        line = self._selected_line()
        if line:
            self._report(self.session.accept(line.id), "lab.progress.accepted")

    def _undo(self):
        if self.session and self.session.undo():
            self._history_changed()

    def _redo(self):
        if self.session and self.session.redo():
            self._history_changed()

    def _history_changed(self):
        self.sp_offset.setValue(int(self.session.alignment.global_offset.get("ms", 0)))
        if self.timeline.selected and not self.session.find(self.timeline.selected):
            self.timeline.select("")
        self._after_edit()

    def _offset_edited(self):
        if self.session and self.sp_offset.value() != int(self.session.alignment.global_offset.get("ms", 0)):
            self.session.set_offset(self.sp_offset.value())
            self._after_edit()

    def _context_menu(self, uid: str, pos):
        self._refresh_inspector()
        line = self._selected_line()
        m = QMenu(self)
        for i, tag in enumerate(TAGS):
            act = m.addAction(theme.icon(f"studio-tag-{tag}", theme.current.text, 16), f"({tag})\t{i + 1}")
            act.triggered.connect(lambda _=False, t=tag: self._retag(t))
        m.addSeparator()

        def add(key, fn, icon="", keys="", enabled=True, **params):
            act = m.addAction(lang.t(key, **params) + (f"\t{keys}" if keys else ""))
            if icon:
                act.setIcon(theme.icon(icon, theme.current.text, 16))
            act.setEnabled(enabled)
            act.triggered.connect(lambda _=False: fn())

        add("studio.edit.insert", self._insert, "studio-add", "Ins")
        add("studio.edit.copy", self._copy, "studio-copy", "Ctrl+C")
        add("studio.edit.paste", self._paste, "studio-paste", "Ctrl+V", enabled=bool(self._clipboard))
        add("studio.edit.duplicate", self._duplicate, "studio-duplicate", "Ctrl+D")
        if line is not None and line.bg:
            sub = m.addMenu(theme.icon("studio-link", theme.current.text, 16), lang.t("studio.edit.link"))
            self._fill_link_menu(sub, line)
        repeats = self.btn_repeat.isEnabled()
        add("studio.edit.repeat", self._apply_repeats, "studio-repeat-timing", enabled=repeats)
        m.addSeparator()
        add("studio.insp.split", self._split_here, "studio-split")
        add("studio.insp.realign", self._realign, "studio-realign", enabled=not self._busy_now)
        add("studio.insp.accept", self._accept, enabled=self.btn_accept.isEnabled())
        add("studio.insp.delete", self._delete)
        m.exec(pos)

    # ---- realign one clip ----
    def _realign(self):
        line = self._selected_line()
        if not line or self._busy_now:
            return
        text = self.ed_line.text().strip()
        if text and text != line.text:
            errors = self.session.set_text(line.id, text)
            if errors:
                self._progress(errors[0])
                return
            line = self.session.find(line.id)[1]
        try:
            req = self.session.realign_request(line.id)
        except ValueError as e:
            self._progress(str(e))
            return
        pipe = self.session.alignment.pipeline
        src = pipe.get("source", "mix")
        self._realign_id = line.id
        self._busy(True)
        self.runner.ask(
            "align", audio=str(self._orig_project.audio_file), ffmpeg=find_ffmpeg(), lang=self.session.alignment.language,
            separate=pipe.get("separate", src.split(":", 1)[1] if src.startswith("vocals:") else ""), karaoke=pipe.get("karaoke", ""),
            **({"stems": pipe["stems"]} if pipe.get("stems") else {}), **req,
        )

    # ---- playback ----
    def _duration(self) -> float:
        return float(self.session.alignment.duration_ms) if self.session else 0.0

    def _position(self) -> float:
        cur = self.player.current_song_ms()
        return float(cur) if cur is not None else float(self._cursor)

    def _anchor(self):
        return self._position()

    def _show_time(self, ms: float):
        self.lb_time.setText(f"{fmt_clock(ms)} / {fmt_clock(self._duration())}")

    def _back_to_edit(self):
        if self.prepare.stems() != self._stems_loaded:  # another stem file was picked while away
            self._stop()
            self._load_sources()
        self.stack.setCurrentIndex(EDIT)

    def _load_sources(self):
        """The source switcher offers the song and each stem the person brought."""
        self._stems_loaded = self.prepare.stems()
        cb = self.cb_source
        cb.blockSignals(True)
        cb.clear()
        cb.addItem(lang.t("studio.src.mix"), "mix")
        for kind, path in self._stems_loaded.items():
            if path:
                cb.addItem(lang.t(f"studio.stems.{kind}"), kind)
        cb.blockSignals(False)
        cb.setVisible(cb.count() > 1)
        # the person may have picked another file for a stem since it was decoded
        self._samples = {"mix": self._samples.get("mix")}
        self._peaks = {k: v for k, v in self._peaks.items() if k == "mix"}
        self._source = "mix"
        self._use_samples("mix")

    def _use_samples(self, kind: str, then=None):
        """Make `kind` the heard and drawn source. Decoding and the waveform peaks run on a worker: on the GUI thread they froze the app."""
        def ready(samples, peaks):
            self._samples[kind], self._peaks[kind], self._source = samples, peaks, kind
            self.player.set_samples(samples, 0.0)
            self.timeline.set_peaks(*peaks, len(samples) / local.RATE * 1000.0 if samples is not None and len(samples) else 0.0)
            if then:
                then()

        have = self._samples.get(kind)
        if have is not None and kind in self._peaks:
            ready(have, self._peaks[kind])
            return
        path = getattr(self._orig_project, "audio_file", None) if kind == "mix" else self.prepare.stems().get(kind)
        if have is None and not path:
            return

        def work():
            samples = have if have is not None else local.decode(str(path))
            return samples, compute_peaks(samples)

        run_async(work, lambda r: ready(*r), lambda e: self._progress(lang.t("lab.progress.cannotRead", error=e)))

    def _source_changed(self):
        kind = self.cb_source.currentData()
        if kind and kind != self._source:
            was = self.player.is_playing
            pos = self._position()
            self._use_samples(kind, (lambda: self._start(pos)) if was else None)

    def _start(self, from_ms: float, to_ms: float | None = None, loop: bool = False):
        if not self.session or self._samples.get(self._source) is None:
            self._use_samples(self._source, lambda: self._start(from_ms, to_ms, loop))
            return
        end = self._duration() if to_ms is None else to_ms
        self._stop_at = None if loop else end
        if not self.player.play(from_ms, (from_ms if (loop and to_ms) else 0.0, end), 0.0):
            self._progress(lang.t("lab.progress.noOutputDevice"))
            return
        self._set_playing_icon(True)
        self.timer.start()

    def _set_playing_icon(self, playing: bool):
        name = "studio-pause" if playing else "studio-play"
        self._icon_buttons = [(b, name if b is self.btn_play else i) for b, i in self._icon_buttons]
        self.btn_play.setIcon(theme.icon(name, theme.current.text, 20))

    def _stop(self):
        self.player.pause()
        self.timer.stop()
        self._set_playing_icon(False)

    def _toggle_play(self):
        if self.player.is_playing:
            self._cursor = self._position()
            self._stop()
            return
        rng = self.timeline.selection
        if rng:
            self._start(rng[0], rng[1])
        else:
            self._start(self._cursor if self._cursor < self._duration() - 50 else 0.0)

    def _play_selection_loop(self):
        rng = self.timeline.selection
        if rng:
            self._start(rng[0], rng[1], loop=True)

    def _play_clip(self, uid: str):
        found = self.session.find(uid)
        if found:
            self._select(uid)
            self._start(max(0.0, found[1].start - 300.0), min(self._duration(), found[1].end + 500.0))

    def _play_selected(self):
        if self._selected_line():
            self._play_clip(self.timeline.selected)

    def _set_loop(self, on: bool):
        self._loop = on

    def _tick(self):
        pos = self.player.current_song_ms()
        if pos is None:
            if not self.player.is_playing:
                self._stop()
            return
        self._cursor = pos
        self.timeline.set_playhead(pos)
        self.sheet.set_playing(pos)
        self._show_time(pos)
        if self._stop_at is not None and pos >= self._stop_at - 20:
            if self._loop and self.timeline.selection:
                self._start(self.timeline.selection[0], self.timeline.selection[1], loop=True)
            else:
                self._cursor = self._stop_at
                self._stop()

    def _seek(self, ms: float):
        self._cursor = max(0.0, ms)
        self.sheet.set_playing(self._cursor)
        self.timeline.set_playhead(self._cursor)
        self._show_time(self._cursor)
        if self.player.is_playing:
            self._start(self._cursor)

    def _jump(self, delta: float):
        self._seek(max(0.0, min(self._duration(), self._position() + delta)))

    def _to_start(self):
        self._seek(0.0)
        self.timeline.ensure_visible(0.0, center=False)

    # ---- output ----
    def _preview(self):
        try:
            lyrics = self.session.preview_lyrics()
        except A.AlignmentError as e:
            self._progress(lang.t("lab.progress.previewInvalid", error=e))
            return
        lyrics.provider_tag, lyrics.manual_override = "manual", True
        self._stop()
        self.editor.set_project(dataclasses.replace(self._orig_project, lyrics=lyrics, audio_offset_ms=0.0,
                                                    cinematic=self.editor._cinematic_for(self._orig_project, lyrics)))
        self._seen = self.editor.project
        self.notify(lang.t("lab.notify.previewLoaded"), "info")

    def _back(self):
        self.editor.set_project(self._orig_project)
        self._seen = self.editor.project
        self.notify(lang.t("lab.notify.originalRestored"), "info")

    def _approve(self):
        src = getattr(self._orig_project, "source", None)
        if self._export_path is None:  # the first export asks where; the next ones reuse the answer
            folder = Path(src).parent if src else app_data() / "letras"
            name = safe_filename(Path(src).stem if src else self._orig_project.title or "", "letra") + ".aligned.ttml"
            path, _ = QFileDialog.getSaveFileName(self, lang.t("studio.exportDlg.title"), str(folder / name), lang.t("studio.exportDlg.filter"))
            if not path:
                return
            self._export_path = Path(path)
        folder, name = self._export_path.parent, self._export_path.name
        try:
            ttml, _js = self.session.export(folder, name)
        except A.AlignmentError as e:
            self._progress(lang.t("lab.progress.notExported", error=e))
            return
        except OSError:
            folder = app_data() / "letras"
            ttml, _js = self.session.export(folder, name)
            self.notify(lang.t("studio.exportDlg.fallback", folder=folder), "info")
        self.notify(lang.t("lab.notify.exported", name=ttml.name), "ok", (lang.t("lab.notify.openFolder"), lambda: reveal_in_folder(str(ttml))))

    def _open_json(self):
        path, _ = QFileDialog.getOpenFileName(self, lang.t("lab.dialog.openTitle"), "", lang.t("lab.dialog.openFilter"))
        if path and self._confirm_discard():
            self.load_alignment(path)

    def load_alignment(self, path):
        try:
            al = A.load(path)
        except (A.AlignmentError, OSError, ValueError) as e:
            self._progress(lang.t("lab.progress.cannotOpenAlignment", error=e))
            return
        original = None
        hint = al.source_lyrics.get("path_hint")
        if al.source_lyrics.get("kind") == "ttml" and hint and is_local_path(hint) and Path(hint).exists():
            data = Path(hint).read_bytes()
            if hashlib.sha256(data).hexdigest() == al.source_lyrics.get("sha256"):
                original = data
            else:
                self._progress(lang.t("lab.progress.sourceChanged"))
        self.mode, self._original = ("ttml" if original else "text"), original
        self.session = Session(al, original)
        self._populate()

    def shutdown(self):
        self._write_autosave()
        self._stop()
        self.runner.close()
        self.player.stop()
