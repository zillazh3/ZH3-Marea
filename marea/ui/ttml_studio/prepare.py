"""The Studio's first step: where the audio and the optional separated vocals come from, and the lyrics with their line tags."""
from pathlib import Path

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QSyntaxHighlighter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from marea.lab.align_job import TAGS
from marea.ui import lang, theme
from marea.ui.ttml_studio.lyric_editor import LEADING_TAG as _LEADING_TAG, LyricEditor
from marea.ui.ttml_studio.timeline import lane_color
from marea.ui.widgets import ToggleSwitch, make_button

LANGS = [("Español", "es"), ("English", "en")]  # native names: never translated


class TagHighlighter(QSyntaxHighlighter):
    """Colors a leading (tag) with its lane color so the lyric text reads as a column of tagged lines."""

    def highlightBlock(self, text: str):
        m = _LEADING_TAG.match(text)
        if m:
            fmt = QTextCharFormat()
            fmt.setForeground(theme.qc(lane_color(m.group(2).lower())))
            fmt.setFontWeight(600)
            self.setFormat(len(m.group(1)), len(m.group(0)) - len(m.group(1)), fmt)


class HelpPopover(QFrame):
    """The "?" explanation: a small popup, translated, that never steals the lyrics' focus."""

    def __init__(self, key: str = "studio.help.body", parent=None):
        super().__init__(parent, Qt.Popup)
        self.setObjectName("Card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(theme.SPACE[4], theme.SPACE[3], theme.SPACE[4], theme.SPACE[3])
        self.body = QLabel()
        self.body.setObjectName("Body")
        self.body.setWordWrap(True)
        self.body.setTextFormat(Qt.RichText)
        self.body.setMaximumWidth(420)
        lang.bind(self.body, key)
        lay.addWidget(self.body)


class PrepareView(QWidget):
    transcribe_requested = Signal()
    sync_requested = Signal()
    open_requested = Signal()
    cancel_requested = Signal()
    audio_requested = Signal()
    settings_requested = Signal()
    options_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._files = {"lead": "", "backing": "", "vocals": ""}
        self._icon_buttons: list[tuple[QPushButton, str]] = []
        self._tag_chips: list[tuple[QPushButton, str]] = []
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(theme.SPACE[4])
        root.addWidget(self._sources_card(), 5)
        root.addWidget(self._lyrics_card(), 7)
        self.highlighter = TagHighlighter(self.ed_text.document())
        theme.signals.changed.connect(self._theme_changed)
        self._mode_changed()

    # ---- building ----
    def _icon_btn(self, icon: str, tip_key: str, handler, kind: str = "IconBtn") -> QPushButton:
        b = make_button("", kind, handler)
        b.setFixedSize(32, 32)
        lang.bind(b, tip_key, "setToolTip")
        lang.bind(b, tip_key, "setAccessibleName")
        self._icon_buttons.append((b, icon))
        b.setIcon(theme.icon(icon, theme.current.text_muted, 20))
        return b

    def _theme_changed(self):
        for b, icon in self._icon_buttons:
            b.setIcon(theme.icon(icon, theme.current.text_muted, 20))
        for b, tag in self._tag_chips:
            b.setIcon(theme.icon(f"studio-tag-{tag}", lane_color(tag), 16))
        self.highlighter.rehighlight()

    def _heading(self, key: str) -> QLabel:
        h = QLabel()
        h.setObjectName("H2")
        lang.bind(h, key)
        return h

    def _row(self, label_key: str, widget: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        lb = QLabel()
        lb.setObjectName("Body")
        lang.bind(lb, label_key)
        row.addWidget(lb)
        row.addStretch()
        row.addWidget(widget)
        return row

    def _sources_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(theme.SPACE[5], theme.SPACE[4], theme.SPACE[5], theme.SPACE[4])
        cl.setSpacing(theme.SPACE[3])
        cl.addWidget(self._heading("studio.sources.title"))

        row = QHBoxLayout()
        song = QLabel()
        song.setObjectName("Body")
        lang.bind(song, "studio.sources.song")
        self.lb_audio = QLabel()
        self.lb_audio.setObjectName("Muted")
        self.lb_audio.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.btn_audio = make_button("", "Ghost", self.audio_requested.emit)
        lang.bind(self.btn_audio, "studio.sources.chooseSong")
        row.addWidget(song)
        row.addWidget(self.lb_audio, 1)
        row.addWidget(self.btn_audio)
        cl.addLayout(row)

        self.cb_mode = QComboBox()
        lang.bind_items(self.cb_mode, [("studio.sep.none", "none"), ("studio.sep.vocals", "sep"), ("studio.sep.layers", "layers"),
                                       ("studio.sep.split", "split"), ("studio.sep.allVocals", "vocals")])
        self.cb_mode.currentIndexChanged.connect(self._mode_changed)
        lang.bind(self.cb_mode, "studio.sep.label", "setAccessibleName")
        cl.addLayout(self._row("studio.sep.label", self.cb_mode))
        self.lb_stems_hint = QLabel()
        self.lb_stems_hint.setObjectName("Caption")
        self.lb_stems_hint.setWordWrap(True)
        cl.addWidget(self.lb_stems_hint)

        self._pickers: dict[str, tuple[QWidget, QLabel]] = {}
        for kind in ("lead", "backing", "vocals"):
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            name = QLabel()
            name.setObjectName("Body")
            lang.bind(name, f"studio.stems.{kind}")
            path = QLabel()
            path.setObjectName("Muted")
            path.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            btn = self._icon_btn("studio-stem", f"studio.stems.pick.{kind}", lambda _=False, k=kind: self._pick(k))
            hl.addWidget(name)
            hl.addWidget(path, 1)
            hl.addWidget(btn)
            self._pickers[kind] = (holder, path)
            cl.addWidget(holder)
            self._show_path(kind)
        self.cb_layers = ToggleSwitch()  # only for an all-vocals file: split it into lead and backing as well
        lang.bind(self.cb_layers, "studio.sep.alsoSplit")
        self.cb_layers.toggled.connect(lambda _: self.options_changed.emit())
        cl.addWidget(self.cb_layers)

        self.cb_lang = QComboBox()
        self.cb_lang.addItem("", "")
        lang.bind_fn(self.cb_lang, "detectItem", lambda: self.cb_lang.setItemText(0, lang.t("lab.prepare.langDetect")))
        for name, code in LANGS:
            self.cb_lang.addItem(name, code)
        cl.addLayout(self._row("lab.prepare.language", self.cb_lang))

        self.lb_status = QLabel()
        self.lb_status.setObjectName("Muted")
        self.lb_status.setWordWrap(True)
        self.lb_status.setTextFormat(Qt.PlainText)
        self.lb_status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        cl.addWidget(self.lb_status)
        self.btn_settings = make_button("", "Ghost", self.settings_requested.emit)
        lang.bind(self.btn_settings, "studio.sources.openSettings")
        cl.addWidget(self.btn_settings, 0, Qt.AlignLeft)
        cl.addStretch(1)
        return card

    def _lyrics_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(theme.SPACE[5], theme.SPACE[4], theme.SPACE[5], theme.SPACE[4])
        cl.setSpacing(theme.SPACE[3])
        head = QHBoxLayout()
        head.addWidget(self._heading("studio.lyrics.title"))
        head.addStretch()
        self.help = HelpPopover(parent=self)
        self.btn_help = self._icon_btn("studio-help", "studio.help.tip", self._show_help)
        head.addWidget(self.btn_help)
        cl.addLayout(head)

        self.lb_mode = QLabel()
        self.lb_mode.setObjectName("Muted")
        self.lb_mode.setWordWrap(True)
        cl.addWidget(self.lb_mode)
        self.lb_count = QLabel()
        self.lb_count.setObjectName("Caption")
        cl.addWidget(self.lb_count)

        self.chips = QWidget()
        chips = QHBoxLayout(self.chips)
        chips.setContentsMargins(0, 0, 0, 0)
        chips.setSpacing(theme.SPACE[2])
        for tag in TAGS:
            b = make_button(f"({tag})", "Chip", lambda _=False, t=tag: self.insert_tag(t))  # tags are English everywhere on purpose
            lang.bind(b, f"studio.tag.{tag}", "setToolTip")
            b.setIcon(theme.icon(f"studio-tag-{tag}", lane_color(tag), 16))
            self._tag_chips.append((b, tag))
            chips.addWidget(b)
        chips.addStretch()
        cl.addWidget(self.chips)

        self.ed_text = LyricEditor()
        self.ed_text.tag_requested.connect(self.insert_tag)
        lang.bind(self.ed_text, "studio.lyrics.placeholder", "setPlaceholderText")
        self.ed_text.setMinimumHeight(220)
        self.ed_text.setAccessibleName(lang.t("studio.lyrics.title"))
        cl.addWidget(self.ed_text, 1)

        row = QHBoxLayout()
        self.btn_open = make_button("", "Ghost", self.open_requested.emit)
        lang.bind(self.btn_open, "lab.prepare.openSaved")
        self.btn_asr = make_button("", "Ghost", self.transcribe_requested.emit)
        lang.bind(self.btn_asr, "lab.prepare.transcribe")
        self.btn_cancel = make_button("", "Ghost", self.cancel_requested.emit)
        lang.bind(self.btn_cancel, "lab.common.cancel")
        self.btn_cancel.setVisible(False)
        self.btn_sync = make_button("", "Primary", self.sync_requested.emit)
        lang.bind(self.btn_sync, "lab.prepare.align")
        row.addWidget(self.btn_open)
        row.addStretch()
        for w in (self.btn_asr, self.btn_cancel, self.btn_sync):
            row.addWidget(w)
        cl.addLayout(row)
        return card

    # ---- state ----
    @property
    def mode(self) -> str:
        return self.cb_mode.currentData() or "none"

    @property
    def stems_mode(self) -> str:
        """"split" (lead + backing files), "vocals" (one all-vocals file) or "" (the person has no stems)."""
        return self.mode if self.mode in ("split", "vocals") else ""

    def want_sep(self) -> bool:
        return self.mode == "sep"

    def want_layers(self) -> bool:
        return self.mode == "layers" or (self.mode == "vocals" and self.cb_layers.isChecked())

    def set_mode(self, mode: str):
        self.cb_mode.setCurrentIndex(max(0, self.cb_mode.findData(mode)))

    def stems(self) -> dict:
        """The user's separated files for the chosen mode, as the sidecar expects them ({} when none)."""
        kinds = {"split": ("lead", "backing"), "vocals": ("vocals",)}.get(self.stems_mode, ())
        return {k: self._files[k] for k in kinds}

    def stems_complete(self) -> bool:
        return self.stems_mode == "" or all(self.stems().values())

    def lang_code(self) -> str:
        return self.cb_lang.currentData() or ""

    def set_lang(self, code: str):
        self.cb_lang.setCurrentIndex(max(0, self.cb_lang.findData(code)))

    def set_text_mode(self, text_mode: bool, summary: str = ""):
        """Text mode edits the lyrics. A TTML project shows its own lines read-only, tagged, so the person can see what gets aligned."""
        for w in (self.chips, self.btn_asr, self.btn_help):
            w.setVisible(text_mode)
        self.ed_text.setReadOnly(not text_mode)
        self.lb_count.setVisible(not text_mode)
        if not text_mode:
            self.ed_text.setPlainText(summary)
            rows = [l.lower() for l in summary.splitlines()]
            lang.bind(self.lb_count, "studio.lyrics.count", lines=len(rows),
                      **{tag: sum(r.startswith(f"({tag})") for r in rows) for tag in ("backing", "feat", "harmony")})
        lang.bind(self.lb_mode, "lab.prepare.modeText" if text_mode else "lab.prepare.modeTtml")

    def set_busy(self, on: bool):
        for b in (self.btn_sync, self.btn_asr, self.btn_open, self.btn_audio):
            b.setEnabled(not on)
        self.cb_mode.setEnabled(not on)
        self.btn_cancel.setVisible(on)

    def set_status(self, text: str):
        self.lb_status.setText(text)
        self.btn_settings.setVisible(bool(text))

    def set_audio_label(self, name: str | None):
        if name:
            lang.bind(self.lb_audio, "lab.audio.file", name=name)
        else:
            lang.bind(self.lb_audio, "lab.audio.none")

    def _mode_changed(self):
        mode = self.mode
        for kind, (holder, _) in self._pickers.items():
            holder.setVisible(kind == "vocals" if mode == "vocals" else mode == "split" and kind != "vocals")
        self.cb_layers.setVisible(mode == "vocals")
        if mode == "none":
            lang.unbind(self.lb_stems_hint)
            self.lb_stems_hint.setText("")
        else:
            lang.bind(self.lb_stems_hint, f"studio.sep.hint.{mode}")
        self.lb_stems_hint.setVisible(mode != "none")
        self.options_changed.emit()

    def _show_path(self, kind: str):
        path = self._files[kind]
        label = self._pickers[kind][1]
        if path:
            label.setText(Path(path).name)
            label.setToolTip(path)
        else:
            lang.bind(label, "studio.stems.noFile")
            label.setToolTip("")

    def _pick(self, kind: str):
        path, _ = QFileDialog.getOpenFileName(self, lang.t(f"studio.stems.pick.{kind}"), "", lang.t("lab.audio.chooseFilter"))
        if path:
            self.set_file(kind, path)

    def set_file(self, kind: str, path: str):
        self._files[kind] = path
        if path:
            lang.unbind(self._pickers[kind][1])
        self._show_path(kind)
        self.options_changed.emit()

    # ---- lyrics text ----
    def insert_tag(self, tag: str):
        """Put (tag) at the start of every line the cursor touches, replacing the tag it already had."""
        cur = self.ed_text.textCursor()
        doc = self.ed_text.document()
        first, last = doc.findBlock(cur.selectionStart()).blockNumber(), doc.findBlock(cur.selectionEnd()).blockNumber()
        cur.beginEditBlock()
        for n in range(first, last + 1):
            block = doc.findBlockByNumber(n)
            if not block.text().strip():
                continue
            c = QTextCursor(block)
            c.movePosition(QTextCursor.StartOfBlock)
            c.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            c.insertText(f"({tag}) " + _LEADING_TAG.sub("", block.text()).lstrip())
        cur.endEditBlock()
        self.ed_text.setFocus()

    def _show_help(self):
        self.help.adjustSize()
        self.help.move(self.btn_help.mapToGlobal(QPoint(self.btn_help.width() - self.help.width(), self.btn_help.height() + 4)))
        self.help.show()
