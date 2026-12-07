"""Background, song and output tabs for the Editor."""
from PySide6.QtWidgets import QComboBox, QFormLayout, QLabel, QLineEdit, QVBoxLayout, QWidget

from marea.render.scene import Style
from marea.ui import lang, theme
from marea.ui.editor.background_tab import BackgroundController
from marea.ui.editor.style_tab import form_row, section
from marea.ui.widgets import ToggleSwitch, make_button, scrollable


def _scroll(body: QWidget) -> QWidget:
    area = scrollable(body)
    area.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
    return area


def _form(w: QWidget) -> QFormLayout:
    form = QFormLayout(w)
    form.setContentsMargins(0, theme.SPACE[3], 0, 0)
    form.setVerticalSpacing(theme.SPACE[2])
    return form


def build_background_tab(editor) -> QWidget:
    """The clip's background and, below it, the cinematic video that plays over it."""
    w = QWidget()
    form = _form(w)
    editor._bgctl = BackgroundController(editor)
    editor._bgctl.build(form)
    form.addRow(editor._cinematic.build_section())
    return _scroll(w)


def build_song_tab(editor, audio: QWidget) -> QWidget:
    w = QWidget()
    form = _form(w)
    form.addRow(section("editor.section.info", first=True))
    editor.ed_title, editor.ed_artist, editor.ed_album = QLineEdit(), QLineEdit(), QLineEdit()
    editor.ed_title.textChanged.connect(editor._meta_changed)
    editor.ed_artist.textChanged.connect(editor._meta_changed)
    editor.ed_album.textChanged.connect(editor._meta_changed)
    btn = make_button("", "Ghost", editor._choose_cover)
    lang.bind(btn, "editor.meta.chooseImage")
    btn_match = make_button("", "Ghost", editor._match_metadata_dialog)
    lang.bind(btn_match, "editor.meta.matchInfo")
    editor.btn_match_meta = btn_match
    for key, field in (
        ("editor.meta.title", editor.ed_title),
        ("editor.meta.artist", editor.ed_artist),
        ("editor.meta.album", editor.ed_album),
        ("editor.meta.cover", btn),
    ):
        form_row(form, key, field)
    form.addRow(btn_match)
    editor.cb_credit = ToggleSwitch()
    lang.bind(editor.cb_credit, "style.credit")
    editor.cb_credit.setChecked(True)
    lang.bind(editor.cb_credit, "style.creditTip", "setToolTip")
    editor.cb_credit.toggled.connect(editor._credit_toggled)
    form.addRow(editor.cb_credit)
    form.addRow(section("editor.section.audio"))
    form.addRow(audio)
    return _scroll(w)


def build_output_tab(editor, hooks: QWidget) -> QWidget:
    """What goes out with the video: the watermark and the short-clip suggestions."""
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, theme.SPACE[3], 0, 0)
    lay.setSpacing(theme.SPACE[2])
    lay.addWidget(section("editor.section.watermark", first=True))
    form = QFormLayout()
    form.setVerticalSpacing(theme.SPACE[2])
    s = editor.settings
    editor.ed_wm = QLineEdit(s.value("watermark/text", Style.wm_text))
    lang.bind(editor.ed_wm, "editor.watermark.placeholder", "setPlaceholderText")
    editor.cmb_wm_side = QComboBox()
    lang.bind_items(editor.cmb_wm_side, [("editor.watermark.left", "left"), ("editor.watermark.right", "right")])
    editor.cmb_wm_side.setCurrentIndex(max(0, editor.cmb_wm_side.findData(s.value("watermark/side", Style.wm_side))))
    form_row(form, "editor.watermark.text", editor.ed_wm)
    form_row(form, "editor.watermark.position", editor.cmb_wm_side)
    editor.cb_wm_glyph = ToggleSwitch()
    lang.bind(editor.cb_wm_glyph, "editor.watermark.glyph")
    editor.cb_wm_glyph.setChecked(s.value("watermark/glyph", False, type=bool))
    form.addRow(editor.cb_wm_glyph)
    editor.cb_alpha_wm = ToggleSwitch()
    lang.bind(editor.cb_alpha_wm, "exportBar.alphaWatermark")
    editor.cb_alpha_wm.setChecked(s.value("export/alpha_watermark", True, type=bool))
    editor.cb_alpha_wm.toggled.connect(lambda v: (s.setValue("export/alpha_watermark", v), editor.refresh_loop()))
    form.addRow(editor.cb_alpha_wm)
    lay.addLayout(form)
    hint = QLabel()
    lang.bind(hint, "editor.watermark.hint")
    hint.setObjectName("Caption")
    hint.setWordWrap(True)
    lay.addWidget(hint)
    lay.addWidget(section("editor.section.hooks"))
    lay.addWidget(hooks, 1)
    editor.ed_wm.textChanged.connect(editor._wm_changed)
    editor.cmb_wm_side.currentIndexChanged.connect(editor._wm_changed)
    editor.cb_wm_glyph.toggled.connect(editor._wm_changed)
    editor._apply_wm()
    return _scroll(w)
