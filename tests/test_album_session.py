"""The Album page's looks and watermark, and editing one album song in the Editor without touching the user's own settings."""
import pytest
from PySide6.QtCore import QItemSelectionModel, QSettings, Qt
from PySide6.QtWidgets import QStyleOptionViewItem

from marea.model.background import BackgroundConfig
from marea.presets.look import TrackLook
from marea.project import project_to_dict, save_project
from marea.ui.album.session import SessionSettings
from marea.ui.album.table import CINEMATIC, STYLE
from tests.test_album_scene import make_album


@pytest.fixture
def win(make_window, qapp):
    w = make_window()
    w.show()
    w.page_album.set_album(make_album([8000, 8000, 8000]))
    w._goto_page(w.page_album)
    qapp.processEvents()
    return w


def select(page, *rows):
    sm = page.table.selectionModel()
    sm.clearSelection()
    for row in rows:
        sm.select(page.model.index(row, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
    sm.setCurrentIndex(page.model.index(rows[0], 0), QItemSelectionModel.NoUpdate)


def modes(page):
    return [page.album.look_for(i).mode for i in range(len(page.album.tracks))]


def settings_dump(settings) -> dict:
    return {k: str(settings.value(k)) for k in settings.allKeys() if k.split("/")[0] in ("chroma", "pliegue", "watermark", "wordfx")}


# ---------------- the page ----------------
def test_a_new_album_takes_the_editors_style_and_watermark(make_window, qapp, monkeypatch):
    first = make_window("seed.ini")
    s = first.settings
    page = first.page_album
    assert page.album.look.mode == "standard" and page.album.watermark.on
    s.setValue("chroma/mode", "pliegue")
    s.setValue("watermark/text", "mine")
    s.setValue("watermark/side", "right")
    monkeypatch.setattr(page, "_enqueue_lookup", lambda at: None)
    page._probed(([make_album([8000]).tracks[0].info], []), None)  # re-seeded when the first songs arrive
    assert (page.album.look.mode, page.album.watermark.text, page.album.watermark.side) == ("pliegue", "mine", "right")
    assert page.cmb_style.currentData() == "pliegue" and page.ed_wm.text() == "mine"
    s.setValue("watermark/text", "")
    other = make_window("seed.ini").page_album
    assert not other.album.watermark.on and not other.cb_wm.isChecked() and not other.ed_wm.isEnabled()


def test_choices_made_on_the_page_are_not_overwritten_by_the_seed(win, monkeypatch):
    page = win.page_album
    page.set_album(type(page.album)())
    page.cmb_style.setCurrentIndex(page.cmb_style.findData("chroma"))
    monkeypatch.setattr(page, "_enqueue_lookup", lambda at: None)
    page._probed(([make_album([8000]).tracks[0].info], []), None)
    assert page.album.look.mode == "chroma"


def test_the_default_style_reaches_only_the_songs_without_their_own(win):
    page = win.page_album
    page.album.tracks[1].look = TrackLook("pliegue")
    page.cmb_style.setCurrentIndex(page.cmb_style.findData("chroma"))
    assert modes(page) == ["chroma", "pliegue", "chroma"]
    shown = [page.model.index(i, STYLE).data() for i in range(3)]
    assert shown[0] == shown[2] != shown[1] and "Chroma" in shown[0] and "Pliegue" in shown[1]


def test_the_look_menu_works_on_several_songs(win):
    page = win.page_album
    select(page, 0, 1)
    assert page.btn_look.isEnabled() and not page.tool_buttons["edit"].isEnabled()
    assert not page.tool_buttons["remove"].isEnabled() and page.current_track() is None
    page.look_actions["chroma"].trigger()
    assert modes(page) == ["chroma", "chroma", "standard"] and page.album.tracks[0].look is not page.album.tracks[1].look
    page.album.tracks[0].look.chroma.animation = 0.1
    page.album.tracks[0].chorus = (1,)
    select(page, 0, 2)
    page.look_actions["copySelected"].trigger()
    assert page.album.tracks[2].look.chroma.animation == 0.1 and page.album.tracks[2].chorus is None
    assert page.album.tracks[2].look is not page.album.tracks[0].look and page.album.tracks[1].look.chroma.animation == 0.65
    select(page, 0)
    page.look_actions["useDefault"].trigger()
    assert page.album.look.mode == "chroma" and page.album.look.chroma.animation == 0.1 and page.album.tracks[0].look is None
    assert page.cmb_style.currentData() == "chroma"
    page.look_actions["copyAll"].trigger()
    assert [t.look.chroma.animation for t in page.album.tracks[1:]] == [0.1, 0.1]
    select(page, 0, 1, 2)
    page.look_actions["reset"].trigger()
    assert [t.look for t in page.album.tracks] == [None, None, None]


def test_the_style_cell_edits_the_whole_selection(win):
    page = win.page_album
    select(page, 0, 2)
    delegate, index = page.table.itemDelegate(), page.model.index(2, STYLE)
    combo = delegate.createEditor(page.table.viewport(), QStyleOptionViewItem(), index)
    delegate.setEditorData(combo, index)
    assert combo.currentData() == ""
    combo.setCurrentIndex(combo.findData("pliegue"))
    delegate.setModelData(combo, page.model, index)
    assert modes(page) == ["pliegue", "standard", "pliegue"]


def test_full_frame_songs_keep_but_cannot_change_cinematic(win):
    page, m = win.page_album, win.page_album.model
    page.album.tracks[0].clip.cinematic.enabled = True
    m.set_style([0], "chroma")
    index = m.index(0, CINEMATIC)
    assert not m.flags(index) & Qt.ItemIsUserCheckable and index.data(Qt.ToolTipRole)
    assert not m.setData(index, Qt.Unchecked, Qt.CheckStateRole) and page.album.tracks[0].clip.cinematic.enabled
    m.set_style([0], "standard")
    assert m.flags(index) & Qt.ItemIsUserCheckable


def test_the_watermark_controls_write_the_album(win):
    page = win.page_album
    page.ed_wm.setText("album mark")
    page.ed_wm.textEdited.emit("album mark")
    page.cmb_wm_side.setCurrentIndex(page.cmb_wm_side.findData("right"))
    page.cb_wm_glyph.setChecked(True)
    page.sl_wm_alpha.slider.setValue(75)
    wm = page.album.watermark
    assert (wm.on, wm.text, wm.side, wm.glyph, wm.alpha) == (True, "album mark", "right", True, 0.75)
    page.cb_wm.setChecked(False)
    assert not page.album.watermark.on and not page.sl_wm_alpha.isEnabled()
    assert win.settings.value("watermark/text") is None  # the album's, never the user's own


def test_a_transparent_background_is_warned_about(win):
    page = win.page_album
    page.album.tracks[1].clip.background = BackgroundConfig("transparent")
    page._on_edited()
    assert "Song 2" in page.warnings.text()


# ---------------- the Editor session ----------------
def test_session_settings_keep_look_keys_in_memory(tmp_path):
    real = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    real.setValue("chroma/animation", 20)
    over = SessionSettings(real)
    assert over.value("chroma/animation", 65, type=int) == 20  # reads fall through
    over.setValue("chroma/animation", 80)
    over.setValue("pliegue/pen", False)
    over.setValue("export/preset", "wide")
    over.remove("chroma/atmosphere")
    assert over.value("chroma/animation", 65, type=int) == 80 and over.value("pliegue/pen", True, type=bool) is False
    assert over.value("chroma/atmosphere", "{}") == "{}"
    assert real.value("chroma/animation", 0, type=int) == 20 and real.value("pliegue/pen") is None
    assert real.value("export/preset") == "wide"  # everything else is the real settings
    assert over.allKeys() == real.allKeys()


def test_the_look_made_in_the_editor_returns_to_the_album_and_back_again(win, qapp):
    page, editor = win.page_album, win.editor
    track = page.album.tracks[0]
    before = settings_dump(win.settings)
    win.edit_album_track(track)
    qapp.processEvents()
    assert editor.project is track.clip and not editor.album_bar.isHidden() and not editor.ed_wm.isEnabled()
    assert editor.ed_wm.text() == page.album.watermark.text
    editor.set_lyrics_mode("chroma")
    editor.set_chroma_color("background", (1, 2, 3))
    editor.settings.setValue("chroma/animation", 20)
    editor.cb_credit.setChecked(False)
    assert not editor.cmb_bgsrc.isEnabled() and editor.cmb_bgsrc.toolTip()
    editor.btn_album_back.click()
    qapp.processEvents()
    assert win.pages.currentWidget() is page and editor.project is None and editor.album_bar.isHidden()
    look = track.look
    assert (look.mode, look.colors.background, look.chroma.animation, look.style.credit) == ("chroma", (1, 2, 3), 0.2, False)
    assert settings_dump(win.settings) == before and editor.settings is win.settings and win.settings_body.settings is win.settings
    assert editor.ed_wm.isEnabled() and editor.cmb_bgsrc.isEnabled() and editor.lyrics_mode() == "standard"
    assert editor.cb_credit.isChecked()

    win.edit_album_track(track)
    qapp.processEvents()
    assert (editor.lyrics_mode(), editor.chroma_colors.background, editor.cb_credit.isChecked()) == ("chroma", (1, 2, 3), False)
    assert win.settings_body._chroma_spins["animation"][0].value() == 20
    win._goto_page(page)
    assert track.look.to_dict() == look.to_dict()


def test_only_looking_at_a_song_changes_nothing(win, qapp):
    page = win.page_album
    track = page.album.tracks[0]
    track.clip.cinematic.enabled = True
    track.clip.cinematic.moments.intensity = 0.9
    before = project_to_dict(track.clip)
    win.edit_album_track(track)
    qapp.processEvents()
    win._goto_page(page)
    assert track.look is None and track.chorus is None and track.glitch_spans == ()
    assert project_to_dict(track.clip) == before


def test_pliegue_knobs_and_chorus_stay_with_the_song(win, qapp):
    page, editor = win.page_album, win.editor
    track = page.album.tracks[1]
    win.edit_album_track(track)
    editor.set_lyrics_mode("pliegue")
    editor._pliegue.sliders["pl_folds"].setValue(2)
    editor._pliegue.flush_pending()
    editor._pliegue.chorus = (0, 1)
    win._goto_page(page)
    assert (track.look.mode, track.look.fx.pl_folds, track.chorus) == ("pliegue", 2.0, (0, 1))
    assert win.settings.value("pliegue/folds") is None and editor._pliegue.chorus is None
    other = page.album.tracks[2]
    win.edit_album_track(other)
    assert editor.lyrics_mode() == "standard" and editor._pliegue.chorus is None
    assert editor._pliegue.values()["pl_folds"] == 3.0
    win._goto_page(page)
    assert other.look is None


def test_the_song_that_was_open_comes_back(win, qapp):
    editor, page = win.editor, win.page_album
    win.load_demo()
    qapp.processEvents()
    demo = editor.project
    editor.cb_bloom.setChecked(False)
    editor.set_lyrics_mode("chroma")
    keys = ("style", "params", "first", "last", "preset")
    state = {k: editor.editor_state()[k] for k in keys}
    before = settings_dump(win.settings)
    win.edit_album_track(page.album.tracks[0])
    qapp.processEvents()
    assert editor.lyrics_mode() == "standard" and editor.cb_bloom.isChecked()
    win._goto_page(page)
    qapp.processEvents()
    assert editor.project is demo and {k: editor.editor_state()[k] for k in keys} == state
    assert editor.lyrics_mode() == "chroma" and settings_dump(win.settings) == before


def test_opening_anything_else_ends_the_session_first(win, qapp, tmp_path):
    editor, page = win.editor, win.page_album
    first, second = page.album.tracks[0], page.album.tracks[1]
    win.edit_album_track(first)
    editor.set_lyrics_mode("chroma")
    win.edit_album_track(second)  # editing another song commits the previous one
    assert first.look.mode == "chroma" and editor.project is second.clip and editor.lyrics_mode() == "standard"
    editor.set_lyrics_mode("pliegue")
    win.load_demo()
    qapp.processEvents()
    assert second.look.mode == "pliegue" and win._album_session is None and editor.album_bar.isHidden()
    assert editor.settings is win.settings and editor.project is not second.clip

    path = save_project(editor.project, tmp_path / "p.marea.json", editor_state=editor.editor_state())
    win.edit_album_track(first)
    assert editor.open_project_path(path) and win._album_session is None and editor.project is not first.clip
