"""The leading-edge sparkle: it sits on the fill edge, lives only while its word is sung and stays off semantic words."""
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


def test_it_fades_in_and_out_around_its_word():
    assert sparkle.life(0.99, 1.0, 2.0)[0] == 0 and sparkle.life(2.2, 1.0, 2.0)[0] == 0
    assert 0 < sparkle.life(1.05, 1.0, 2.0)[0] < 1 and sparkle.life(1.5, 1.0, 2.0) == (1.0, 1.0)
    alpha, swell = sparkle.life(2.09, 1.0, 2.0)
    assert 0 < alpha < 1 and swell > 1.0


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
    assert np.array_equal(frame(13200), frame(13200, sparkle=False))  # between two lines: every word is lit or not reached
    assert np.array_equal(frame(12300, sparkle_amt=0.0), frame(12300, sparkle=False))


def test_the_double_trail_can_be_switched_off():
    assert np.abs(frame(12300) - frame(12300, sparkle_tail=False)).max() > 8


def test_the_two_strands_meet_at_the_light_and_wander_apart_behind_it():
    ys = {side: [sparkle.strand_y(100.0, 500.0 - 10.0 * i, i / 16, side, 70.0, 2.0) for i in range(17)] for side in (-1, 1)}
    assert ys[-1][0] == ys[1][0] == 100.0
    assert all(a < b for a, b in zip(ys[-1][6:], ys[1][6:])) and len({round(v, 1) for v in ys[1][6:]}) > 4  # not straight lines
    assert sparkle.soft_color((210, 210, 210)) == (255, 255, 255)  # a gray cover never turns the light into a colour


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
