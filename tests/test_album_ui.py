"""Album page: adding songs, lyrics status, fixing a match, reordering, cinematic toggle, exports, project file, navigation."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QModelIndex, QMimeData, QSettings, Qt, QUrl
from PySide6.QtWidgets import QFileDialog, QInputDialog, QStyle

from marea.album.model import AlbumTrack
from marea.demo_song import exact_lyrics
from marea.model.lyrics import Line, Lyrics, Syllable
from marea.project import ClipProject, demo_project
from marea.providers.errors import ProviderError
from marea.providers.track import Track
from marea.ui.album import AlbumPage
from marea.ui.album import page as page_mod
from marea.ui.album.table import CINEMATIC, LYRICS, TITLE
from tests.test_album_audio import noise, write_source
from tests.test_spotify_ui import until as _until



def until(pred, ms=20000):
    return _until(pred, ms)  # a real event loop: QTest.qWait starves the worker threads that spawn ffmpeg


SPOTIFY = "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC"


class FakeServices:
    """Catalog + lyrics stand-in: a song titled `Falta` has no lyrics, `Linea` has line-synced ones, `Boom` raises."""

    def __init__(self):
        self.searches, self.links, self.fetched = [], [], []

    def resolve_metadata(self, query="", *, title="", artist="", duration_ms=None):
        self.searches.append((title, artist))
        if title == "Boom":
            raise ProviderError("catalog down")
        return [SimpleNamespace(track=Track("a" * 22, title, [artist or "Someone"], "Catalog Album", duration_ms or 1000, None))], title == "Dudosa"

    def search_tracks(self, query):
        self.links.append(query)
        return [Track("b" * 22, "From link", ["Link Artist"], "Linked", 1000, None)], "spotify"

    def fetch_lyrics_for_track(self, track, *, provider="auto"):
        self.fetched.append(track.title)
        if track.title == "Falta":
            return None
        if track.title == "Linea":
            return Lyrics([Line(1000, 3000, syllables=[Syllable("hola", 1000, 3000)], approx=True)])
        return exact_lyrics()

    def cover_bytes(self, url):
        raise ProviderError("no cover")


@pytest.fixture
def env(qapp, tmp_path):
    services, toasts, edits = FakeServices(), [], []
    page = AlbumPage(services, QSettings(str(tmp_path / "a.ini"), QSettings.IniFormat), lambda text, kind="info", action=None: toasts.append((kind, text)),
                     edits.append)
    page.resize(1000, 700)
    page.show()
    return SimpleNamespace(page=page, services=services, toasts=toasts, edits=edits, tmp=tmp_path)


def song(tmp, name, title, *, track=None, n=30000, artist="Artist", album="Re"):
    tags = {"title": title, "artist": artist, "album": album, **({"track": str(track)} if track else {})}
    return str(write_source(tmp / name, noise(n), tags=tags))


def titles(page):
    return [t.title for t in page.album.tracks]


def add(env, *files):
    env.page.add_files(list(files))
    assert until(lambda: len(env.page.album.tracks) >= len(files) and not env.page._queue and not env.page._looking_up)


def test_songs_keep_the_given_order_get_tags_and_a_lyrics_status(env):
    # the file names and the track tags would sort differently: the order the user gave must win
    files = [song(env.tmp, "b.flac", "Segunda", track=2), song(env.tmp, "a.flac", "Linea", track=1), song(env.tmp, "c.flac", "Falta", track=3)]
    add(env, *files)
    p = env.page
    assert titles(p) == ["Segunda", "Linea", "Falta"]
    assert [t.lyrics_status for t in p.album.tracks] == ["word", "line", "missing"]
    assert p.ed_title.text() == "Re" and p.ed_artist.text() == "Artist"  # all songs agree: the album title and artist are filled in
    cells = [p.model.index(r, LYRICS).data() for r in range(3)]
    assert cells == ["Sincronizada por palabra", "Sincronizada por línea", "Falta"]
    assert "order" not in p.warnings.text() and "disagree" not in p.warnings.text()
    assert "Linea" in env.services.fetched and p.album.tracks[0].clip.audio_file == p.album.tracks[0].info.path


def test_tag_order_mismatch_shows_a_warning_and_never_reorders(env):
    add(env, song(env.tmp, "1.flac", "Dos", track=2), song(env.tmp, "2.flac", "Uno", track=1))
    assert titles(env.page) == ["Dos", "Uno"]
    assert "Uno" in env.page.warnings.text() and env.page.warnings.isVisible()


def test_warning_text_is_plain_and_titles_are_not_rendered_as_html(env):
    from PySide6.QtCore import Qt as _Qt
    evil = "<img src=//evil/x>"
    add(env, song(env.tmp, "1.flac", "Dos", track=2), song(env.tmp, "2.flac", evil, track=1))  # the warned track is the second one
    p = env.page
    assert p.warnings.textFormat() == _Qt.PlainText and evil in p.warnings.text()
    tip = p.model.index(0, TITLE).data(Qt.ToolTipRole)
    assert "<img" not in tip.replace("&lt;img", "")  # escaped: the tooltip cannot load a remote image


def test_a_failed_lookup_is_reported_and_can_be_retried(env):
    add(env, song(env.tmp, "x.flac", "Boom"))
    p = env.page
    assert p.model.index(0, LYRICS).data() == "Falló la búsqueda" and any(k == "error" for k, _ in env.toasts)
    p.table.selectRow(0)
    env.services.resolve_metadata = lambda **kw: ([SimpleNamespace(track=Track("c" * 22, "Boom", ["A"], "", 1000, None))], False)
    p.retry_selected()
    assert until(lambda: p.album.tracks[0].clip is not None)


def test_close_matches_are_flagged_for_a_look(env):
    add(env, song(env.tmp, "x.flac", "Dudosa"))
    t = env.page.album.tracks[0]
    assert t.ambiguous and env.page.model.index(0, LYRICS).data().endswith("?")


def test_fix_match_with_a_pasted_link_researches_with_that_link(env, monkeypatch):
    add(env, song(env.tmp, "x.flac", "Falta"))
    p = env.page
    p.table.selectRow(0)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("not a link", True))
    p.fix_match()
    assert env.toasts[-1][0] == "error" and not env.services.links and p.album.tracks[0].lyrics_link == ""
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: (SPOTIFY, True))
    p.fix_match()
    assert until(lambda: p.album.tracks[0].clip is not None)
    assert env.services.links == [SPOTIFY] and p.album.tracks[0].lyrics_link == SPOTIFY
    assert p.album.tracks[0].clip.track.title == "From link"


def test_reordering_by_hand_with_buttons_and_by_drag_and_drop(env):
    add(env, *[song(env.tmp, f"{n}.flac", n) for n in ("A", "B", "C")])
    p, m = env.page, env.page.model
    p.album.timing = object()
    p.table.selectRow(0)
    p.tool_buttons["down"].click()
    assert titles(p) == ["B", "A", "C"] and p.album.timing is None and p.table.selectionModel().selectedRows()[0].row() == 1
    p.tool_buttons["up"].click()
    assert titles(p) == ["A", "B", "C"]
    mime = m.mimeData([m.index(0, 0)])  # what a drag of row A carries; dropped before row C (index 2)
    assert m.dropMimeData(mime, Qt.MoveAction, 2, 0, QModelIndex()) and titles(p) == ["B", "A", "C"]
    assert m.dropMimeData(m.mimeData([m.index(2, 0)]), Qt.MoveAction, -1, 0, m.index(0, 0)) and titles(p) == ["C", "B", "A"]  # dropped on a row
    assert not m.removeRows(0, 1)  # the view must never delete the source row after a drag
    assert titles(p) == ["C", "B", "A"]


def test_files_dropped_from_the_explorer_are_added_at_the_drop_position(env):
    add(env, song(env.tmp, "a.flac", "A"), song(env.tmp, "c.flac", "C"))
    new = song(env.tmp, "b.flac", "B")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(new)])
    assert env.page.model.dropMimeData(mime, Qt.CopyAction, 1, 0, QModelIndex())
    assert until(lambda: titles(env.page) == ["A", "B", "C"])


def test_non_audio_and_network_paths_are_refused_politely(env):
    bad = env.tmp / "notes.flac"
    bad.write_text("nope")
    env.page.add_files([str(bad), r"\\server\share\x.flac"])
    assert until(lambda: any(k == "error" for k, _ in env.toasts))
    assert env.page.album.tracks == []


def test_cinematic_is_a_per_track_toggle_that_needs_lyrics(env):
    add(env, song(env.tmp, "a.flac", "A"), song(env.tmp, "b.flac", "Falta"))
    m = env.page.model
    with_clip, without = m.index(0, CINEMATIC), m.index(1, CINEMATIC)
    assert m.flags(with_clip) & Qt.ItemIsUserCheckable and not m.flags(without) & Qt.ItemIsUserCheckable
    assert m.setData(with_clip, Qt.Checked, Qt.CheckStateRole) and env.page.album.tracks[0].clip.cinematic.enabled
    assert env.page.album.tracks[0].clip.cinematic.moments.enabled  # the column switches the moments too
    assert m.data(with_clip, Qt.CheckStateRole) == Qt.Checked and not m.setData(without, Qt.Checked, Qt.CheckStateRole)


def test_clicking_the_painted_check_box_toggles_cinematic(env):
    from PySide6.QtTest import QTest
    add(env, song(env.tmp, "a.flac", "A"))
    t = env.page.table
    rect = t.visualRect(env.page.model.index(0, CINEMATIC))
    box = t.style().subElementRect(QStyle.SE_ItemViewItemCheckIndicator, _option(t, rect), t)  # where the delegate paints it
    assert rect.contains(box.center())
    QTest.mouseClick(t.viewport(), Qt.LeftButton, Qt.NoModifier, box.center())
    assert env.page.album.tracks[0].clip.cinematic.enabled
    QTest.mouseClick(t.viewport(), Qt.LeftButton, Qt.NoModifier, box.center())
    assert not env.page.album.tracks[0].clip.cinematic.enabled


def _option(view, rect):
    from PySide6.QtWidgets import QStyleOptionViewItem
    opt = QStyleOptionViewItem()
    opt.initFrom(view)
    opt.rect = rect
    opt.features |= QStyleOptionViewItem.HasCheckIndicator
    return opt


def test_renaming_a_track_updates_its_clip(env):
    add(env, song(env.tmp, "a.flac", "A"))
    m = env.page.model
    assert m.setData(m.index(0, TITLE), "  Nuevo  ") and env.page.album.tracks[0].title == "Nuevo" == env.page.album.tracks[0].clip.title
    assert not m.setData(m.index(0, TITLE), "   ")


def test_removing_a_song_that_is_still_looking_up_is_safe(env):
    env.page.add_files([song(env.tmp, "a.flac", "A"), song(env.tmp, "b.flac", "B")])
    assert until(lambda: len(env.page.album.tracks) == 2)
    env.page.table.selectRow(0)
    env.page.remove_selected()
    assert until(lambda: not env.page._queue and not env.page._looking_up) and len(env.page.album.tracks) == 1


def test_edit_in_editor_needs_a_clip_and_hands_it_over(env):
    add(env, song(env.tmp, "a.flac", "A"), song(env.tmp, "b.flac", "Falta"))
    p = env.page
    p.table.selectRow(1)
    p.edit_selected()
    assert not env.edits and env.toasts[-1][0] == "info" and not p.tool_buttons["edit"].isEnabled()
    p.table.selectRow(0)
    assert p.tool_buttons["edit"].isEnabled()
    p.edit_selected()
    assert env.edits == [p.album.tracks[0]]


def test_export_audio_chapters_and_edl_write_files_from_one_timing_table(env, monkeypatch):
    add(env, *[song(env.tmp, f"{n}.flac", n, n=44100 * 20) for n in ("A", "B", "C")])
    p = env.page
    out = {}
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (out["path"], ""))
    out["path"] = str(env.tmp / "Ñandú [Álbum].wav")
    p.export_audio("wav")
    assert until(lambda: p.album.timing is not None and (env.tmp / "Ñandú [Álbum].wav").exists() and p._cancel is None)
    assert p.album.timing.lengths == (44100 * 20,) * 3 and not p.status_row.isVisible()
    out["path"] = str(env.tmp / "chapters.txt")
    p.export_text("chapters")
    assert (env.tmp / "chapters.txt").read_text(encoding="utf-8").splitlines() == ["0:00 A", "0:20 B", "0:40 C"]
    out["path"] = str(env.tmp / "m.edl")
    p.export_text("edl")
    edl = (env.tmp / "m.edl").read_text(encoding="utf-8")
    assert "01:00:20:00" in edl and "|M:B |D:1" in edl and "|M:C |D:1" in edl and "TITLE: Re" in edl
    assert not any(k == "info" for k, _ in env.toasts)  # 3 chapters of 20 s: nothing YouTube would ignore


def test_chapters_without_a_built_audio_measure_the_tracks_first(env, monkeypatch):
    add(env, *[song(env.tmp, f"{n}.flac", n, n=44100 * 12) for n in ("A", "B")])
    p = env.page
    assert p.album.timing is None
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(env.tmp / "c.txt"), ""))
    p.export_text("chapters")
    assert until(lambda: (env.tmp / "c.txt").exists() and p._cancel is None)
    assert (env.tmp / "c.txt").read_text(encoding="utf-8") == "0:00 A\n0:12 B\n"
    assert not list(env.tmp.glob("*.wav"))  # measuring writes no audio
    assert any("3" in t for k, t in env.toasts if k == "info")  # fewer than 3 chapters: YouTube would hide them


def test_save_and_open_album_round_trip_keeps_order_clips_and_cinematic(env, monkeypatch):
    add(env, song(env.tmp, "a.flac", "A"), song(env.tmp, "b.flac", "Falta"), song(env.tmp, "c.flac", "C"))
    p = env.page
    p.album.tracks[2].cinematic = True
    path = str(env.tmp / "re.marea-album.json")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (path, ""))
    p.save_album()
    p.model.remove_track(0)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (path, ""))
    p.open_album()
    assert titles(p) == ["A", "Falta", "C"] and [t.lyrics_status for t in p.album.tracks] == ["word", "missing", "word"]
    assert p.album.tracks[2].cinematic and p.ed_title.text() == "Re"


def test_empty_album_shows_the_empty_state_and_disables_actions(env):
    p = env.page
    assert p.stack.currentWidget() is p.empty and not p.btn_export.isEnabled() and not p.btn_save.isEnabled()


# ---- inside the real window ----
def test_album_is_in_the_sidebar_after_the_editor_and_opens_clips_in_the_editor(make_window, qapp):
    win = make_window()
    win.show()
    assert win.sidebar.buttons[3].label == "Álbum" and win.pages.widget(3) is win.page_album
    cmds = {label: cb for _, label, cb in win.palette_commands()}
    cmds["Álbum"]()
    assert win.pages.currentWidget() is win.page_album and win.sidebar.current() == 3
    clip = demo_project()
    at = AlbumTrack.from_info(SimpleNamespace(path=None, title="Demo", artist="x", album="", name="Demo"))
    at.clip = clip
    win.edit_album_track(at)
    assert win.editor.project is clip and win.pages.currentWidget() is win.editor
    clip.title = "Edited in the editor"
    win.sidebar.buttons[3].click()
    qapp.processEvents()
    assert win.pages.currentWidget() is win.page_album


def test_the_transition_preview_opens_a_window_around_the_boundary_on_the_album_clock(env):
    from marea.album.scene import AlbumScene
    env.page.prefer_gpu = False
    add(env, song(env.tmp, "1.flac", "Uno", n=88200), song(env.tmp, "2.flac", "Dos", n=88200))  # two 2 s songs
    p = env.page
    p.table.selectRow(0)
    assert not p.tool_buttons["previewTransition"].isEnabled() and p.tool_buttons["previewSong"].isEnabled()  # the first song has no boundary before it
    p.table.selectRow(1)
    p.tool_buttons["previewTransition"].click()
    assert until(lambda: p.preview_dialog is not None)
    d = p.preview_dialog
    try:
        assert "Uno" in d.windowTitle() and "Dos" in d.windowTitle()
        pv = d.preview
        assert isinstance(pv.scene, AlbumScene) and pv._range == (0.0, 4000.0)  # +-10 s cut to the 4 s album
        assert pv._audio_offset_ms == -0.0 and pv._source_samples is not None and len(pv._source_samples) == 4 * 48000
        pv.seek(2000)  # the boundary
        assert pv.scene.engine.t == pytest.approx(2.0, abs=1e-6)
        assert pv.scene.transition(2000.0) == (1, 0.5) and pv._image is not None
    finally:
        d.close()
    assert until(lambda: p.preview_dialog is None)


def test_the_album_preview_never_puts_a_gl_view_under_a_translucent_window(qapp, monkeypatch):
    """Regression: opening it made the whole Mica window see-through until the app was closed."""
    from PySide6.QtWidgets import QWidget

    from marea.ui.album.preview_window import AlbumPreviewDialog
    from marea.ui.preview import PreviewWidget

    seen = []
    monkeypatch.setattr(PreviewWidget, "set_project", lambda self, *a, **k: seen.append(self._over_translucent_window()))
    window = QWidget()
    window.setAttribute(Qt.WA_TranslucentBackground)
    AlbumPreviewDialog(SimpleNamespace(tracks=[]), (0.0, 1000.0), None, "t", (640, 360), prefer_gpu=False, parent=window)
    AlbumPreviewDialog(SimpleNamespace(tracks=[]), (0.0, 1000.0), None, "t", (640, 360), prefer_gpu=False, parent=QWidget())
    assert seen == [True, False]
