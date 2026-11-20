"""Kinetic motion in the real renderer: a true no-op when off, the same frame wherever it is sampled, readable while a word is sung."""
import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import skia

from marea.demo_cover import demo_cover
from marea.demo_song import exact_lyrics
from marea.kinetic.presets import Store
from marea.render.scene import Scene
from marea.wordfx.songs import Override
from tests.wordfx_baseline import SIZE, STYLE, all_hashes, make_plan

FROZEN = json.loads((Path(__file__).parent / "fixtures" / "wordfx_frames.json").read_text())
OVERRIDES = [Override(line=1, kinetic="shattered-memories"), Override(line=8, kinetic="falling-apart")]


def scene(plan):
    return Scene(exact_lyrics(), demo_cover(), SIZE, style=STYLE, wordfx=plan)


def px(sc, t_ms):
    return sc.snapshot(t_ms).toarray(colorType=skia.kRGBA_8888_ColorType)


def test_off_is_pixel_identical_to_the_frames_frozen_before_kinetic():
    plan = make_plan()
    assert plan.kinetic == {}
    assert all_hashes(plan) == FROZEN
    assert all_hashes(replace(plan, kinetic={})) == FROZEN


def test_on_changes_the_frame_before_a_words_onset_and_after_its_exit():
    off, on = make_plan(overrides=OVERRIDES), make_plan(overrides=OVERRIDES, kinetic_store=Store())
    for t in (10300, 13300, 44500):  # scattered letters waiting for their word, letters flying out after it, letters on the floor
        assert not np.array_equal(px(scene(off), t), px(scene(on), t)), t


def _history_residual(plan, t_ms):
    """Frame at t_ms in a fresh scene minus the same frame in a scene that rendered earlier instants first (as playback does)."""
    fresh = px(scene(plan), t_ms).astype(int)
    played = scene(plan)
    for t in (9000, 10000, t_ms - 900, t_ms - 450):
        px(played, t)
    return fresh - px(played, t_ms).astype(int)


@pytest.mark.parametrize("t_ms", [10300, 12500, 13300, 44500, 45300])
def test_kinetic_adds_no_dependence_on_what_was_rendered_before(t_ms):
    """The base scene is not perfectly idempotent late in the demo (a few alpha levels in the bloom), with or without kinetic; kinetic
    must never add more residue than the base has, so the simulations contribute none. Before 12 s the base is exact too."""
    off = _history_residual(make_plan(overrides=OVERRIDES), t_ms)
    on = _history_residual(make_plan(overrides=OVERRIDES, kinetic_store=Store()), t_ms)
    assert np.abs(on).max() <= np.abs(off).max()
    if t_ms < 14000:
        assert not on.any()


def test_reduced_motion_is_a_calmer_frame_not_a_missing_one():
    plan = make_plan(overrides=OVERRIDES, kinetic_store=Store())
    off = make_plan(overrides=OVERRIDES)
    from marea.engine.engine import Params
    reduced = Scene(exact_lyrics(), demo_cover(), SIZE, style=STYLE, wordfx=plan, params=Params(reduce=True))
    plain = Scene(exact_lyrics(), demo_cover(), SIZE, style=STYLE, wordfx=off, params=Params(reduce=True))
    full = px(scene(plan), 10300).astype(int)
    calm, base = px(reduced, 10300).astype(int), px(plain, 10300).astype(int)
    assert 0 < np.abs(calm - base).sum() < np.abs(full - px(scene(off), 10300).astype(int)).sum()


def test_a_sung_word_is_on_its_anchors_in_the_real_layout():
    """The bridge's anchors match the layout: while a kinetic word is sung every letter is back within a hair of its place."""
    plan = make_plan(overrides=OVERRIDES, kinetic_store=Store())
    sc = scene(plan)
    px(sc, 12500)  # builds the simulations
    sims = [g.sim for g in sc._kin._groups.values()]
    assert sims
    checked = 0
    for sim in sims:
        for w in range(sim.m):
            b, e = sim.wb[w], sim.we[w]
            for t in np.linspace(b + sim.P.settle_s, e, 6)[:-1]:
                f, sel = sim.state_at(float(t)), sim.wi == w
                assert np.hypot(f.x - sim.hx, f.y - sim.hy)[sel].max() <= 0.06
                assert np.abs(f.rotation[sel]).max() <= 0.09
                checked += 1
    assert checked > 20


def test_loop_mode_and_background_words_never_move():
    plan = make_plan(overrides=OVERRIDES, kinetic_store=Store())
    sc = scene(plan)
    px(sc, 12500)
    assert all(not w.bg or w.kin is None for item in sc.engine.items for w in item.words)
    assert sc._kin_lines  # the lines that carry kinetic words are known (their layers get room)


# ---- studio-only hooks of the scene (never set by the editor or the export) ----------------------------------------------------
def _studio_scene(**kw):
    from marea.wordfx.kinetic_bridge import KinStudio
    sc = scene(make_plan(overrides=OVERRIDES, kinetic_store=Store()))
    sc.kin_studio = KinStudio(**kw)
    return sc


def test_a_studio_that_is_not_live_changes_nothing_but_the_anchor_overlay():
    plain = px(scene(make_plan(overrides=OVERRIDES, kinetic_store=Store())), 10300)
    assert np.array_equal(px(_studio_scene(pointer=(130.0, 200.0), pressed=True), 10300), plain)  # live is off: the pointer is ignored
    assert not np.array_equal(px(_studio_scene(anchors=True), 10300), plain)


def test_the_cursor_field_moves_letters_only_in_a_live_studio():
    plain = px(scene(make_plan(overrides=OVERRIDES, kinetic_store=Store())), 10300)
    moved = [(x, y) for x in range(20, 270, 45) for y in range(120, 400, 40)
             if not np.array_equal(px(_studio_scene(live=True, pointer=(float(x), float(y))), 10300), plain)]
    assert moved, "no pointer position pushed any letter"


def test_retuning_a_running_studio_simulation_keeps_going_without_error():
    base = make_plan(overrides=OVERRIDES, kinetic_store=Store())
    from marea.wordfx.kinetic_bridge import KinStudio
    ly = exact_lyrics()
    sc = Scene(ly, demo_cover(), SIZE, style=STYLE, wordfx=base)
    sc.kin_studio = KinStudio()
    px(sc, 10300)
    sim = next(iter(sc._kin._groups.values())).sim
    slow = {k: replace(v, params=replace(v.params, speed=0.5)) for k, v in base.kinetic.items()}
    sc.attach_wordfx(ly, replace(base, kinetic=slow))
    px(sc, 10600)
    assert next(iter(sc._kin._groups.values())).sim is sim and sim.P.speed == 0.5  # retuned in place, not rebuilt


def test_on_start_keeps_a_waiting_word_still_and_moves_it_once_its_turn_comes():
    ly = exact_lyrics()
    start = ly.lines[1].start
    free = make_plan(overrides=OVERRIDES, kinetic_store=Store())
    gated = make_plan(overrides=OVERRIDES, kinetic_store=Store(), kinetic_on_start=True)
    off = make_plan(overrides=OVERRIDES)
    t_wait = start - 900  # the verse is on screen but its first word's turn has not come
    assert not np.array_equal(px(scene(free), t_wait), px(scene(off), t_wait))  # without the option the letters already move
    assert np.array_equal(px(scene(gated), t_wait), px(scene(off), t_wait))  # with it they rest exactly like with kinetic off
    assert any(not np.array_equal(px(scene(gated), t), px(scene(off), t)) for t in (start + 300, start + 1500, start + 3000))
