"""Backing vocals as a mood-styled echo behind the lead."""
import numpy as np
import pytest
import skia

from marea.model.chroma import AtmosphereOptions, ChromaOptions
from marea.model.lyrics import BgVocal, Line, Lyrics, Syllable
from marea.render.atmosphere import PRESETS
from marea.render.chroma import ChromaRenderer

SIZE = (360, 640)
LY = Lyrics([Line(1000, 6000, syllables=[Syllable("LEAD", 1000, 6000)], bg=[BgVocal(1200, 5000, [Syllable("OOH", 1200, 3000), Syllable("YEAH", 3100, 5000)])])])


def frame(mood, t, **kw):
    r = ChromaRenderer(LY, SIZE, ChromaOptions(animation=0, atmosphere=AtmosphereOptions(mood=mood, **kw)), None)
    surface = skia.Surface(*SIZE)
    r.draw(surface.getCanvas(), t)
    return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)


def test_the_echo_is_giant_faint_and_behind():
    echo, plain = frame("stellar", 4.0), frame("stellar", 4.0, echo=False)
    changed = np.any(echo != plain, axis=2)
    ys, xs = np.nonzero(changed)
    assert changed.sum() > 500
    assert xs.max() - xs.min() > SIZE[0] * 0.6  # spans most of the width: it is big
    assert np.abs(echo.astype(int) - plain.astype(int)).max() < 90  # but faint


def test_each_mood_styles_the_echo_differently():
    frames = {mood: frame(mood, 4.0) for mood in PRESETS}
    moods = list(frames)
    for i, a in enumerate(moods):
        for b in moods[i + 1:]:
            assert not np.array_equal(frames[a], frames[b]), (a, b)


def test_a_stronger_echo_is_brighter_and_the_echo_leaves_after_the_card():
    weak, strong = frame("stellar", 4.0, echo_amount=0.1), frame("stellar", 4.0, echo_amount=1.0)
    plain = frame("stellar", 4.0, echo=False)
    assert np.abs(strong.astype(int) - plain).sum() > np.abs(weak.astype(int) - plain).sum()
    assert np.array_equal(frame("stellar", 5.8), frame("stellar", 5.8, echo=False))


def test_the_echo_draws_on_alpha_exports_too():
    r = ChromaRenderer(LY, SIZE, ChromaOptions(animation=0, transparent=True), None)
    surface = skia.Surface(*SIZE)
    surface.getCanvas().clear(skia.ColorTRANSPARENT)
    r.draw(surface.getCanvas(), 4.0)
    assert surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)[..., 3].max() > 0


def test_the_echo_costs_next_to_nothing():
    import time
    big = (1080, 1920)
    r = ChromaRenderer(LY, big, ChromaOptions(animation=0), None)
    surface = skia.Surface(*big)
    r.draw(surface.getCanvas(), 4.0)
    start = time.perf_counter()
    for k in range(10):
        r.draw(surface.getCanvas(), 4.0 + 0.01 * k)
    assert (time.perf_counter() - start) / 10 < 0.08
