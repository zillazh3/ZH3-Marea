"""The four letter families (life, photo, water, flight): their triggers, and the effects each one draws."""
import numpy as np
import pytest
import skia

from marea.demo_cover import demo_cover
from marea.engine.engine import Params
from marea.model.background import BackgroundConfig
from marea.model.lyrics import Line, Lyrics, Syllable
from marea.render import scene as scene_mod
from marea.render.letterfx import LetterFx, Spot, exit_pace, exit_seconds, flash_level, plant, standard_recipe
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


@pytest.mark.parametrize("text", "cambiar cambia cambio cambió cambiaré cambiando raíz ¡Raíces! cadena CADENAS, change changing roots chains".split())
def test_change_root_and_chain_look_like_life(text):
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


def test_a_flash_goes_off_at_full_strength_before_the_word_is_filled(monkeypatch):
    ly = lyric("foto", 2000)
    strengths = []
    monkeypatch.setattr(LetterFx, "draw", lambda self, canvas, sp, t, rgb, strength: strengths.append(strength))
    Scene(ly, demo_cover(), (360, 640), wordfx=build_plan(ly, track_id="flash")).snapshot(1030)
    assert strengths and strengths[0] > 0.9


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


@pytest.mark.parametrize("text", "agua tsunami fuentes olas mar lluvia río water fountain waves ocean sea rain rivers".split())
def test_water_words_turn_liquid(text):
    assert recipe(text) == "liquid"


@pytest.mark.parametrize("text", ["marea", "llorar", "lágrimas", "me río", "sin agua", "barco"])
def test_the_app_name_tears_and_other_water_words_stay_as_they_were(text):
    assert recipe(text) != "liquid"


def frame(color=(20, 60, 120)) -> skia.Image:
    surface = skia.Surface(420, 300)
    canvas = surface.getCanvas()
    canvas.clear(skia.ColorSetRGB(*color))
    for x in range(0, 420, 30):
        canvas.drawRect(skia.Rect.MakeXYWH(x, 0, 12, 300), skia.Paint(Color=skia.ColorSetRGB(230, 120, 40)))
    return surface.makeImageSnapshot()


def test_a_water_letter_fills_melts_and_comes_back():
    sp = spot("liquid", "AGUA")
    plain = hooked(sp, 0.5, "pour")
    length = exit_seconds("liquid")
    filled, melting, gone = (hooked(sp, t, "pour") for t in (2.99, 3.0 + 0.55 * length, 3.0 + 0.97 * length))
    assert not np.array_equal(filled, plain)
    assert (melting[200:, :, 3] > 100).sum() > (filled[200:, :, 3] > 100).sum()  # it sags below the baseline
    assert gone[..., 3].max() < 0.35 * 255  # all but gone before it comes back
    assert np.array_equal(hooked(sp, 3.5 + length, "pour"), plain)
    assert np.array_equal(hooked(spot("liquid", "AGUA"), 3.0 + 0.55 * length, "pour"), melting)


def test_water_keeps_flowing_while_it_is_held():
    sp = spot("liquid", "AGUA")
    first, later = hooked(sp, 2.7, "pour").astype(int), hooked(sp, 2.8, "pour").astype(int)
    inked = (first[..., 3] > 200) & (later[..., 3] > 200)
    assert (np.abs(first - later)[inked].max(axis=1) > 25).mean() > 0.25  # a quarter of the water moved in a tenth of a second


def test_water_bends_what_is_behind_it_and_still_shows_without_it():
    behind = frame()
    alone = hooked(spot("liquid", "AGUA"), 2.99, "pour")
    seen = hooked(spot("liquid", "AGUA"), 2.99, "pour", behind=behind)
    assert alone[..., 3].any() and not np.array_equal(alone, seen)
    assert np.array_equal(alone[..., 3], seen[..., 3])  # the picture changes the water, never its shape


@pytest.mark.parametrize("background, expected", [(None, True), ("transparent", False)])
def test_only_an_opaque_scene_hands_water_the_picture(background, expected, monkeypatch):
    ly = lyric("agua", 2000)
    seen = []
    real = LetterFx.pour
    monkeypatch.setattr(LetterFx, "pour", lambda self, *a, **kw: seen.append(kw["behind"] is not None) or real(self, *a, **kw))
    kw = {"background": BackgroundConfig(source=background)} if background else {}
    scene = lambda: Scene(ly, demo_cover(), (360, 640), wordfx=build_plan(ly, track_id="water"), **kw)  # noqa: E731
    first = scene().snapshot(2000).toarray()
    assert seen and set(seen) == {expected}
    assert np.array_equal(scene().snapshot(2000).toarray(), first)


@pytest.mark.parametrize("text", "volar vuelo vuela volando voló alas talarias elevarse despegamos fly flying flight flew wings soaring".split()
                         + ["take off"])
def test_flight_words_float_and_take_off(text):
    assert recipe(text) == "flight"


def test_a_flight_letter_floats_leaves_upward_and_comes_back():
    sp = spot("flight", "VOLAR")
    plain = hooked(sp, 0.5, "soar")
    length = exit_seconds("flight")
    afloat, leaving = hooked(sp, 2.9, "soar"), hooked(sp, 3.0 + 0.7 * length, "soar")
    rows = lambda px: np.nonzero(px[..., 3] > 40)[0].mean()  # noqa: E731
    assert not np.array_equal(afloat, plain) and rows(leaving) < rows(afloat) - 15  # it goes up
    assert np.array_equal(hooked(sp, 3.5 + length, "soar"), plain)
    assert np.array_equal(hooked(spot("flight", "VOLAR"), 3.0 + 0.7 * length, "soar"), leaving)


def test_a_flight_letter_is_partly_cloud_while_sung():
    def held(cloud):
        previous = config.set_fx(config.with_fx(flight_cloud=cloud))
        try:
            return hooked(spot("flight", "VOLAR"), 2.9, "soar")
        finally:
            config.set_fx(previous)

    plain, half = held(0.0)[..., 3] > 127, held(0.5)[..., 3] > 127
    assert half.sum() > 1.03 * plain.sum()  # it swelled
    assert (plain & half).sum() > 0.85 * plain.sum()  # and it is still its letters


def vine(t: float, text: str = "VIDA", strength: float = 1.0) -> np.ndarray:
    """Only the vine: the fireflies and loose leaves are switched off."""
    previous = config.set_fx(config.with_fx(leaf_count=0, firefly_count=0))
    try:
        surface = skia.Surface(420, 300)
        surface.getCanvas().clear(skia.ColorTRANSPARENT)
        surface.getCanvas().translate(40, 180)
        LetterFx().draw(surface.getCanvas(), spot("leaf", text), t, (155, 227, 126), strength)
        return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)
    finally:
        config.set_fx(previous)


def test_a_vine_leafs_out_one_syllable_at_a_time_and_stays():
    sp = spot("leaf", "VIDA")  # one syllable per letter, 0.5 s each from 1.0 s
    leaves = plant(sp)[3]
    assert len(leaves) == 4 * config.FX.vine_leaves
    born = sorted(leaf[4] for leaf in leaves)
    assert born[0] >= sp.ends[0] and born[-1] >= sp.ends[-1]  # none before its syllable is over
    assert sum(b <= sp.ends[1] + 0.1 for b in born) == 2 * config.FX.vine_leaves
    assert not vine(0.9)[..., 3].any() and not vine(2.0, strength=0.0)[..., 3].any()
    area = [int((vine(t)[..., 3] > 127).sum()) for t in (1.3, 2.2, 3.7)]
    assert 0 < area[0] < area[1] < area[2]
    assert (vine(30.0)[..., 3] > 127).sum() > 0.8 * area[2]  # long after the word: still there
    assert np.array_equal(vine(2.2), vine(2.2))


@pytest.mark.parametrize("word, warms", [("agua", True), ("volar", True), ("vida", False)])
def test_the_letter_shaders_are_compiled_before_they_are_needed(word, warms, monkeypatch):
    calls = []
    monkeypatch.setattr(scene_mod.waterform, "draw_letter", lambda canvas, *a, **kw: calls.append(canvas.getBaseLayerSize().width()) or True)
    ly = lyric(f"uno {word}", 1400)
    scene = Scene(ly, demo_cover(), (360, 640), wordfx=build_plan(ly, track_id="warm"))
    scene.snapshot(1100)  # before the word
    assert calls == ([8, 8] if warms else [])  # off screen, with and without a picture behind
    scene.render(skia.Surface(360, 640).getCanvas())
    assert len(calls) == 2 * warms  # and never again


def test_a_long_word_grows_no_more_than_its_cap():
    leaves = plant(spot("leaf", "extraordinariamentevolandoyviva", 40.0, seconds=8.0))[3]
    assert len(leaves) == config.FX.vine_max_leaves
    assert max(leaf[0] for leaf in leaves) > 0.9 * 31 * 40 * 0.4  # spread to the end of the word, not bunched at its start


FAMILY_WORDS = {"leaf": "vida", "photo": "foto", "liquid": "agua", "flight": "volar"}


@pytest.mark.parametrize("word", ["vida", "foto", "agua", "volar"])
def test_each_family_looks_the_same_however_the_frame_is_reached(word):
    ly = lyric(f"{word} ahora", 1400)
    plan = build_plan(ly, track_id="seek")
    make = lambda: Scene(ly, demo_cover(), (360, 640), wordfx=plan)  # noqa: E731
    for t in (1700, 2500):  # sung, then leaving
        assert np.array_equal(make().snapshot(t).toarray(), make().snapshot(t).toarray())


@pytest.mark.parametrize("family, word", FAMILY_WORDS.items())
def test_a_scene_adds_each_family_and_reduced_motion_leaves_it_out(family, word, monkeypatch):
    ly = lyric(word, 2000)
    plan = build_plan(ly, track_id="reduce")
    drawn, real = [], LetterFx.draw
    monkeypatch.setattr(LetterFx, "draw", lambda self, canvas, sp, *a: drawn.append(sp.recipe) or real(self, canvas, sp, *a))
    Scene(ly, demo_cover(), (360, 640), wordfx=plan).snapshot(2000)
    assert drawn == [family]
    drawn.clear()
    still = lambda: Scene(ly, demo_cover(), (360, 640), wordfx=plan, params=Params(reduce=True)).snapshot(1030).toarray()  # noqa: E731
    reduced = still()  # at the instant a flash would go off
    assert not drawn
    monkeypatch.setattr(scene_mod, "standard_recipe", lambda *a: None)
    assert np.array_equal(still(), reduced)  # not a single pixel of the new layers


@pytest.mark.parametrize("family, hook", [("liquid", "pour"), ("flight", "soar")])
def test_a_word_is_back_before_its_line_leaves(family, hook):
    full = exit_seconds(family)
    assert full >= 1.5 and exit_pace(full, 5.0) == 1.0 and exit_pace(full, 0.2) == 0.75
    sp = spot(family, "AGUA")
    plain = hooked(sp, 0.5, hook)
    sp.pace = exit_pace(full, 0.7)
    back = sp.end + sp.pace * (full + 0.4) + 0.02
    assert np.array_equal(hooked(sp, back, hook), plain)
    sp.pace = 1.0
    assert not np.array_equal(hooked(sp, back, hook), plain)


@pytest.mark.parametrize("word", ["a", "extraordinariamentevolandoyviva"])
@pytest.mark.parametrize("family", FAMILY_WORDS)
def test_very_short_and_very_long_words_do_not_break_a_family(family, word):
    sp = spot(family, word, 40.0, seconds=0.2 if len(word) == 1 else 8.0)
    surface = skia.Surface(1100, 300)
    canvas = surface.getCanvas()
    canvas.translate(40, 180)
    fx = LetterFx()
    hook = {"photo": fx.develop, "liquid": fx.pour, "flight": fx.soar}.get(family)
    for t in (0.9, 1.0, 1.1, sp.end, sp.end + 0.5, sp.end + 2.0):
        fx.draw(canvas, sp, t, (200, 220, 255), 1.0)
        for i, (x, _) in enumerate(sp.letters):
            if hook:
                hook(canvas, sp, i, x, 0.0, (255, 255, 255), 1.0, t, 1.0)


@pytest.mark.parametrize("family", ["leaf", "liquid", "flight"])
def test_the_density_dial_thins_a_family(family):
    def lit(density):
        previous = config.set_fx(config.with_fx(letter_density=density))
        try:
            surface = skia.Surface(420, 300)
            surface.getCanvas().clear(skia.ColorTRANSPARENT)
            surface.getCanvas().translate(40, 180)
            for t in (2.2, 3.3):
                LetterFx().draw(surface.getCanvas(), spot(family, "AGUA"), t, (200, 220, 255), 1.0)
            return int(surface.makeImageSnapshot().toarray()[..., 3].astype(int).sum())
        finally:
            config.set_fx(previous)

    assert lit(0.0) < lit(1.0)
