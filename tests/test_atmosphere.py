"""Chroma atmosphere: semantic sky, glitch, VHS, cracks, and the editor tab that drives them."""
from dataclasses import replace

import numpy as np
import pytest
import skia
from PySide6.QtGui import QColor

from marea.model.chroma import AtmosphereOptions, ChromaOptions
from marea.model.lyrics import Line, Lyrics, Syllable
from marea.project import load_project_file, save_project
from marea.render import glitch
from marea.render.atmosphere import PRESETS, Atmosphere, detect_mood, heart_style
from marea.render.chroma import ChromaRenderer
from marea.render.intensity import Intensity
from marea.wordfx.anim import hash01
from marea.wordfx.plan import build_plan

BLUE = (22, 72, 216)
SIZE = (270, 480)


def lyrics_of(*words):
    return Lyrics([Line(1000 + 4000 * i, 4500 + 4000 * i, syllables=[Syllable(w, 1000 + 4000 * i, 4300 + 4000 * i)]) for i, w in enumerate(words)])


@pytest.fixture
def lyrics():
    return Lyrics([Line(1000, 3000, syllables=[Syllable("Hello", 1000, 2000, True), Syllable("world", 2000, 3000)])])


def frame(r, t, size=SIZE):
    surface = skia.Surface(*size)
    r.draw(surface.getCanvas(), t)
    return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)


def renderer(ly, plan=None, size=SIZE, **atmosphere):
    transparent = atmosphere.pop("transparent", False)
    reduced = atmosphere.pop("reduced", False)
    return ChromaRenderer(ly, size, ChromaOptions(atmosphere=AtmosphereOptions(**atmosphere), transparent=transparent, reduced=reduced), plan)


# ---------------- model & detection ----------------
def test_options_roundtrip_and_reject_garbage():
    a = AtmosphereOptions(enabled=True, mood="fire", seed=42, fx=("rain", "dust"), star_color=(1, 2, 3), glitch="custom", glitch_spans=((61.5, 90.0, 0.7),), vhs=True)
    assert AtmosphereOptions.from_project(a.to_dict()) == a
    junk = AtmosphereOptions.from_project({"mood": "x", "seed": -3, "density": "a", "fx": ["nope", "dust"], "glitch": 5, "star_color": [1, 2]})
    assert (junk.mood, junk.seed, junk.density, junk.fx, junk.glitch, junk.star_color) == ("auto", 0, 0.5, ("dust",), "off", None)
    assert AtmosphereOptions.from_project(None) == AtmosphereOptions()


@pytest.mark.parametrize("words,mood", [(("amor", "desire", "tenderness"), "love"), (("fire", "scream", "burn"), "fire"),
                                        (("sadness", "tears", "loss"), "rain")])
def test_mood_is_detected_from_the_lyrics(words, mood):
    ly = lyrics_of(*words)
    plan = build_plan(ly, track_id="mood")
    reading = detect_mood(plan)
    assert reading.top == mood or mood in list(reading.scores)[:2], reading
    assert detect_mood(plan) == reading  # deterministic


def test_no_plan_or_no_matches_is_stellar():
    assert detect_mood(None).top == "stellar"
    assert detect_mood(build_plan(lyrics_of("xyzzy", "qwerty"), track_id="none")).top == "stellar"
    assert all(len(p.fx) >= 2 for p in PRESETS.values())


# ---------------- sky ----------------
def test_the_sky_adds_light_but_never_replaces_the_background(lyrics):
    base, sky = frame(renderer(lyrics), 20.0), frame(renderer(lyrics, enabled=True), 20.0)
    assert not np.array_equal(base, sky)
    assert np.all(base[..., :3] == BLUE)
    assert np.mean(np.all(sky[..., :3] == BLUE, axis=2)) > 0.9  # the color you picked is still what you see


def test_disabled_atmosphere_changes_nothing(lyrics):
    assert np.array_equal(frame(renderer(lyrics), 1.5), frame(renderer(lyrics, glitch="off", vhs=False, enabled=False, seed=5), 1.5))


def test_frames_depend_only_on_the_timestamp_with_everything_on(lyrics):
    on = dict(enabled=True, vhs=True, glitch="custom", glitch_spans=((0.0, 100.0, 1.0),), seed=7)
    expected = frame(renderer(lyrics, **on), 2.4)
    played = renderer(lyrics, **on)
    for prior in (0.0, 1.0, 9.5, 2.0, 0.5, 2.4):
        frame(played, prior)
    assert np.array_equal(frame(played, 2.4), expected)


def test_same_seed_same_sky_other_seed_other_sky(lyrics):
    a, b = frame(renderer(lyrics, enabled=True, seed=11), 20.0), frame(renderer(lyrics, enabled=True, seed=11), 20.0)
    assert np.array_equal(a, b)
    assert not np.array_equal(a, frame(renderer(lyrics, enabled=True, seed=12), 20.0))
    assert not np.array_equal(frame(renderer(lyrics, enabled=True), 20.0), frame(renderer(lyrics_of("other", "song"), enabled=True), 20.0))  # auto seed


def test_sky_and_vhs_move_but_reduced_motion_freezes_them(lyrics):
    on = dict(enabled=True, vhs=True)
    assert not np.array_equal(frame(renderer(lyrics, **on), 20.0), frame(renderer(lyrics, **on), 21.3))
    calm = renderer(lyrics, reduced=True, **on)
    assert np.array_equal(frame(calm, 20.0), frame(calm, 21.3))


def test_alpha_exports_have_no_background_decoration(lyrics):
    plain = frame(renderer(lyrics, transparent=True), 20.0)
    decorated = frame(renderer(lyrics, transparent=True, enabled=True, vhs=True), 20.0)
    assert np.array_equal(plain, decorated) and plain[..., 3].max() == 0


def test_custom_star_color_is_used(lyrics):
    red = frame(renderer(lyrics, enabled=True, star_color=(255, 40, 40), density=1.0, intensity=1.0, fx=()), 2.5)
    assert np.any((red[..., 0] > 200) & (red[..., 1] < 120) & (red[..., 2] < 120))


def test_every_mood_and_effect_draws_without_errors(lyrics):
    for mood in PRESETS:
        frame(renderer(lyrics, enabled=True, mood=mood, intensity=1.0), 5.0)
    frame(renderer(lyrics, enabled=True, fx=tuple(("sparkles", "shooting", "embers", "rain", "bokeh", "aurora", "orbits", "wind", "dust", "pulse"))), 12.0)


# ---------------- dynamic sky ----------------
def sky_of(ly, plan=None, **kw):
    r = renderer(ly, plan, enabled=True, seed=3, **kw)
    return r._atmosphere


def ink(atm, method, t, *args):
    surface = skia.Surface(*SIZE)
    surface.getCanvas().clear(skia.ColorTRANSPARENT)
    getattr(atm, method)(surface.getCanvas(), t, (255, 255, 255), *args)
    return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)[..., 3]


def test_a_star_is_born_with_each_sung_line_and_the_constellation_grows():
    atm = sky_of(lyrics_of("alpha", "beta", "gamma", "delta"), fx=())
    assert list(atm.births) == pytest.approx([0.85 + 4 * i for i in range(4)])
    assert atm.edges == [(0, 1), (1, 2), (2, 3)]
    amounts = [int((ink(atm, "_constellation", t, 0.5) > 0).sum()) for t in (0.5, 1.5, 5.9, 9.9, 13.9)]  # one more star (and line) each time
    assert amounts[0] == 0 and amounts == sorted(set(amounts))
    assert int((ink(atm, "_constellation", 20.0, 0.5) > 0).sum()) > amounts[1]  # the finished constellation stays


def test_a_repeated_line_is_linked_to_its_first_star_and_makes_it_brighter():
    atm = sky_of(lyrics_of("alpha", "beta", "alpha", "alpha"))
    assert (0, 2) in atm.edges and (0, 3) in atm.edges and (1, 2) not in atm.edges
    assert atm.reps[0] == 2 and atm.reps[1] == 0
    assert np.hypot(atm.sx[2] - atm.sx[0], atm.sy[2] - atm.sy[0]) < 0.12 * min(SIZE)


def test_the_same_lyrics_draw_the_same_constellation_whatever_the_order_of_seeking():
    a, b = sky_of(lyrics_of("a", "b", "c")), sky_of(lyrics_of("a", "b", "c"))
    for t in (9.0, 1.0, 5.0):
        ink(a, "_constellation", t, 0.5)
    assert np.array_equal(a.sx, b.sx) and np.array_equal(ink(a, "_constellation", 6.0, 0.5), ink(b, "_constellation", 6.0, 0.5))


def test_the_ambient_stars_follow_the_song_intensity():
    atm = sky_of(lyrics_of("alpha"), density=1.0)
    calm, loud = (int((ink(atm, "_stars", 5.0, e) > 0).sum()) for e in (0.0, 1.0))
    assert 0 < calm < loud


def test_a_jump_in_intensity_fires_a_shockwave():
    ly = Lyrics([Line(1000 * i, 1000 * i + 900, syllables=[Syllable("la", 1000 * i, 1000 * i + 900)]) for i in range(40)])
    plan = replace(build_plan(ly, track_id="rise"), rms=np.repeat(np.array([0.1] * 10 + [0.95] * 30, np.float32), 100), rms_rate=100)
    atm = sky_of(ly, plan, fx=())
    assert len(atm.rise_times) == 1
    start = atm.rise_times[0]
    assert ink(atm, "_shockwaves", start + 0.6, (255, 255, 255)).any() and not ink(atm, "_shockwaves", start + 5.0, (255, 255, 255)).any()


@pytest.mark.parametrize("effect,total,minimum", [("rain", 70, 0.30), ("embers", 36, 0.35)])
def test_weather_density_has_no_integer_step(effect, total, minimum):
    sky = Atmosphere(AtmosphereOptions(fx=(effect,)), SIZE, 17, "rain")
    draw = getattr(sky, f"_fx_{effect}")
    threshold = (20 / total - minimum) / (1.0 - minimum) if effect == "embers" else (40 / total - minimum) / (1.0 - minimum)

    def weather(energy, t):
        surface = skia.Surface(*SIZE)
        draw(surface.getCanvas(), t, (190, 220, 255), energy)
        return surface.makeImageSnapshot().toarray()

    for t in (0.25, 0.75, 1.4):
        assert np.array_equal(weather(threshold - 1e-6, t), weather(threshold + 1e-6, t))
    assert weather(1.0, 0.75)[..., 3].sum() > weather(0.0, 0.75)[..., 3].sum()


def test_shooting_star_keeps_the_energy_of_its_birth():
    seed = next(seed for seed in range(20) if hash01(seed, 141, 0) > 0.25)
    intensity = Intensity([1.0] * 3 + [0.0] * 25, "audio")
    sky = Atmosphere(AtmosphereOptions(fx=("shooting",)), SIZE, seed, "stellar", intensity=intensity)
    sky.p["shooting"] = (np.array([10.0, 10.0, 10.0]), np.array([0.0, 2.0, 4.0]))

    def shooting(t):
        surface = skia.Surface(*SIZE)
        sky._fx_shooting(surface.getCanvas(), t, (190, 220, 255), intensity.at(t))
        return surface.makeImageSnapshot().toarray()

    assert intensity.at(0.3) == 0.0 and shooting(0.3)[..., 3].any()
    assert not np.array_equal(shooting(0.3), shooting(0.45))
    assert not shooting(1.0)[..., 3].any()


def test_reduced_motion_shows_the_whole_constellation_still():
    ly = lyrics_of("a", "b", "c")
    calm = renderer(ly, reduced=True, enabled=True, seed=3)
    atm = calm._atmosphere
    assert int((ink(atm, "_constellation", float("inf"), 0.5) > 0).sum()) > 0


# ---------------- glitch ----------------
def test_glitch_only_tears_inside_its_spans(lyrics):
    base = renderer(lyrics)
    glitched = renderer(lyrics, glitch="custom", glitch_spans=((1.5, 3.0, 1.0),))
    assert np.array_equal(frame(base, 1.2), frame(glitched, 1.2))
    burst = next(t for t in np.arange(1.5, 3.0, 1 / 24) if glitch.burst_frame(glitched._seed, float(t), 1.0, 0.5) is not None)
    assert not np.array_equal(frame(base, float(burst)), frame(glitched, float(burst)))
    assert np.array_equal(frame(base, 20.0), frame(glitched, 20.0))  # outside every span (and nothing is sung)
    assert glitched._glitch_amount(1.4) is None and glitched._glitch_amount(2.0) == 1.0 and glitched._glitch_amount(3.0) is None


def test_the_span_amount_scales_the_tearing():
    soft = glitch.layout((270, 480), (50, 400), 7, 3, 0.1)
    hard = glitch.layout((270, 480), (50, 400), 7, 3, 1.0)
    assert max(abs(b[2]) for b in hard[0]) > max(abs(b[2]) for b in soft[0]) and hard[1] > soft[1]


def test_auto_glitch_follows_the_songs_loud_stretches():
    ly = Lyrics([Line(1000 * i, 1000 * i + 900, syllables=[Syllable("la", 1000 * i, 1000 * i + 900)]) for i in range(40)])
    plan = replace(build_plan(ly, track_id="peak"), rms=np.repeat(np.array([0.1] * 10 + [0.95] * 10 + [0.1] * 20, np.float32), 100), rms_rate=100)
    r = renderer(ly, plan, glitch="auto", glitch_amount=1.0)
    (start, end, amount), = r._glitch_spans
    assert 8.5 < start < 11.5 and 18.5 < end < 21.5 and 0.5 < amount <= 1.0
    assert renderer(ly, plan, glitch="off")._glitch_spans == () and renderer(ly, plan, glitch="auto", reduced=True)._glitch_spans == ()
    assert renderer(ly, plan, glitch="custom")._glitch_spans == ()


def test_glitch_also_tears_alpha_exports(lyrics):
    glitched = renderer(lyrics, transparent=True, glitch="custom", glitch_spans=((0.0, 100.0, 1.0),))
    burst = next(t for t in np.arange(1.0, 3.0, 1 / 24) if glitch.burst_frame(glitched._seed, float(t), 1.0, 0.5) is not None)
    assert not np.array_equal(frame(renderer(lyrics, transparent=True), float(burst)), frame(glitched, float(burst)))


# ---------------- cracks & big words ----------------
def test_fragile_words_crack_open_before_they_fall():
    ly = lyrics_of("broken")
    plan = build_plan(ly, track_id="crack")
    r = ChromaRenderer(ly, SIZE, ChromaOptions(transparent=True), plan)
    word = r.cards[0].words[0]
    assert word.crack > 0
    r.draw(skia.Surface(*SIZE).getCanvas(), 2.0)  # lays the card out
    assert word.cracks and any(word.cracks)
    cracked = frame(r, 2.0)
    word.cracks = ()
    assert not np.array_equal(cracked, frame(r, 2.0))
    assert np.array_equal(frame(ChromaRenderer(ly, SIZE, ChromaOptions(transparent=True, semantic=0), plan), 20.0), np.zeros((480, 270, 4), np.uint8))
    plain = ChromaRenderer(lyrics_of("table"), SIZE, ChromaOptions(transparent=True), build_plan(lyrics_of("table"), track_id="crack"))
    assert plain.cards[0].words[0].crack == 0


def test_huge_words_are_not_cut_by_the_safe_area():
    ly = lyrics_of("AMOR")
    plan = build_plan(ly, track_id="big")
    size = (640, 360)
    real, open_ = (ChromaRenderer(ly, size, ChromaOptions(transparent=True), plan) for _ in range(2))
    for r in (real, open_):
        r._letterfx.draw = lambda *a, **k: None  # the letters themselves; effects such as motes may leave the safe area on purpose
    open_._clip = skia.Rect.MakeWH(*size)
    worst = 0
    for t in np.arange(1.0, 4.4, 1 / 15):
        a, b = (frame(r, float(t), size)[..., 3] for r in (real, open_))
        worst = max(worst, int(((b > 40) & (a <= 40)).sum()))
    assert worst < 400, worst


# ---------------- editor tab ----------------
@pytest.fixture
def editor(make_window, qapp):
    win = make_window()
    win.load_demo()
    qapp.processEvents()
    return win.editor


def test_tab_shows_only_in_chroma_and_edits_reach_preview_and_export(editor):
    tab = editor._atmosphere_tab
    assert not editor.tabs.isTabVisible(tab)
    editor.set_lyrics_mode("chroma")
    assert editor.tabs.isTabVisible(tab)
    ctl = editor._atmosphere
    ctl.cb_enabled.setChecked(True)
    ctl.cmb_glitch.setCurrentIndex(ctl.cmb_glitch.findData("custom"))
    ctl.cb_vhs.setChecked(True)
    assert editor.atmosphere.enabled and editor.atmosphere.glitch == "custom" and editor.atmosphere.vhs
    assert not ctl.timeline.isHidden()
    assert editor.preview.scene.chroma.atmosphere == editor.atmosphere == editor.build_job().chroma.atmosphere
    editor.set_lyrics_mode("standard")
    assert not editor.tabs.isTabVisible(tab)
    assert editor.build_job().chroma is None


def test_effects_colors_seed_and_reset(editor, monkeypatch):
    editor.set_lyrics_mode("chroma")
    ctl = editor._atmosphere
    ctl.cb_enabled.setChecked(True)
    ctl.cb_fx_auto.setChecked(False)
    ctl.fx_checks["rain"].setChecked(True)
    assert "rain" in editor.atmosphere.fx
    monkeypatch.setattr("marea.ui.editor.atmosphere_tab.QColorDialog.getColor", lambda *a, **k: QColor(10, 200, 100))
    ctl.color_buttons["star_color"].click()
    assert editor.atmosphere.star_color == (10, 200, 100) and "#0AC864" in ctl.color_buttons["star_color"].text()
    ctl.btn_dice.click()
    assert editor.atmosphere.seed > 0
    ctl.btn_reset.click()
    assert editor.atmosphere == AtmosphereOptions() and not ctl.cb_enabled.isChecked()


def test_atmosphere_is_saved_with_the_project_and_omitted_when_default(editor, tmp_path):
    editor.set_lyrics_mode("chroma")
    assert "chroma_atmosphere" not in editor.editor_state()
    chosen = AtmosphereOptions(enabled=True, mood="memory", seed=1234, glitch="custom", glitch_spans=((0.0, 30.0, 0.5),), vhs=True, fx=("orbits", "dust"))
    editor.set_atmosphere(chosen)
    path = save_project(editor.project, tmp_path / "sky.marea", editor.editor_state())
    project, state = load_project_file(path)
    editor.set_atmosphere(AtmosphereOptions())
    editor.set_project(project, state)
    assert editor.atmosphere == chosen
    assert editor._atmosphere.cb_vhs.isChecked() and editor._atmosphere.sp_seed.value() == 1234


def test_atmosphere_defaults_survive_a_new_song_and_restart_without_manual_spans(make_window):
    win = make_window("atmosphere.ini")
    win.load_demo()
    editor = win.editor
    editor.set_lyrics_mode("chroma")
    chosen = AtmosphereOptions(enabled=True, mood="memory", seed=258, intensity=0.72, fx=("rain", "dust"),
                               glitch="custom", glitch_spans=((1.0, 4.0, 0.7),), glitch_amount=0.32,
                               star_color=(24, 170, 240), fx_color=(147, 193, 226), echo=False, vhs=True)
    editor.set_atmosphere(chosen)
    shared = replace(chosen, glitch_spans=())
    win.load_demo()
    assert editor.atmosphere == shared
    assert editor.preview.scene.chroma.atmosphere == editor.build_job().chroma.atmosphere == shared

    editor._atmosphere.sp_seed.setValue(478)  # pending debounce when the user closes the window
    win.close()
    reopened = make_window("atmosphere.ini")
    reopened.load_demo()
    assert reopened.editor.atmosphere == replace(shared, seed=478)


def test_opening_existing_projects_and_editing_spans_does_not_replace_atmosphere_defaults(editor):
    shared = AtmosphereOptions(enabled=True, mood="rain", glitch="custom", echo=False)
    editor.set_atmosphere(shared)
    project = editor.project
    editor.set_project(project, {})
    assert editor.atmosphere == AtmosphereOptions()
    saved = AtmosphereOptions(mood="love", vhs=True, glitch="custom", glitch_spans=((1.0, 3.0, 0.5),))
    editor.set_project(project, {"chroma_atmosphere": saved.to_dict()})
    assert editor.atmosphere == saved
    editor.set_atmosphere(replace(saved, glitch_spans=((3.0, 5.0, 0.7),)))
    editor.set_project(project)
    assert editor.atmosphere == shared


def test_saving_applies_pending_atmosphere_settings_and_span_fields_together(editor):
    editor.set_lyrics_mode("chroma")
    editor.set_atmosphere(AtmosphereOptions(glitch="custom", glitch_spans=((1.0, 3.0, 0.5),)))
    ctl = editor._atmosphere
    ctl.timeline.select(0)
    ctl.sp_span_end.setValue(5.0)
    ctl.sp_seed.setValue(419)
    state = editor.editor_state()
    saved = AtmosphereOptions.from_project(state["chroma_atmosphere"])
    assert saved.seed == 419 and saved.glitch_spans == ((1.0, 5.0, 0.5),)
    editor.set_project(editor.project)
    assert editor.atmosphere == replace(saved, glitch_spans=())


def test_reset_remembers_factory_atmosphere_even_if_the_open_project_already_uses_it(editor):
    editor.set_lyrics_mode("chroma")
    editor.set_atmosphere(AtmosphereOptions(enabled=True, seed=589))
    editor.set_project(editor.project, {})
    editor._atmosphere.btn_reset.click()
    editor.set_project(editor.project)
    assert editor.atmosphere == AtmosphereOptions()


@pytest.mark.parametrize("words,style", [(("amor",), "neon"), (("deseo", "lujuria"), "fire"), (("ternura", "caricia"), "soft")])
def test_the_hearts_follow_the_kind_of_love(words, style):
    ly = lyrics_of(*words)
    assert heart_style(build_plan(ly, track_id="hearts")) == style
    frame(renderer(ly, build_plan(ly, track_id="hearts"), enabled=True, mood="love"), 2.0)
