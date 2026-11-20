"""Settings switch and editor wiring of the kinetic engine: off by default, rides on WordFX, export gets the same plan, broken file is safe."""
import pytest

from marea.kinetic import presets
from marea.kinetic.presets import Store, save_store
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


def test_off_by_default_and_the_switch_needs_wordfx(win):
    e = win.editor
    sw = win.settings_body.cb_kinetic
    assert not sw.isChecked() and not sw.isEnabled()
    e.settings.setValue("experimental/wordfx", True)
    win.settings_body.cb_wordfx.setChecked(True)
    assert sw.isEnabled() and not sw.isChecked()
    e.settings.setValue("experimental/wordfx", False)
    win.settings_body.cb_wordfx.setChecked(False)
    assert not sw.isEnabled()


def test_plan_has_no_kinetic_words_until_the_switch_is_on_and_export_gets_it(win):
    e = win.editor
    e.settings.setValue("experimental/wordfx", True)
    e._wordfx_sync()
    assert e._fx_plan is not None and e._fx_plan.kinetic == {}
    e.settings.setValue("experimental/kinetic", True)
    e._wordfx_sync()
    assert e._fx_plan.kinetic and e.build_job().wordfx is e._fx_plan
    scene_kin = [w for L in e.preview.scene._by_line.values() for w in L.words if w.kin is not None]
    assert scene_kin
    e.settings.setValue("experimental/kinetic", False)
    e._wordfx_sync()
    assert e._fx_plan.kinetic == {} and not [w for L in e.preview.scene._by_line.values() for w in L.words if w.kin is not None]


def test_editing_the_presets_file_rebuilds_the_plan_and_a_broken_one_keeps_the_last(win, tmp_path):
    e = win.editor
    e.settings.setValue("experimental/wordfx", True)
    e.settings.setValue("experimental/kinetic", True)
    e._wordfx_sync()
    before = {k: w.preset_id for k, w in e._fx_plan.kinetic.items()}
    assert before.get((8, 5)) == "heartbeat"
    st = Store()
    st.assign("love", "bass-drop")
    save_store(st, tmp_path / "kinetic.json")
    e._wordfx_sync()
    assert e._fx_plan.kinetic[(8, 5)].preset_id == "bass-drop"
    good, msgs = e._fx_plan, []
    e.notify = lambda text, kind="info": msgs.append((kind, text))
    (tmp_path / "kinetic.json").write_text("{broken", encoding="utf-8")
    e._wordfx_sync()
    assert e._fx_plan is good and msgs and msgs[0][0] == "error"


def test_the_export_path_draws_the_kinetic_motion_deterministically(win):
    """`render_frames` is what an export runs: the editor's job must carry the motion, twice the same bytes, calmer when reduced."""
    from dataclasses import replace
    from itertools import islice

    import numpy as np

    from marea.export.job import render_frames

    e = win.editor
    e.settings.setValue("experimental/wordfx", True)
    e.settings.setValue("experimental/kinetic", True)
    e._wordfx_sync()
    job = e.build_job(start_ms=9000, end_ms=11000)
    job = replace(job, size=(270, 480), fps=30, prefer_gpu=False, require_gpu=False)

    def frame(j):  # the frame at 10.3 s: letters of the next words wait scattered, the sung one has just landed
        return list(islice(render_frames(j), 40))[-1]

    on = frame(job)
    assert np.array_equal(on, frame(job))
    off = frame(replace(job, wordfx=replace(job.wordfx, kinetic={})))
    assert not np.array_equal(on, off)
    calm = frame(replace(job, params=replace(job.params, reduce=True)))
    assert not np.array_equal(calm, on) and not np.array_equal(calm, off)


def test_the_verse_start_option_is_an_editor_checkbox_shown_only_with_kinetic_on(win):
    e = win.editor
    cb = e.cb_kin_start
    assert not cb.isChecked()
    e.settings.setValue("experimental/wordfx", True)
    e._wordfx_sync()
    assert not cb.isVisibleTo(e)  # needs Kinetic typography too
    e.settings.setValue("experimental/kinetic", True)
    e._wordfx_sync()
    assert cb.isVisibleTo(e) and e._fx_plan.kinetic and not any(w.on_start for w in e._fx_plan.kinetic.values())
    plan_off = e._fx_plan
    cb.setChecked(True)  # rebuilds the plan: the export gets the same one
    assert e.settings.value("wordfx/kinetic_on_start", type=bool) is True
    assert e._fx_plan is not plan_off and all(w.on_start for w in e._fx_plan.kinetic.values()) and e.build_job().wordfx is e._fx_plan
    cb.setChecked(False)
    assert not any(w.on_start for w in e._fx_plan.kinetic.values())
