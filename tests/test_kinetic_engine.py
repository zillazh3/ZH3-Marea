"""Kinetic engine: determinism, seeking, bounds, NaN recovery, the readability guarantee, events and presets."""
import json

import numpy as np
import pytest

from marea.kinetic import BEHAVIORS, Glyph, KineticParams, LineSim
from marea.kinetic.events import BEAT, LINE_ENTER, LINE_EXIT, WORD_ACTIVE, WORD_ENTER, WORD_EXIT, compile_events
from marea.kinetic.presets import BUILTIN, SCHEMA, PresetError, Store, load_store, migrate, save_store

BOUNDS = (0.0, 0.0, 16.0, 9.0)
WORDS = ["hello", "falling", "world"]
SPANS = [(0, 10.0, 10.8), (1, 11.0, 12.0), (2, 12.2, 13.0)]
EXTREME = dict(speed=2.5, intensity=1.5, elasticity=1.0, damping=0.0, gravity=1.0, bounce=0.95, friction=0.0, dispersion=1.5, amp=1.0,
               imp_strength=1.5, recovery=1.0, drift=1.5, response=1.5, trails=True, blur=True)


def _glyphs():
    out, x = [], 2.0
    for w, word in enumerate(WORDS):
        for i, ch in enumerate(word):
            out.append(Glyph(ch, x, 5.0, 0.55, w, i))
            x += 0.55
        x += 0.3
    return out


GLYPHS = _glyphs()


def make(behavior, seed=123, params=None, **kw):
    p = KineticParams(behavior=behavior, **(params or {}))
    return LineSim(GLYPHS, SPANS, p, seed, BOUNDS, line_start_s=9.5, line_end_s=13.5, **kw)


def snap(f):
    return np.concatenate([f.x, f.y, f.rotation, f.scale_x, f.scale_y, f.alpha, f.split_sep, f.split_angle, f.flash,
                           f.trail[: f.n_trail].ravel(), f.ghost_x[: f.n_ghost], f.ghost_alpha[: f.n_ghost]])


@pytest.mark.parametrize("behavior", BEHAVIORS)
def test_same_seed_same_output(behavior):
    a, b = make(behavior, params=dict(trails=True)), make(behavior, params=dict(trails=True))
    for k in range(0, 500, 3):
        t = 8.5 + k / 60
        assert np.array_equal(snap(a.state_at(t)), snap(b.state_at(t)))


@pytest.mark.parametrize("behavior", ["fragment", "float", "wave", "morph", "gravity"])
def test_a_repeated_line_moves_the_same_wherever_it_is_simulated(behavior):
    """A chorus that comes back (same seed, same relative timing, later in the song) gets identical offsets."""
    a = make(behavior)
    later = LineSim(a_glyphs := [Glyph(g.ch, g.x, g.y, g.w, g.word, g.i) for g in GLYPHS], [(w, b + 20.0, e + 20.0) for w, b, e in SPANS],
                    KineticParams(behavior=behavior), 123, BOUNDS, line_start_s=29.5, line_end_s=33.5)
    assert a_glyphs
    for k in range(0, 600, 7):
        t = 8.0 + (k + 0.3) / 120
        fa, fb = a.state_at(t), later.state_at(t + 20.0)
        assert np.allclose(snap(fa), snap(fb), atol=1e-7, rtol=0), (behavior, k)  # same up to rounding of the absolute time


@pytest.mark.parametrize("behavior", ["fragment", "float", "wave"])
def test_a_word_looks_the_same_alone_or_in_its_line(behavior):
    full = make(behavior)
    only = [g for g in GLYPHS if g.word == 1]
    alone = LineSim(only, [SPANS[1]], KineticParams(behavior=behavior), 123, BOUNDS, line_start_s=9.5, line_end_s=13.5)
    sel = full.wi == 1
    for k in range(0, 600, 11):
        t = 8.0 + k / 60
        fa, fb = full.state_at(t), alone.state_at(t)
        assert np.array_equal(fa.x[sel], fb.x) and np.array_equal(fa.rotation[sel], fb.rotation), (behavior, k)


def test_other_seed_differs():
    a, b = make("fragment", seed=1), make("fragment", seed=2)
    assert not np.array_equal(snap(a.state_at(9.0)), snap(b.state_at(9.0)))


@pytest.mark.parametrize("behavior", BEHAVIORS)
def test_seeking_equals_stepping(behavior):
    ref = make(behavior, params=dict(trails=True))
    times = [8.0 + k / 60 for k in range(0, 700, 2)]
    want = {t: snap(ref.state_at(t)).copy() for t in times}  # sequential playback
    rng = np.random.default_rng(7)
    other = make(behavior, params=dict(trails=True))
    for t in rng.permutation(times)[:60]:  # random jumps, backwards included
        assert np.array_equal(snap(other.state_at(float(t))), want[float(t)]), t


def test_output_does_not_depend_on_frame_rate():
    a, b = make("gravity"), make("gravity")
    for k in range(120):
        a.state_at(10.0 + k / 30)  # 30 fps playback
    for k in range(0, 600):
        b.state_at(10.0 + k / 144)  # 144 fps playback
    t = 11.0 + 1 / 30
    assert np.array_equal(snap(a.state_at(t)), snap(make("gravity").state_at(t)))
    assert np.array_equal(snap(b.state_at(t)), snap(make("gravity").state_at(t)))


@pytest.mark.parametrize("behavior", BEHAVIORS)
def test_bounds_and_finite_under_extreme_params(behavior):
    s = make(behavior, params=EXTREME)
    x0, y0, x1, y1 = BOUNDS
    for k in range(0, 900, 2):
        f = s.state_at(8.0 + k / 60)
        for arr in (f.x, f.y, f.rotation, f.scale_x, f.scale_y, f.alpha, f.split_sep, f.flash):
            assert np.isfinite(arr).all()
        assert (f.x >= x0).all() and (f.x <= x1).all() and (f.y >= y0).all() and (f.y <= y1).all()
        assert (f.scale_x >= 0).all() and (f.scale_y >= 0).all()


def test_nan_state_recovers_to_anchors():
    s = make("gravity")
    s.state_at(9.0)
    s.S[0, 3], s.S[3, 3], s.S[4, 5] = np.nan, np.inf, np.nan  # x, vy, r of two glyphs
    with np.errstate(invalid="ignore"):  # the NaN is injected on purpose
        f = s.state_at(9.0 + 1 / 60)
    assert np.isfinite(snap(f)).all()
    assert f.x[3] == pytest.approx(s.hx[3], abs=1e-6) and f.y[3] == pytest.approx(s.hy[3], abs=1e-6)
    assert f.rotation[5] == pytest.approx(0.0, abs=1e-6)


def test_nan_anchor_input_is_sanitised():
    glyphs = [Glyph("a", float("nan"), 3.0, 0.5, 0, 0), Glyph("b", 4.0, float("inf"), 0.5, 0, 1)]
    s = LineSim(glyphs, [(0, 1.0, 2.0)], KineticParams(behavior="wave"), 1, BOUNDS)
    assert np.isfinite(snap(s.state_at(0.5))).all()


@pytest.mark.parametrize("behavior", BEHAVIORS)
@pytest.mark.parametrize("params", [{}, EXTREME], ids=["default", "extreme"])
def test_sung_word_is_readable(behavior, params):
    """By wordActive + settle every glyph of the word sits on its anchor, unmoved, until wordExit."""
    s = make(behavior, params=params)
    settle = s.P.settle_s
    for w, (_, b, e) in enumerate(SPANS):
        sel = s.wi == w
        t = b + settle
        while t < e:
            f = s.state_at(t)
            assert np.hypot(f.x - s.hx, f.y - s.hy)[sel].max() <= 0.06, (behavior, w, t)
            assert np.abs(f.rotation[sel]).max() <= 0.09, (behavior, w, t)
            assert np.abs(f.scale_x[sel] - 1).max() <= 0.2 and np.abs(f.scale_y[sel] - 1).max() <= 0.2, (behavior, w, t)
            assert f.split_sep[sel].max() <= 0.35, (behavior, w, t)
            assert f.alpha[sel].min() >= 0.9, (behavior, w, t)
            t += 1 / 60


@pytest.mark.parametrize("behavior", [b for b in BEHAVIORS if b not in ("neutral", "pulse")])
def test_the_engine_actually_moves(behavior):
    """The guarantee must not come from a dead engine: outside the sung windows there is real motion."""
    s = make(behavior, params=dict(trails=True))
    big = 0.0
    for k in range(0, 900, 2):
        f = s.state_at(8.0 + k / 60)
        big = max(big, np.hypot(f.x - s.hx, f.y - s.hy).max(), np.abs(f.rotation).max(), np.abs(f.scale_y - 1).max() * 3,
                  f.n_ghost * 1.0)
    assert big > 0.08, behavior


def test_gravity_drops_on_word_exit_and_fragment_is_scattered_before_enter():
    g = make("gravity", params=dict(cycle=8.0))
    f = g.state_at(10.0 + 0.4)  # word 0 is sung until 10.8: still on its anchor
    assert np.abs(f.y - g.hy)[g.wi == 0].max() < 0.1
    f = g.state_at(10.8 + 1.6)
    assert (f.y - g.hy)[g.wi == 0].min() > 0.5  # the word fell
    fr = make("fragment")
    f = fr.state_at(9.6)  # line is up, word 1 has not started rebuilding yet
    assert np.hypot(f.x - fr.hx, f.y - fr.hy)[fr.wi == 1].mean() > 0.5
    assert f.split_sep[fr.wi == 1].max() > 0.1


def test_reduced_motion_attenuates():
    full, calm = make("fragment"), make("fragment", reduced=True)
    d = lambda s: np.hypot(s.state_at(9.6).x - s.hx, 0).max()  # noqa: E731
    assert d(calm) < d(full)


def test_events_come_from_lyric_timing_and_beat_grid_is_optional():
    ev = compile_events(8.0, [(10.0, 10.8)], 11.0, 0.6)
    kinds = [e[1] for e in ev]
    assert kinds == [LINE_ENTER, WORD_ENTER, WORD_ACTIVE, WORD_EXIT, LINE_EXIT] and BEAT not in kinds
    ticks = [e[0] for e in ev]
    assert ticks == sorted(ticks) and ticks[2] == 240 and ticks[1] == round((10.0 - 0.6 - 8.0) * 120)
    with_beats = compile_events(8.0, [(10.0, 10.8)], 11.0, 0.6, bpm=120.0)
    assert sum(e[1] == BEAT for e in with_beats) >= 5


def test_beat_grid_changes_motion_only_when_given():
    a, b = make("elastic"), make("elastic", params=dict(bpm=120.0))
    assert not np.array_equal(snap(a.state_at(9.2)), snap(b.state_at(9.2)))


# ---- presets ----------------------------------------------------------------------------------------------------------------
def test_builtin_presets_are_the_prototypes_eight():
    assert len(BUILTIN) == 8 and len({p.id for p in BUILTIN}) == 8
    assert {p.name for p in BUILTIN} >= {"Weightless Dream", "Shattered Memories", "Heartbeat", "Falling Apart", "Liquid Motion",
                                          "Bass Drop", "Shape Shift", "Lyric Semantics"}
    for p in BUILTIN:
        if p.params.behavior != "semantic":
            make(p.params.behavior, params={k: v for k, v in p.params.to_dict().items() if k != "behavior"}).state_at(10.0)


def test_store_crud_roundtrip_and_builtins_are_read_only(tmp_path):
    st = Store()
    mine = st.add("Mine", KineticParams(behavior="wave", amp=0.9))
    dup = st.duplicate(BUILTIN[0].id)
    st.rename(mine.id, "Renamed")
    st.assign("sadness", mine.id)
    for pid in (BUILTIN[0].id,):
        with pytest.raises(PresetError):
            st.rename(pid, "x")
        with pytest.raises(PresetError):
            st.delete(pid)
    path = tmp_path / "presets.json"
    save_store(st, path)
    back = load_store(path)
    assert back.presets[mine.id].name == "Renamed" and back.presets[mine.id].params.amp == 0.9
    assert back.assignments == {"sadness": mine.id} and dup.id in back.presets
    back.delete(mine.id)
    assert "sadness" not in back.assignments  # a deleted preset leaves no dangling assignment


def test_export_import_and_bad_files(tmp_path):
    st = Store()
    p = st.add("Shared", KineticParams(behavior="impact", imp_strength=1.2))
    out = tmp_path / "shared.json"
    st.export_file(out, p.id)
    other = Store()
    (added,) = other.import_file(out)
    assert added.name == "Shared" and added.params.imp_strength == 1.2 and added.id != p.id
    bad = tmp_path / "bad.json"
    for text in ("not json", json.dumps({"schema": "other", "schemaVersion": 1, "presets": []}), json.dumps([1, 2]),
                 json.dumps({"schema": SCHEMA, "schemaVersion": 99, "presets": []}),
                 json.dumps({"schema": SCHEMA, "schemaVersion": 1, "presets": [{"name": "x"}]})):
        bad.write_text(text)
        with pytest.raises(PresetError):
            other.import_file(bad)
    bad.write_text(" " * (300 * 1024))
    with pytest.raises(PresetError):
        other.import_file(bad)
    assert len(other.presets) == 1  # nothing from the bad files got in


def test_migration_from_unversioned_file_and_param_clamping():
    old = {"presets": [{"name": "Legacy", "params": {"behavior": "bogus", "speed": 99, "amp": float("nan"), "junk": 1}}]}
    st = Store.from_dict(old)
    (p,) = st.presets.values()
    assert p.id.startswith("u-") and p.name == "Legacy"
    assert p.params.behavior == "neutral" and p.params.speed == 2.5 and p.params.amp == KineticParams().amp
    assert migrate({"schema": SCHEMA, "schemaVersion": 1, "presets": []})["schemaVersion"] == 1
