"""Oleaje studio UI: hidden until the experimental switches are on, presets CRUD and files, sources, tween, assignments, and that the
live playground never reaches the editor or an export."""
import json
import time

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from marea.kinetic import presets
from marea.kinetic.presets import NONE, load_store
from marea.ui.oleaje.page import COMMON, visible_params
from marea.ui.sidebar import OLEAJE
from tests.test_spotify_ui import until
from marea.wordfx import library, rules, songs


@pytest.fixture
def win(make_window, qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(library, "user_path", lambda: tmp_path / "library.json")
    monkeypatch.setattr(rules, "user_path", lambda: tmp_path / "rules.json")
    monkeypatch.setattr(songs, "path_for", lambda tid: tmp_path / f"{tid}.json")
    monkeypatch.setattr(presets, "user_path", lambda: tmp_path / "kinetic.json")
    w = make_window()
    w.show()
    w.load_demo()
    qapp.processEvents()
    return w


def turn_on(win):
    win.settings.setValue("experimental/wordfx", True)
    win.settings.setValue("experimental/kinetic", True)
    win.settings_body.kinetic_changed.emit()


@pytest.fixture
def page(win, qapp):
    turn_on(win)
    win._goto_page(win.page_oleaje)
    qapp.processEvents()
    pg = win._oleaje
    pg.toasts = []
    pg.toast = lambda text, kind="info", action=None: pg.toasts.append((kind, text))
    return pg


def test_the_entry_exists_only_while_wordfx_and_kinetic_are_on(win, qapp):
    btn = win.sidebar.buttons[OLEAJE]
    assert btn.label == "Oleaje" and not btn.isVisibleTo(win.sidebar) and win._oleaje is None
    assert "Oleaje" not in [label for _, label, _ in win.palette_commands()]
    win.settings.setValue("experimental/wordfx", True)
    win.settings_body.kinetic_changed.emit()
    assert not btn.isVisibleTo(win.sidebar)  # kinetic alone is not enough
    turn_on(win)
    assert btn.isVisibleTo(win.sidebar) and win._oleaje is not None
    cmds = {label: cb for _, label, cb in win.palette_commands()}
    cmds["Oleaje"]()
    qapp.processEvents()
    assert win.pages.currentWidget() is win.page_oleaje and win.sidebar.current() == OLEAJE and win._oleaje.built
    win.settings.setValue("experimental/kinetic", False)
    win.settings_body.kinetic_changed.emit()
    assert not btn.isVisibleTo(win.sidebar) and win.pages.currentWidget() is win.page_home


def test_selected_line_plays_the_songs_real_timing_and_free_text_the_synthesised_one(page, win):
    assert page.source == "line"
    song = win.editor.project.lyrics
    line = song.lines[page.cmb_line.currentData()]
    assert page._lyrics.lines[0] is line and page._range[0] == max(0, line.start - 1500)
    assert page._plan.kinetic and all(k.preset_id == "studio" for k in page._plan.kinetic.values())
    page.cmb_source.setCurrentIndex(1)
    page.txt_free.setText("la marea sube")
    page.load_source()
    sy = page._lyrics.lines[0].syllables
    assert [s.text for s in sy] == ["la", "marea", "sube"] and sy[1].begin - sy[0].begin == 450
    assert page.studio.live and page.cmb_cursor.isEnabled()
    page.cmb_source.setCurrentIndex(0)
    assert not page.studio.live and not page.cmb_cursor.isEnabled()


def test_only_the_sliders_that_mean_something_for_a_behavior_are_shown(page):
    page.show()
    for behavior, extra in (("wave", {"amp", "freq", "phase"}), ("neutral", set()), ("gravity", {"gravity", "bounce", "friction", "cycle", "floor_em"})):
        page._edit(behavior=behavior)
        shown = {n for n, r in page.sliders.items() if page.slider_form.isRowVisible(r)}
        assert shown == set(COMMON) | extra == set(visible_params(behavior))


def test_save_as_rename_duplicate_delete_and_the_file(page, tmp_path):
    page._edit(speed=1.7)
    assert page.dirty and not page.buttons["save"].isEnabled()  # a built-in is read-only: only Save as…
    page.save_as("My wave")
    mine = page.preset_id
    assert load_store(tmp_path / "kinetic.json").get(mine).params.speed == pytest.approx(1.7) and not page.dirty
    page._edit(speed=0.4)
    page.save()
    assert load_store(tmp_path / "kinetic.json").get(mine).params.speed == pytest.approx(0.4)
    page.rename("Renamed")
    assert load_store(tmp_path / "kinetic.json").get(mine).name == "Renamed"
    page.duplicate()
    assert page.preset_id != mine and len(load_store(tmp_path / "kinetic.json").presets) == 2
    page.delete(confirm=False)
    assert page.preset_id in {p.id for p in page.store.all()} and len(load_store(tmp_path / "kinetic.json").presets) == 1
    page._edit(speed=2.0)
    page.revert()
    assert not page.dirty


def test_export_and_import_round_trip_and_bad_files_add_nothing(page, tmp_path):
    page._edit(amp=0.9, behavior="wave")
    out = tmp_path / "wave.json"
    assert page.export_file(out)  # exports what is on screen, a built-in's edit included
    assert json.loads(out.read_text())["presets"][0]["params"]["amp"] == 0.9
    assert page.import_file(out) == 1 and len(page.store.presets) == 1
    bad = {"bad.json": "{nope", "schema.json": json.dumps({"schema": "other", "schemaVersion": 1, "presets": []}),
           "newer.json": json.dumps({"schema": "marea.kinetic", "schemaVersion": 99, "presets": []})}
    for name, text in bad.items():
        (tmp_path / name).write_text(text)
        assert page.import_file(tmp_path / name) == 0
    assert len(page.store.presets) == 1 and sum(k == "error" for k, _ in page.toasts) == 3
    (tmp_path / "v0.json").write_text(json.dumps({"presets": [{"name": "Old", "params": {"behavior": "float", "drift": 9}}]}))
    assert page.import_file(tmp_path / "v0.json") == 1  # unversioned file migrates; the out-of-range value is clamped
    assert page.store.get(page.preset_id).params.drift == 1.5


def test_a_broken_presets_file_is_shown_and_never_overwritten(win, qapp, tmp_path):
    (tmp_path / "kinetic.json").write_text("{nope")
    turn_on(win)
    win._goto_page(win.page_oleaje)
    qapp.processEvents()
    pg = win._oleaje
    assert pg.store_error and not pg.buttons["saveAs"].isEnabled() and not pg.buttons["import"].isEnabled()
    pg.save_as("x")
    assert (tmp_path / "kinetic.json").read_text() == "{nope"


def test_a_preset_switch_glides_and_is_instant_with_reduced_motion(page):
    page.cb_reduce.setChecked(False)
    page._select("bass-drop")
    assert page._anim.isActive() and not page.tween.done(time.monotonic())
    assert page.tween.at(page.tween.t0 + 0.45).speed != page.params.speed or page.tween.at(page.tween.t0 + 0.45) != page.params
    page.cb_reduce.setChecked(True)
    page._select("heartbeat")
    assert not page._anim.isActive() and page.tween.done(time.monotonic()) and page.tween.at(time.monotonic()) == page.params
    assert page.settings.value("oleaje/reduce_motion", type=bool) is True


def test_assignments_are_saved_and_the_editor_follows(page, win, tmp_path):
    e = win.editor
    e._wordfx_sync()
    assert e._fx_plan.kinetic[(8, 5)].preset_id == "heartbeat"
    page.model.set_category("love", "bass-drop")
    e._wordfx_sync()
    assert e._fx_plan.kinetic[(8, 5)].preset_id == "bass-drop"
    page.model.set_category("love", NONE)
    e._wordfx_sync()
    assert (8, 5) not in e._fx_plan.kinetic
    line = page.model.lines()[3]
    page.model.set_line(line.index, "falling-apart")
    e._wordfx_sync()
    assert {k: v.preset_id for k, v in e._fx_plan.kinetic.items() if k[0] == line.index} and all(
        v.preset_id == "falling-apart" for k, v in e._fx_plan.kinetic.items() if k[0] == line.index)
    page.assign.rebuild()
    assert page.assign.cats["love"].currentData() == NONE


def test_dragging_in_free_text_moves_a_letter_and_never_reaches_the_editor_or_an_export(page, win, qapp):
    e = win.editor
    e._wordfx_sync()
    plan, job_fx = e._fx_plan, e.build_job().wordfx
    page.cmb_source.setCurrentIndex(1)
    page.txt_free.setText("la marea sube despacio")
    page.load_source()
    page.cb_reduce.setChecked(False)
    pv = page.preview
    assert pv.scene is not None and pv.scene.kin_studio is page.studio and e.preview.scene.kin_studio is None
    grabbed = None
    w, h = pv._surface.width(), pv._surface.height()
    for x in range(w // 10, w, w // 8):
        for y in range(h // 6, h, h // 16):
            page._on_pointer((float(x), float(y)), True)
            pv.seek(2600)
            sims = [g.sim for g in pv.scene._kin._groups.values()] if pv.scene._kin else []
            grabbed = next((s for s in sims if s.drag >= 0), None)
            if grabbed is not None:
                break
        if grabbed is not None:
            break
    assert grabbed is not None, "no pointer position grabbed a letter"
    i = grabbed.drag
    before = (float(grabbed.x[i]), float(grabbed.y[i]))
    page._on_pointer((float(x) + 60.0, float(y) + 40.0), True)
    for t in (2650, 2700, 2750):
        pv.seek(t)
    assert (grabbed.x[i], grabbed.y[i]) != before and page.studio.pressed
    page._on_pointer(None, False)
    pv.seek(2800)
    assert grabbed.drag == -1
    assert e._fx_plan is plan and e.build_job().wordfx is job_fx is plan  # the live playground never reaches the editor or an export
    assert e.preview.scene.kin_studio is None


def test_loop_off_stops_at_the_end_and_loop_on_wraps(page, qapp):
    pv = page.preview
    assert page.cb_loop.isChecked() and pv.loop_playback
    page.cb_loop.setChecked(False)
    assert pv.loop_playback is False and page.settings.value("oleaje/loop", type=bool) is False
    pv.seek(pv.duration - 60)
    pv.set_playing(True)
    assert until(lambda: not pv.playing, 4000)
    assert page.scrub.value() == 1000 and pv.scene.engine.t * 1000 >= pv._range[1] - 1
    page.toggle_play()  # stopped at the end: plays again from the start
    assert pv.playing and page.scrub.value() < 500
    page.cb_loop.setChecked(True)
    pv.seek(pv.duration - 60)
    pv.set_playing(True)
    assert until(lambda: pv.scene.engine.t * 1000 < pv._range[1] - 500, 4000) and pv.playing  # wrapped


def _mouse(pv, kind, x, y, buttons=Qt.LeftButton):
    QApplication.sendEvent(pv, QMouseEvent(kind, QPointF(x, y), pv.mapToGlobal(QPointF(x, y)), Qt.LeftButton if buttons else Qt.NoButton, buttons, Qt.NoModifier))


def test_real_mouse_events_grab_drag_and_release_a_letter_in_free_text_only(page, qapp):
    pv = page.preview
    pv.set_playing(False)
    box, _ = pv._box()
    inside = QPointF(box.center().x(), box.center().y())
    seen = []
    pv.set_pointer_handler(lambda pos, pressed: (seen.append((pos, pressed)), page._on_pointer(pos, pressed)))
    _mouse(pv, QEvent.MouseMove, inside.x(), inside.y(), Qt.NoButton)
    assert page.studio.pointer is None  # Selected line: not live, nothing is tracked
    page.cmb_source.setCurrentIndex(1)
    page.txt_free.setText("la marea sube despacio")
    page.load_source()
    page.cb_reduce.setChecked(False)
    pv.set_pointer_handler(lambda pos, pressed: (seen.append((pos, pressed)), page._on_pointer(pos, pressed)))
    pv.seek(2600)
    seen.clear()
    _mouse(pv, QEvent.MouseMove, inside.x(), inside.y(), Qt.NoButton)
    pos, pressed = seen[-1]
    assert pressed is False and 0 <= pos[0] <= pv._surface.width() and 0 <= pos[1] <= pv._surface.height()
    _mouse(pv, QEvent.MouseMove, box.left() - 5, inside.y(), Qt.NoButton)
    assert seen[-1][0] is None  # outside the frame
    grabbed = None
    for fx in (0.15, 0.3, 0.45, 0.6, 0.75, 0.9):
        for fy in (0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6):
            x, y = box.left() + box.width() * fx, box.top() + box.height() * fy
            _mouse(pv, QEvent.MouseButtonPress, x, y)
            pv.seek(2600)
            grabbed = next((g.sim for g in pv.scene._kin._groups.values() if g.sim.drag >= 0), None) if pv.scene._kin else None
            if grabbed is not None:
                break
            _mouse(pv, QEvent.MouseButtonRelease, x, y, Qt.NoButton)
        if grabbed is not None:
            break
    assert grabbed is not None and page.studio.pressed
    i = grabbed.drag
    _mouse(pv, QEvent.MouseMove, x + 25, y + 18)
    for t in (2650, 2700):
        pv.seek(t)
    assert grabbed.drag == i and abs(float(grabbed.y[i]) - float(grabbed.hy[i])) > 0.05
    _mouse(pv, QEvent.MouseButtonRelease, x + 25, y + 18, Qt.NoButton)
    pv.seek(2750)
    assert grabbed.drag == -1 and not page.studio.pressed
    pv.leaveEvent(QEvent(QEvent.Leave))
    assert seen[-1] == (None, False)


def test_scrub_drag_seeks_fast_and_holds_the_handle_then_settles(page, monkeypatch):
    fasts = []
    monkeypatch.setattr(page.preview, "seek", lambda ms, fast=False: fasts.append(fast))
    page.scrub.setSliderDown(True)
    page.scrub.setValue(500)
    page._on_position(0.0, page.preview.duration)  # playback ticking under the user's hand
    assert page.scrub.value() == 500
    page._scrub_action.flush()
    page.scrub.setSliderDown(False)
    page.scrub.setValue(600)  # keyboard
    assert fasts == [True, False, False]
