"""The four letter families (life, photo, water, flight): their triggers, and the effects each one draws."""
import numpy as np
import pytest
import skia

from marea.demo_cover import demo_cover
from marea.model.lyrics import Line, Lyrics, Syllable
from marea.render.letterfx import LetterFx, Spot, flash_level, standard_recipe
from marea.render.scene import Scene
from marea.render.text import Fonts
from marea.wordfx import config
from marea.wordfx.library import load
from marea.wordfx.matcher import match_lyrics
from marea.wordfx.plan import build_plan

LIB = load()

TRIGGERS = {
    "growth": "viviste viva esencial floreció renaciste alive essential essence",
    "healing": "curaste aliviaste sanaste healed relief",
    "photo": "Fotografía enfócame desenfoque desenfocado cámara retrato photographs pictures unfocus blurred snapshot",
    "water": "olas fuentes lluvias tsunami waves raining rivers fountains ocean",
    "air": "volando voló vuela alas talarias elevarse despegamos flying flew wings soaring",
}


def lyric(text: str, step: int = 600) -> Lyrics:
    words = text.split()
    syllables = [Syllable(w, 1000 + step * i, 1000 + step * i + step - 100, word_end=True) for i, w in enumerate(words)]
    return Lyrics([Line(1000, 1000 + step * len(words), syllables=syllables)])


def matches(text: str):
    return list(match_lyrics(lyric(text), LIB).values())


@pytest.mark.parametrize("category, word", [(c, w) for c, words in TRIGGERS.items() for w in words.split()])
def test_inflected_and_accented_forms_reach_their_category(category, word):
    (match,) = matches(word)
    assert category in match.categories


@pytest.mark.parametrize("text", ["to live", "wanna live", "live forever", "living again", "let me live"])
def test_live_triggers_only_where_it_means_being_alive(text):
    (match,) = matches(text)
    assert "growth" in match.categories


def test_take_off_is_flight_and_me_rio_is_laughter():
    assert "air" in matches("take off")[0].categories
    assert "water" in matches("el río")[0].categories
    assert not matches("me río")


def recipe(text: str):
    found = matches(text)
    return standard_recipe(found[0].categories, text.split()[-1], found[0].lemma) if found else None


@pytest.mark.parametrize("text", "vivir viviste vida vive esencia esencial curaste aliviaste sanaste respirando floreció renacer "
                         "life alive healed relief breathe breathing blooming essence".split())
def test_life_words_grow_leaves(text):
    assert recipe(text) == "leaf"


@pytest.mark.parametrize("text", ["crecer", "voz", "paz", "no puedo respirar", "we live", "libertad"])
def test_neighbouring_words_keep_their_own_look(text):
    assert recipe(text) != "leaf"


def spot(recipe_name: str, text: str = "FOTO", size: float = 90.0, seconds: float = 2.0) -> Spot:
    """A word sung from 1.0 s, one letter after another, on a canvas big enough for what flies off it."""
    fonts = Fonts()
    step = fonts.text(text, size)[1] / len(text)
    each = seconds / len(text)
    return Spot(text, size, fonts.font(size), 0.0, step * len(text), -0.75 * size, 0.0, tuple((step * i, step) for i in range(len(text))),
                1.0, 1.0 + seconds, 7, recipe_name, windows=tuple((1.0 + each * i, 0.0) for i in range(len(text))),
                colors=((155, 227, 126), (255, 220, 140)), ends=tuple(1.0 + each * (i + 1) for i in range(len(text))))


def hooked(sp: Spot, t: float, hook: str, strength: float = 1.0, **extra) -> np.ndarray:
    """The word as the renderer draws it: each letter by `hook`, or its plain glyph when the hook declines."""
    surface = skia.Surface(420, 300)
    canvas = surface.getCanvas()
    canvas.clear(skia.ColorTRANSPARENT)
    canvas.translate(40, 180)
    fx = LetterFx()
    for i, (x, _) in enumerate(sp.letters):
        if not getattr(fx, hook)(canvas, sp, i, x, 0.0, (240, 190, 120), 1.0, t, strength, **extra):
            canvas.drawString(sp.text[i], x, 0.0, sp.font, skia.Paint(AntiAlias=True, Color=skia.ColorSetRGB(240, 190, 120)))
    return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)


def sharp(px: np.ndarray) -> int:
    return int((px[..., 3] > 240).sum())


@pytest.mark.parametrize("text", "foto Fotografía fotografiar enfócame desenfocar desenfoque retrato cámara photo photograph pictures "
                         "focus unfocus blur camera snapshot".split())
def test_photo_words_flash_and_develop(text):
    assert recipe(text) == "photo"


def test_a_photo_word_develops_letter_by_letter_and_ends_in_its_own_color():
    sp = spot("photo")
    plain = hooked(sp, 0.5, "develop")
    start, middle, end = (hooked(sp, t, "develop") for t in (1.01, 2.0, 3.0))
    assert sharp(start) < 0.1 * sharp(plain) < sharp(middle) < sharp(end)
    assert np.array_equal(end, plain)  # sharp and in the original color when the word ends
    assert np.array_equal(hooked(spot("photo"), 2.0, "develop"), middle)  # a pure function of the timestamp
    assert np.array_equal(hooked(sp, 1.5, "develop", strength=0.0), plain)


def test_an_inverted_focus_blurs_as_it_is_sung_and_gives_the_word_back():
    sp = spot("photo")
    sp.invert = True
    plain = hooked(sp, 0.5, "develop")
    assert sharp(hooked(sp, 2.99, "develop")) < 0.1 * sharp(plain)
    assert np.array_equal(hooked(sp, 3.5, "develop"), plain)


def test_a_flash_soon_after_another_is_softer():
    words = ["foto", "uno", "foto", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "foto"]
    syllables = [Syllable(w, 1000 + 600 * i, 1500 + 600 * i, word_end=True) for i, w in enumerate(words)]
    lines = [Line(s.begin, s.end, syllables=[s]) for s in syllables]
    ly = Lyrics(lines)
    scene = Scene(ly, demo_cover(), (360, 640), wordfx=build_plan(ly, track_id="flash"))
    assert [scene._flashes[b] for b in sorted(scene._flashes)] == [1.0, config.FX.flash_soft, 1.0]


def test_the_flash_is_brief_and_never_brighter_than_its_cap():
    assert flash_level(-0.01) == 0.0 and flash_level(0.03) == pytest.approx(1.0) and flash_level(0.6) < 0.05

    def burst(peak):
        previous = config.set_fx(config.with_fx(flash_peak=peak))
        try:
            surface = skia.Surface(420, 300)
            surface.getCanvas().clear(skia.ColorTRANSPARENT)
            surface.getCanvas().translate(40, 180)
            LetterFx().draw(surface.getCanvas(), spot("photo"), 1.03, (255, 255, 255), 1.0)
            return surface.makeImageSnapshot().toarray()
        finally:
            config.set_fx(previous)

    assert np.array_equal(burst(5.0), burst(0.7)) and not np.array_equal(burst(0.3), burst(0.7))
