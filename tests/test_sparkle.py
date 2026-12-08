"""The light trails: they ride the fill, move smoothly, live only while their word is sung and stay off semantic words."""
from types import SimpleNamespace

import numpy as np
import pytest
import skia

from marea.demo_cover import demo_cover
from marea.demo_song import exact_lyrics
from marea.engine.engine import Engine
from marea.model.lyrics import parse_lrc
from marea.render import sparkle
from marea.render.scene import Scene, Style

PARTS = [SimpleNamespace(b=1.0, e=1.2), SimpleNamespace(b=1.4, e=2.0)]


def test_it_follows_the_fill_through_syllables_without_jumps():
    xs = [sparkle.edge_x(100.0, 90.0, sparkle.front_at(PARTS, [30.0, 60.0], 0.9 + i / 240), 20.0) for i in range(300)]
    assert xs == sorted(xs) and max(b - a for a, b in zip(xs, xs[1:])) < 1.5
    assert sparkle.front_at(PARTS, [30.0, 60.0], 1.3) == pytest.approx(1 / 3)  # waits through the pause


def test_the_fill_it_follows_is_the_engine_s():
    eng = Engine(exact_lyrics(), lambda line, active: 60.0, 900)
    eng.warmup(12300)
    for item in eng.items:
        for w in item.words:
            widths = [len(u.text) for u in w.parts]
            engine_front = sum(n * u.p for u, n in zip(w.parts, widths)) / sum(widths)
            if item.on:
                assert sparkle.front_at(w.parts, widths, eng.t) == pytest.approx(engine_front, abs=1e-6), w.text


def test_they_fade_in_and_out_around_their_word():
    assert sparkle.life(0.99, 1.0, 2.0) == 0 and sparkle.life(2.0 + sparkle.FADE_OUT_S, 1.0, 2.0) == 0
    assert 0 < sparkle.life(1.05, 1.0, 2.0) < 1 and sparkle.life(1.5, 1.0, 2.0) == 1.0
    assert 0 < sparkle.life(2.1, 1.0, 2.0) < 1


def test_the_motion_is_smoothed_without_lag_or_steps_back():
    times = [0.8 + i / 240 for i in range(340)]
    raw = [sparkle.front_at(PARTS, [30.0, 60.0], t) for t in times]
    soft = [sparkle.smooth_front(PARTS, [30.0, 60.0], t) for t in times]
    assert all(b >= a - 1e-12 for a, b in zip(soft, soft[1:])) and soft[0] == 0.0 and soft[-1] == pytest.approx(1.0)
    bend = lambda xs: max(abs(c - 2 * b + a) for a, b, c in zip(xs, xs[1:], xs[2:]))  # how abruptly the speed changes
    assert bend(soft) < 0.25 * bend(raw)
    one = [SimpleNamespace(b=1.0, e=2.0)]
    assert sparkle.smooth_front(one, [90.0], 1.5) == pytest.approx(0.5)  # at a steady pace it sits exactly on the fill


def test_estimated_words_hand_the_sparkle_to_the_next_one():
    eng = Engine(parse_lrc("[00:01.00]uno dos tres\n[00:09.00]fin\n"), lambda line, active: 60.0, 900)
    words = next(L for L in eng.items if L.kind == "line").words
    assert all(a.hand_off == b.b for a, b in zip(words, words[1:])) and words[-1].hand_off == words[-1].e


def frame(t_ms, wordfx=None, **style):
    scene = Scene(exact_lyrics(), demo_cover(), (270, 480), style=Style(title="", artist="", wm_text="", **style), wordfx=wordfx)
    return scene.snapshot(t_ms).toarray(colorType=skia.kRGBA_8888_ColorType).astype(int)


def test_it_draws_only_while_a_word_is_being_sung():
    sung = frame(12300) - frame(12300, sparkle=False)
    assert np.abs(sung).max() > 20
    assert np.array_equal(frame(13330), frame(13330, sparkle=False))  # between two lines: every word is lit or not reached
    assert np.array_equal(frame(12300, sparkle_amt=0.0), frame(12300, sparkle=False))


def test_there_are_two_separate_trails_and_a_gray_cover_keeps_them_white():
    assert len(sparkle.TRAILS) == 2 and abs(sparkle.TRAILS[0][0] - sparkle.TRAILS[1][0]) > 4 * sparkle.WAVE_EM
    assert sparkle.soft_color((210, 210, 210)) == (255, 255, 255)


def test_semantic_words_keep_their_own_effect(monkeypatch):
    drawn = []
    monkeypatch.setattr(Scene, "_sparkle", lambda self, canvas, word, *a: drawn.append(word))
    from marea.wordfx.plan import build_plan
    plan = build_plan(exact_lyrics())
    for ms in range(6000, 24000, 400):
        scene = Scene(exact_lyrics(), demo_cover(), (270, 480), style=Style(title="", artist="", wm_text=""), wordfx=plan)
        drawn.clear()
        scene.snapshot(ms)
        sung = [w for w in drawn if w.fx is not None and w.b < scene.engine.t < w.e and not w.fx.params.leading_sparkle]
        assert not sung, (ms, [w.text for w in sung])
    assert any(w.fx for L in scene.engine.items for w in L.words)  # the song does carry semantic words
