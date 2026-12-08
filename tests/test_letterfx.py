"""Chroma letter effects: light and matter drawn on the featured word."""
import numpy as np
import pytest
import skia

from marea import diskcache
from marea.demo_cover import demo_cover
from marea.engine.engine import Params
from marea.model.chroma import ChromaOptions
from marea.model.lyrics import Line, Lyrics, Syllable
from marea.render import atmosphere, cloudform
from marea.render.atmosphere import Glint
from marea.render.chroma import ChromaRenderer
from marea.render.letterfx import BLOOD_WORDS, PURGE, RECIPES, LetterFx, Spot, outline_points, recipe_for, standard_recipe, strike
from marea.render.scene import Scene
from marea.render.text import FONTS, Fonts
from marea.wordfx.plan import build_plan

SIZE = (360, 640)


def spot(recipe, text="SANGRE", size=200.0):
    fonts = Fonts()
    font = fonts.font(size)
    step = fonts.text(text, size)[1] / len(text)
    return Spot(text, size, font, 0.0, step * len(text), -0.86 * size, 0.0, tuple((step * i, step) for i in range(len(text))), 1.0, 3.0, 7, recipe,
                windows=tuple((1.0 + 0.2 * i, 0.8) for i in range(len(text))), colors=((200, 40, 40), (255, 255, 255)))


def draw(sp, t, strength=1.0, transparent=True):
    surface = skia.Surface(*SIZE)
    surface.getCanvas().clear(skia.ColorTRANSPARENT if transparent else skia.ColorSetRGB(22, 72, 216))
    canvas = surface.getCanvas()
    canvas.translate(20, 400)
    LetterFx().draw(canvas, sp, t, (255, 200, 200), strength)
    return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)


@pytest.mark.parametrize("recipe", ["glint", "bead", "drip", "neon_heart", "fire_heart", "soft_heart", "ember", "wisp", "ash", "wash", "dust", "wind", "sky", "sun", "night", "leaf", "photo", "liquid", "flight"])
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
    assert set(RECIPES.values()) <= {"neon_heart", "ember", "bead", "glint", "wisp"}
    assert [recipe_for("x", "love", cats) for cats in (("love",), ("love", "desire"), ("tenderness",))] == ["neon_heart", "fire_heart", "soft_heart"]


@pytest.mark.parametrize("recipe", ["ember", "glint", "neon_heart", "fire_heart", "soft_heart", "sky", "sun", "night", "leaf", "photo", "liquid", "flight"])
def test_flying_effects_wait_for_their_letter_to_be_sung(recipe):
    late = spot(recipe)
    late.windows = ((2.5, 0.4),) * len(late.text)  # the word began at 1.0 but its letters are sung from 2.5
    assert not draw(late, 2.2)[..., 3].any()
    assert any(draw(late, t)[..., 3].any() for t in (2.58, 2.7, 2.9))


def test_a_burning_heart_is_hollow():
    surface = skia.Surface(200, 200)
    surface.getCanvas().clear(skia.ColorTRANSPARENT)
    Glint().heart(surface.getCanvas(), 100, 110, 60, "fire", (255, 120, 30), 1.0, t=0.4, seed=3)
    alpha = surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)[..., 3]
    assert alpha[132:142, 96:104].max() < 90 and alpha.max() > 200


def ignite_all(canvas, sp, t):
    fx = LetterFx()
    for i, (x, _) in enumerate(sp.letters):
        fx.ignite(canvas, sp, i, x, 0.0, t, 1.0)


def test_a_letter_catches_fire_only_when_its_syllable_ends():
    def burn(sp, t):
        surface = skia.Surface(*SIZE)
        surface.getCanvas().clear(skia.ColorTRANSPARENT)
        surface.getCanvas().translate(20, 400)
        ignite_all(surface.getCanvas(), sp, t)
        return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)[..., 3]

    sp = spot("ember", "II", 120.0)
    sp.letters, sp.ends = ((0.0, 60.0), (220.0, 60.0)), (1.5, 2.5)
    assert not burn(sp, 1.45).any()
    first = burn(sp, 2.0)
    assert first[:, :150].any() and not first[:, 200:].any()
    assert burn(sp, 2.8)[:, 200:].any()
    assert not burn(sp, 20.0).any()


def test_a_love_word_wears_a_shorter_pink_aura_than_a_fire_word():
    def burn(recipe):
        sp = spot(recipe, "I", 200.0)
        sp.letters, sp.ends = ((100.0, 60.0),), (1.2,)
        surface = skia.Surface(*SIZE)
        surface.getCanvas().clear(skia.ColorTRANSPARENT)
        surface.getCanvas().translate(20, 400)
        ignite_all(surface.getCanvas(), sp, 2.0)
        return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType).astype(int)

    fire, aura = burn("ember"), burn("neon_heart")
    top = lambda px: np.nonzero((px[..., 3] > 60).any(axis=1))[0].min()  # noqa: E731
    assert top(aura) > top(fire) + 20 and aura[..., 3].sum() < fire[..., 3].sum()
    lit = aura[aura[..., 3] > 60]
    assert lit[:, 2].mean() > lit[:, 1].mean() + 20  # pink: more blue than green


def test_tenderness_burns_gold_not_orange_and_its_heart_stays_open():
    def heart(style):
        surface = skia.Surface(200, 200)
        surface.getCanvas().clear(skia.ColorSetRGB(0, 0, 0))
        Glint().heart(surface.getCanvas(), 100, 120, 55, style, (255, 214, 150), 1.0, t=0.4, seed=3)
        return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType).astype(int)[..., :3]

    gold, love = heart("soft"), heart("fire")
    lit = lambda px: px[px[..., 0] > 90].mean(axis=0)  # noqa: E731
    assert lit(gold)[1] / lit(gold)[0] > 0.72  # much green beside the red: yellow gold
    assert lit(love)[2] > lit(love)[1] + 20  # love's burning heart is pink: more blue than green
    assert gold[138:146, 96:104].max() < 110


def test_a_queued_flame_is_the_same_as_one_built_on_demand():
    font = Fonts().font(100.0)

    def pixels(wait_first):
        atmosphere._LOOPS.clear()
        if not wait_first:
            assert atmosphere.letter_fire(font, "A", wait=False) is None  # queued: the song opens without waiting
        return atmosphere.letter_fire(font, "A").frames[3].toarray()

    assert np.array_equal(pixels(True), pixels(False))
    assert atmosphere.letter_fire(font, " ") is None
    assert atmosphere.letter_fire(font, "A").frames[3].toarray()[-1, :, 3].max() == 0  # the halo dies inside the frame


@pytest.mark.parametrize("heart", [False, True])
def test_a_flame_read_back_from_disk_is_the_one_computed(tmp_path, monkeypatch, heart):
    monkeypatch.setattr(diskcache, "root", lambda: tmp_path)
    font = Fonts().font(100.0)

    def build():
        atmosphere._LOOPS.clear()  # as in a new run of the app
        return atmosphere.heart_loop("soft") if heart else atmosphere.letter_fire(font, "A")

    first = build()
    (file,) = (tmp_path / "fire").iterdir()  # one file, and no leftover of the writing
    with monkeypatch.context() as patch:
        patch.setattr(atmosphere, "_burn", lambda *a: pytest.fail("computed again"))
        stored = build()
    assert stored.box == first.box and stored.pad == first.pad
    for a, b in zip(first.frames + first.bloom, stored.frames + stored.bloom, strict=True):
        assert np.array_equal(a.toarray(), b.toarray())
    file.write_bytes(b"not a flame")
    assert np.array_equal(build().frames[0].toarray(), first.frames[0].toarray())  # damaged: computed and saved again
    assert file.stat().st_size > 1000


def test_a_tender_word_sheds_gold_glitter():
    sp = spot("soft_heart", "TERNURA", 120.0)
    plain = LetterFx()
    plain._glitter = lambda *a: None
    surface = lambda fx: (lambda s: (s.getCanvas().clear(0), s.getCanvas().translate(20, 400), fx.draw(s.getCanvas(), sp, 2.2, (255, 214, 150), 1.0),  # noqa: E731
                                     s.makeImageSnapshot().toarray())[-1])(skia.Surface(*SIZE))
    assert not np.array_equal(surface(LetterFx()), surface(plain))


def test_every_mood_sheds_its_ink_its_own_way():
    assert set(PURGE) == set(RECIPES) and set(PURGE.values()) == {"ash", "wash", "dust", "wind"}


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


def test_the_standard_style_borrows_the_flying_effects():
    cases = {("fire",): "ember", ("anger.rage",): "ember", ("love",): "neon_heart", ("love", "longing", "desire"): "fire_heart",
             ("tenderness",): "soft_heart", ("love", "fire"): "fire_heart", ("celestial",): "glint", ("water",): None, ("cloud",): "cloud", (): None}
    assert {c: standard_recipe(c) for c in cases} == cases


@pytest.mark.parametrize("word", ["fuego", "amor", "estrella"])
def test_standard_scene_draws_the_effect_and_stays_seek_safe(word, monkeypatch):
    ly = Lyrics([Line(1000, 3600, syllables=[Syllable(word, 1000, 3300)])])
    plan = build_plan(ly, track_id="standard-fx")
    make = lambda **kw: Scene(ly, demo_cover(), SIZE, wordfx=plan, **kw)  # noqa: E731
    px = lambda scene, t: scene.snapshot(t).toarray(colorType=skia.kRGBA_8888_ColorType)  # noqa: E731
    moving = make()
    expected = px(moving, 2200)
    assert np.array_equal(px(make(), 2200), expected)
    plain = make()
    monkeypatch.setattr(plain._letterfx, "draw", lambda *a: None)
    assert not np.array_equal(px(plain, 2200), expected)
    calls = []
    still = make(params=Params(reduce=True))
    monkeypatch.setattr(still._letterfx, "draw", lambda *a: calls.append(a))
    px(still, 2200)
    assert not calls  # reduced motion keeps WordFX's own quiet particles


def cloud(valence=0.0):
    sp = spot("cloud", "NUBE", 70.0)
    sp.windows, sp.valence = ((1.0, 0.2), (1.2, 0.2), (2.0, 0.2), (2.2, 0.2)), valence
    return sp


def morph(sp, t, strength=1.0):
    """The word drawn as the renderers do it: each letter deformed, or its plain glyph while its syllable is not sung."""
    surface = skia.Surface(*SIZE)
    canvas = surface.getCanvas()
    canvas.clear(skia.ColorTRANSPARENT)
    canvas.translate(20, 400)
    fx = LetterFx()
    for i, (x, _) in enumerate(sp.letters):
        if not fx.morph(canvas, sp, i, x, 0.0, (255, 255, 255), 1.0, t, strength):
            canvas.drawString(sp.text[i], x, 0.0, sp.font, skia.Paint(AntiAlias=True, Color=skia.ColorWHITE))
        fx.weather(canvas, sp, i, x, 0.0, t, strength)
    return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)


def two_syllables(valence=0.0):
    sp = cloud(valence)
    sp.ends = (1.8, 1.8, 2.8, 2.8)
    return sp


def test_a_cloud_field_is_computed_once_and_read_back_from_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(diskcache, "root", lambda: tmp_path)
    monkeypatch.setattr(cloudform, "_FIELDS", {})
    computed = cloudform.glyph_field(Fonts().font(200.0), "n")
    monkeypatch.setattr(cloudform, "_distances", lambda path: pytest.fail("it was already computed"))
    assert cloudform.glyph_field(Fonts().font(80.0), "n") is computed  # another renderer, another size: the same field
    cloudform._FIELDS.clear()  # another run
    stored = cloudform.glyph_field(Fonts().font(80.0), "n")
    assert list(tmp_path.glob("cloud/*.npz")) and stored[1] == computed[1] and stored[2] == computed[2]
    assert np.array_equal(stored[0].toarray(), computed[0].toarray())


def test_each_syllable_of_a_cloud_word_deforms_when_it_is_sung():
    plain, early = morph(two_syllables(), 0.9)[..., 3], morph(two_syllables(), 1.9)[..., 3]
    second = int(20 + cloud().letters[2][0] + 20)
    assert np.array_equal(early[:, second:], plain[:, second:])  # the second syllable is still its plain letters
    assert (early[:, :second] > 127).sum() > 1.1 * (plain[:, :second] > 127).sum()  # the first one swelled
    later = morph(two_syllables(), 2.8)[..., 3]
    assert (later[:, second:] > 127).sum() > 1.1 * (plain[:, second:] > 127).sum()
    assert np.array_equal(morph(two_syllables(), 2.8), morph(two_syllables(), 2.8))
    assert np.array_equal(morph(two_syllables(), 2.8, strength=0.0)[..., 3], plain)
    assert recipe_for("nube", "freedom", ("cloud",)) == "cloud"


def test_a_deformed_letter_is_still_its_letter():
    plain, done = morph(two_syllables(), 0.9)[..., 3] > 127, morph(two_syllables(), 3.0)[..., 3] > 127
    assert (plain & done).sum() > 0.9 * plain.sum()  # the strokes are still there
    assert (plain & done).sum() > 0.5 * done.sum()  # and they are still most of the shape


def test_a_cloud_takes_the_feeling_of_its_word():
    def warmth(valence):
        px = morph(two_syllables(valence), 3.0).astype(float)
        inked = px[px[..., 3] > 200]
        return (inked[:, 0] - inked[:, 2]).mean()

    assert warmth(0.7) > warmth(0.0) + 30  # sunlit
    flashes = [t / 100 for t in range(1, 900) if strike(cloud(-0.6), (t - 1) / 100)[0] <= 0.5 < strike(cloud(-0.6), t / 100)[0]]
    assert flashes and all(sum(1 for b in flashes if a <= b < a + 1.0) <= 3 for a in flashes)  # never a strobe
    assert max(flashes) <= cloud().end - cloud().begin + 0.3  # no new strike once the word is over
    sad, strike_at = two_syllables(-0.6), cloud().begin + flashes[0]
    assert not np.array_equal(morph(sad, strike_at), morph(sad, strike_at - 0.2))


def test_a_held_syllable_deforms_as_one_in_the_standard_style(monkeypatch):
    ly = Lyrics([Line(1000, 4000, syllables=[Syllable("nu", 1000, 1500), Syllable("be", 1500, 3500)])])
    spots, real = [], LetterFx.morph
    monkeypatch.setattr(LetterFx, "morph", lambda self, canvas, spot, *a, **kw: spots.append(spot) or real(self, canvas, spot, *a, **kw))
    Scene(ly, demo_cover(), SIZE, wordfx=build_plan(ly, track_id="cloud")).snapshot(2500)
    assert spots[0].ends == (1.5, 1.5, 3.5, 3.5)


@pytest.mark.parametrize("renderer", ["standard", "chroma"])
def test_both_styles_deform_a_cloud_word(renderer, monkeypatch):
    ly = Lyrics([Line(1000, 3600, syllables=[Syllable("nube", 1000, 3300)])])
    plan = build_plan(ly, track_id="cloud")
    drawn, real = [], LetterFx.morph
    monkeypatch.setattr(LetterFx, "morph", lambda self, *a, **kw: drawn.append(real(self, *a, **kw)) or drawn[-1])
    if renderer == "standard":
        Scene(ly, demo_cover(), SIZE, wordfx=plan).snapshot(2200)
    else:
        ChromaRenderer(ly, SIZE, ChromaOptions(transparent=True), plan).draw(skia.Surface(*SIZE).getCanvas(), 2.0)
    assert True in drawn


def test_the_verse_tells_a_cloud_how_to_feel():
    def feeling(text):
        words = text.split()
        sy = [Syllable(w, 1000 + 400 * i, 1350 + 400 * i, word_end=True) for i, w in enumerate(words)]
        return build_plan(Lyrics([Line(1000, 1000 + 400 * len(words), syllables=sy)]), track_id="v").feeling(0, 1.0)

    assert feeling("nube triste y sola llorando") <= -0.2 and feeling("nube feliz de alegria") >= 0.2
    assert -0.2 < feeling("mi nube blanca") < 0.2


def test_sky_sun_and_night_words_are_known_by_the_word_itself():
    cases = {"CIELO,": "sky", "¿días?": "sky", "SOL": "sun", "noches…": "night", "Noche": "night", "solo": None}
    assert {w: recipe_for(w, "celestial") for w in cases if cases[w]} == {w: r for w, r in cases.items() if r}
    assert {w: standard_recipe((), w) for w in cases} == cases
    assert recipe_for("solo", "loneliness") == "wisp" and recipe_for("sangre", "anger") == "drip"


@pytest.mark.parametrize("recipe", ["sky", "sun", "night"])
def test_a_painted_letter_waits_to_be_sung_and_takes_its_colors(recipe):
    sp = spot(recipe, "I", 200.0)

    def paint(t, **kw):
        surface = skia.Surface(*SIZE)
        surface.getCanvas().clear(skia.ColorTRANSPARENT)
        surface.getCanvas().translate(20, 400)
        done = LetterFx().paint(surface.getCanvas(), sp, 0, 0.0, 0.0, (230, 230, 230), 1.0, t, 1.0, **kw)
        px = surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType).astype(int)
        return done, px[px[..., 3] > 250][:, :3].mean(axis=0) if done else None

    assert paint(0.9) == (False, None)
    (_, born), (_, settled) = paint(1.07), paint(3.5)
    if recipe == "sun":
        assert born.min() > 245 and settled[0] - settled[2] > 120  # white light, then yellow
    elif recipe == "night":
        assert born.min() > 245 and settled[2] - settled[0] > 60  # a white flash, then blue
    else:
        assert settled[0] - settled[2] > 60  # a sunset is warm on the whole
    assert paint(3.5, light=True)[1].sum() < settled.sum()  # deeper on a light background


@pytest.mark.parametrize("renderer", ["standard", "chroma"])
@pytest.mark.parametrize("word", ["cielo", "días", "sol", "noche", "noches"])
def test_both_styles_paint_a_sky_word(renderer, word, monkeypatch):
    ly = Lyrics([Line(1000, 3600, syllables=[Syllable(word, 1000, 3300)])])
    plan = build_plan(ly, track_id="sky")
    drawn, real = [], LetterFx.paint
    monkeypatch.setattr(LetterFx, "paint", lambda self, *a, **kw: drawn.append(real(self, *a, **kw)) or drawn[-1])
    if renderer == "standard":
        Scene(ly, demo_cover(), SIZE, wordfx=plan).snapshot(2000)
    else:
        ChromaRenderer(ly, SIZE, ChromaOptions(transparent=True), plan).draw(skia.Surface(*SIZE).getCanvas(), 2.0)
    assert True in drawn



def test_a_held_sun_word_burns_letter_by_letter_before_it_ends():
    sp = spot("sun", "SOL", 120.0)
    sp.ends = (3.0,) * 3  # one held syllable

    def burnt(t):
        surface = skia.Surface(*SIZE)
        surface.getCanvas().clear(skia.ColorTRANSPARENT)
        surface.getCanvas().translate(20, 400)
        ignite_all(surface.getCanvas(), sp, t)
        return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)[..., 3].any()

    assert not burnt(1.3) and burnt(1.6)
