"""Chroma letter effects: light and matter drawn on the featured word."""
import numpy as np
import pytest
import skia

from marea.model.chroma import ChromaOptions
from marea.model.lyrics import Line, Lyrics, Syllable
from marea.render.chroma import ChromaRenderer
from marea.render.letterfx import BLOOD_WORDS, RECIPES, LetterFx, Spot, outline_points, recipe_for
from marea.render.text import FONTS, Fonts
from marea.wordfx.plan import build_plan

SIZE = (360, 640)


def spot(recipe, text="SANGRE", size=200.0):
    fonts = Fonts()
    font = fonts.font(size)
    step = fonts.text(text, size)[1] / len(text)
    return Spot(text, size, font, 0.0, step * len(text), -0.86 * size, 0.0, tuple((step * i, step) for i in range(len(text))), 1.0, 3.0, 7, recipe)


def draw(sp, t, strength=1.0, transparent=True):
    surface = skia.Surface(*SIZE)
    surface.getCanvas().clear(skia.ColorTRANSPARENT if transparent else skia.ColorSetRGB(22, 72, 216))
    canvas = surface.getCanvas()
    canvas.translate(20, 400)
    LetterFx().draw(canvas, sp, t, (255, 200, 200), strength)
    return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)


@pytest.mark.parametrize("recipe", ["glint", "bead", "drip", "mote", "ember", "wisp"])
def test_every_recipe_draws_light_and_matter_deterministically(recipe):
    sp = spot(recipe)
    frames = [draw(sp, t) for t in (1.4, 2.0, 2.6)]
    assert any(f[..., 3].any() for f in frames)
    assert np.array_equal(draw(spot(recipe), 2.0), frames[1])  # a pure function of the timestamp
    assert not draw(sp, 0.5)[..., 3].any() and not draw(sp, 20.0)[..., 3].any()  # nothing before the word or long after it
    assert not draw(sp, 2.0, strength=0.0)[..., 3].any()
    draw(sp, 2.0, transparent=False)


def test_recipes_follow_the_category_and_blood_wins_by_its_word():
    assert recipe_for("tears", "sadness") == "bead" and recipe_for("fire", "fire") == "ember" and recipe_for("table", "") is None
    assert recipe_for("SANGRE", "anger") == "drip" and recipe_for("blood", "") == "drip" and "sangre" in BLOOD_WORDS
    assert set(RECIPES.values()) <= {"mote", "ember", "bead", "glint", "wisp"}


def test_sparkles_sit_on_the_letter_outlines():
    sp = spot("glint", "IIII")
    pts = outline_points(sp)
    assert pts and all(sp.top - 4 <= y <= 4 for _, y, _ in pts)
    assert all(any(x0 - 4 <= x <= x0 + w + 4 for x0, w in sp.letters) for x, _, _ in pts)


def test_a_featured_blood_word_drips_in_the_renderer():
    ly = Lyrics([Line(1000, 3600, syllables=[Syllable("sangre", 1000, 3300)])])
    plan = build_plan(ly, track_id="blood")
    r = ChromaRenderer(ly, SIZE, ChromaOptions(transparent=True), plan)
    word = r.cards[0].words[0]
    surface = skia.Surface(*SIZE)
    r.draw(surface.getCanvas(), 2.0)  # lays the card out
    assert word.spot is not None and word.spot.recipe == "drip"
    off = ChromaRenderer(ly, SIZE, ChromaOptions(transparent=True, semantic=0), plan)
    assert off.cards[0].words[0].spot is None
