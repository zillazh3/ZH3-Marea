"""Pliegue: seek-safe frames, sharp paper layout with creases between glyphs, safe edges per aspect and mode wiring."""
import numpy as np
import pytest
import skia

from marea.kinetic.presets import load_store
from marea.model.lyrics import Line, Lyrics, spread
from marea.model.pliegue import PliegueOptions
from marea.presets.schema import apply, capture
from marea.render.pliegue import PliegueRenderer, chorus_lines
from marea.render.scene import Scene
from marea.wordfx import songs
from marea.wordfx.contrast import contrast
from marea.wordfx.plan import build_plan

SIZES = [(270, 480), (320, 320), (480, 270)]
SPANISH = "¿Mañana? ¡Sí, corazón!"
LONG = "La canción que nunca termina de sonar en la ventana de mi habitación"


def song(*texts):
    return Lyrics([Line(1000 + i * 3000, 3500 + i * 3000, syllables=spread(text, 1000 + i * 3000, 3500 + i * 3000))
                   for i, text in enumerate(texts)])


def draw(renderer, t, size=(270, 480)):
    surface = skia.Surface(*size)
    renderer.draw(surface.getCanvas(), t)
    return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)


@pytest.mark.parametrize("t", [0.6, 1.1, 2.0, 3.9, 4.4])
def test_frames_depend_only_on_timestamp(t):
    ly = song(SPANISH, LONG)
    expected = draw(PliegueRenderer(ly, (270, 480), PliegueOptions()), t)
    played = PliegueRenderer(ly, (270, 480), PliegueOptions())
    for prior in (0.0, 5.0, 1.2, 8.0, t, 0.7):
        draw(played, prior)
    assert np.array_equal(draw(played, t), expected)


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("text", [SPANISH, LONG, "y", "Extraordinariamente"])
def test_creases_fall_between_glyphs_and_text_stays_inside_each_aspect(size, text):
    renderer = PliegueRenderer(song(text), size, PliegueOptions(transparent=True))
    frame = draw(renderer, 2.0, size)
    card = renderer.cards[0]
    for strip in card.strips:
        assert 2 <= len(strip.panels) <= 4
        for crease in strip.creases:
            # kerned pairs may overlap by a hair; a crease must never go through the body of a glyph
            assert not any(a + 0.04 * card.size < crease < b - 0.04 * card.size for a, b in strip.ink), (text, crease)
    ys, xs = np.nonzero(frame[..., 3] > 200)
    assert len(xs) > 200
    assert xs.min() > 0 and xs.max() < size[0] - 1 and ys.min() > 0 and ys.max() < size[1] - 1


def test_long_line_has_no_lone_word_and_every_word_once():
    renderer = PliegueRenderer(song(LONG), (1080, 1920), PliegueOptions())
    draw(renderer, 2.0)
    card = renderer.cards[0]
    texts = [word.text for word in card.words]
    rows = renderer._break(texts, card.size, (renderer.right - renderer.left) * 0.94 - 0.6 * card.size)
    assert " ".join(" ".join(texts[i:j]) for i, j in rows) == LONG
    assert all(j - i > 1 for i, j in rows)


def test_strip_starts_folded_is_flat_when_sung_and_leaves_afterwards():
    renderer = PliegueRenderer(song(SPANISH), (270, 480), PliegueOptions(transparent=True))
    draw(renderer, 2.0)
    card = renderer.cards[0]
    assert max(map(abs, renderer.fold_angles(card, 0, 3, card.enter))) > 1.0
    renderer._states.clear()
    assert max(map(abs, renderer.fold_angles(card, 0, 3, card.begin - 0.02))) < 0.15
    assert draw(renderer, 9.0)[..., 3].max() == 0


def test_text_contrast_survives_any_cover_color():
    for color in ((255, 230, 0), (10, 12, 90), (240, 240, 240), (200, 20, 40)):
        renderer = PliegueRenderer(song(SPANISH), (270, 480), PliegueOptions(palette=(color,)))
        assert contrast(renderer.ink, renderer.paper) >= 7.0


def test_kerning_tightens_known_pairs():
    renderer = PliegueRenderer(song(SPANISH), (270, 480), PliegueOptions())
    font = renderer.fonts.font(100)
    a, v = font.textToGlyphs("AV")
    assert renderer.kerning.pair(a, v) < 0


def test_scene_swaps_between_standard_chroma_and_pliegue():
    from marea.demo_cover import demo_cover

    scene = Scene(song(SPANISH), demo_cover(), (270, 480), chroma=PliegueOptions())
    assert isinstance(scene._chroma_renderer, PliegueRenderer)
    scene.set_chroma(None)
    assert scene._chroma_renderer is None


def test_paper_grain_boils_in_steps_and_reduced_motion_holds_still():
    moving = PliegueRenderer(song(SPANISH), (270, 480), PliegueOptions())
    still = PliegueRenderer(song(SPANISH), (270, 480), PliegueOptions(reduced=True))
    assert not np.array_equal(draw(moving, 9.0), draw(moving, 9.1))  # no lyrics on stage: facets and grain moved
    assert np.array_equal(draw(still, 9.0), draw(still, 9.1))


def test_editor_previews_and_exports_pliegue_with_the_chosen_format(make_window, qapp):
    window = make_window()
    window.load_demo()
    qapp.processEvents()
    editor = window.editor
    editor.settings.setValue("chroma/aspect", "1:1")  # Chroma's own aspect override must not apply to Pliegue
    editor.set_lyrics_mode("pliegue")
    assert isinstance(editor.preview.scene._chroma_renderer, PliegueRenderer)
    assert editor.preview._canvas == (1080, 1920) and editor.btn_format.isEnabled()
    assert editor.lyrics_mode_picker.currentData() == "pliegue"
    assert not editor.tabs.isTabVisible(editor._atmosphere_tab)
    job = editor.build_job()
    assert isinstance(job.chroma, PliegueOptions) and job.size == (1080, 1920) and job.moments is None
    assert job.chroma.palette  # the colors come from the cover
    editor.target_actions["png"].trigger()
    assert editor.build_job().chroma.transparent and editor.preview.scene.canvas_transparent
    editor.set_lyrics_mode("standard")
    assert editor.preview.scene._chroma_renderer is None and editor.build_job().chroma is None


def test_controls_presets_and_project_state(make_window, qapp):
    window = make_window()
    window.load_demo()
    qapp.processEvents()
    editor = window.editor
    editor.set_lyrics_mode("pliegue")
    tab = editor._pliegue
    assert editor.tabs.isTabVisible(editor._pliegue_tab)
    tab.sliders["pl_folds"].setValue(4)
    tab.sliders["pl_light"].setValue(40)
    tab.checks["pl_oleaje"].setChecked(False)
    tab.flush_pending()
    options = editor.preview.scene.chroma
    assert (options.folds, options.light_deg, options.oleaje_on) == (4, 40.0, False)

    saved = capture(*editor.look())
    assert saved["efectos"]["pl_folds"] == 4.0 and saved["efectos"]["pl_oleaje"] is False
    tab.sliders["pl_folds"].setValue(2)
    tab.flush_pending()
    editor.set_look(*apply(saved, *editor.look()))
    assert tab.sliders["pl_folds"].value() == 4

    editor.select_range(1, 2)
    tab.btn_mark.click()
    tab.btn_detect.click()
    assert tab.chorus is None
    tab.btn_mark.click()
    state = editor.editor_state()["pliegue"]
    assert {1, 2} <= set(state["chorus"])
    assert editor.build_job().chroma.chorus_lines == tuple(state["chorus"])
    tab.load({"chorus": ["x", -1, 3]})
    assert tab.chorus == (3,)


def semantic_song():
    texts = ["El agua cae sobre mi ciudad", "Tu amor es fuego en la noche", "Quiero volar lejos de aquí",
             "Vuelve a bailar conmigo con alegría", "Hasta que salga el sol",
             "Mi corazón no sabe olvidar", "Vuelve a bailar conmigo con alegría", "Hasta que salga el sol"]
    return Lyrics([Line(1000 + i * 3200, 3800 + i * 3200, syllables=spread(text, 1000 + i * 3200, 3800 + i * 3200))
                   for i, text in enumerate(texts)])


def plan_for(lyrics, overrides=()):
    return build_plan(lyrics, adapt_bg=False, kinetic_store=load_store(), kinetic_on_start=True, overrides=list(overrides))


def test_layers_toggle_independently_and_both_off_is_plain_pliegue():
    ly = semantic_song()
    plan = plan_for(ly)
    assert plan.kinetic, "the default category presets must reach Pliegue"
    full = PliegueRenderer(ly, (270, 480), PliegueOptions(), plan)
    words = [w for card in full.cards for w in card.words]
    assert any(w.behavior for w in words) and any(w.kin for w in words) and any(w.color for w in words)
    assert all(sum(w.hero for w in card.words) <= 1 for card in full.cards)
    off = PliegueOptions(semantic_on=False, oleaje_on=False)
    plain = PliegueRenderer(ly, (270, 480), off, plan)
    assert not any(w.behavior or w.kin or w.color for card in plain.cards for w in card.words)
    for t in (1.9, 5.0, 8.4):
        assert np.array_equal(draw(plain, t), draw(PliegueRenderer(ly, (270, 480), off, None), t))
    only_kinetic = PliegueRenderer(ly, (270, 480), PliegueOptions(semantic_on=False), plan)
    assert any(w.kin for card in only_kinetic.cards for w in card.words)
    assert not any(w.behavior for card in only_kinetic.cards for w in card.words)


def test_every_word_is_back_on_its_anchor_right_after_it_ends():
    ly = semantic_song()
    renderer = PliegueRenderer(ly, (270, 480), PliegueOptions(intensity=1.0), plan_for(ly))
    for card in renderer.cards:
        renderer._ready(card)
        for word in card.words:
            t = word.end + 1.05
            renderer._states.clear()
            for _, piece in word.pieces:
                poses = renderer._letter_poses(card, piece, t) or []
                assert all(abs(dx) < 1e-6 and abs(dy) < 1e-6 and abs(turn) < 1e-6 for dx, dy, turn, *_ in poses), word.text


def test_semantic_frames_stay_seek_safe():
    ly = semantic_song()
    plan = plan_for(ly)
    for t in (2.2, 5.3, 8.1, 10.0):
        expected = draw(PliegueRenderer(ly, (270, 480), PliegueOptions(), plan), t)
        played = PliegueRenderer(ly, (270, 480), PliegueOptions(), plan)
        for prior in (0.5, 12.0, 3.0, t - 0.4, 20.0):
            draw(played, prior)
        assert np.array_equal(draw(played, t), expected), t


def test_manual_word_override_switches_a_word_off():
    ly = semantic_song()
    plan = plan_for(ly, [songs.Override(line=0, word=1, disable=True)])
    renderer = PliegueRenderer(ly, (270, 480), PliegueOptions(), plan)
    word = renderer.cards[0].words[1]
    assert word.text == "agua" and word.behavior is None and word.color is None and word.kin is None


def test_chorus_is_detected_from_repeated_blocks_and_can_be_marked_by_hand():
    ly = semantic_song()
    assert chorus_lines(ly) == {3, 4, 6, 7}
    assert chorus_lines(ly, (1, 2, 99)) == {1, 2}
    auto = PliegueRenderer(ly, (270, 480), PliegueOptions())
    assert len(auto.sweeps) == 2 and auto.sweep_progress(sum(auto.sweeps[0]) / 2) == pytest.approx(0.5)
    for (start, end), card in zip(auto.sweeps, (c for c in auto.cards if c.line in (3, 6))):
        assert start < card.enter < end <= card.begin
    off = PliegueRenderer(ly, (270, 480), PliegueOptions(chorus_wave=False))
    assert off.sweeps == []
    chorus_card = next(card for card in auto.cards if card.chorus)
    assert auto.damping(chorus_card, chorus_card.begin) < 1.0 and off.damping(chorus_card, chorus_card.begin) == 1.0


def breaking(options=None, size=(270, 480)):
    """A line whose first word means breaking, so there is still line left after it tears."""
    ly = Lyrics([Line(1000, 5000, syllables=spread("Dolor que se queda en mi pecho", 1000, 5000))])
    return ly, PliegueRenderer(ly, size, options or PliegueOptions(transparent=True), plan_for(ly))


def test_one_word_per_line_tears_only_after_it_has_been_sung():
    ly = Lyrics([Line(1000, 5000, syllables=spread("tristeza y dolor sin miedo", 1000, 5000))])
    renderer = PliegueRenderer(ly, (270, 480), PliegueOptions(), plan_for(ly))
    card = renderer._ready(renderer.cards[0])
    assert card.torn is not None and card.torn.hero and [w for w in card.words if w.hero] == [card.torn]
    tear = card.tear
    assert tear.word is card.torn and tear.time > card.torn.end > tear.start > card.torn.begin
    assert not tear.torn(card.torn.end) and not tear.flying(card.torn.end) and tear.torn(tear.time + 9.0)
    assert tear.slit(card.torn.begin) == () and tear.slit((tear.start + tear.time) / 2)


@pytest.mark.parametrize("size", SIZES)
def test_tears_run_between_glyphs(size):
    _, renderer = breaking(size=size)
    card = renderer._ready(renderer.cards[0])
    strip = card.strips[card.tear.row]
    for line in card.tear.lines:
        for x, _ in line:
            assert not any(a + 0.06 * card.size < x < b - 0.06 * card.size for a, b in strip.ink)


def test_the_torn_word_leaves_a_hole_and_flight_is_seek_safe():
    ly, renderer = breaking()
    card = renderer._ready(renderer.cards[0])
    tear = card.tear
    flying = tear.time + 0.5
    expected = draw(renderer, flying)
    played = breaking()[1]
    for prior in (6.0, 0.2, flying, 3.0):
        draw(played, prior)
    assert np.array_equal(draw(played, flying), expected)

    def alpha_in_hole(t):
        frame = draw(renderer, t)
        x, y, scale = renderer._anchor(0, tear.row, t)
        zoom = renderer.camera(t, 0)
        px = renderer.cx + zoom * (x + scale * (tear.left + tear.right) / 2 - renderer.cx)
        py = renderer.cy + zoom * (y - renderer.cy)
        return frame[round(py), round(px) - 4:round(px) + 5, 3].mean()

    renderer._tears.pieces = lambda *args: None  # look at the strip itself
    assert alpha_in_hole(tear.time - 0.02) > 230 and alpha_in_hole(tear.time + 0.6) < 150


def test_reduced_motion_and_semantic_off_never_tear_or_throw_particles():
    for options in (PliegueOptions(reduced=True), PliegueOptions(semantic_on=False)):
        _, renderer = breaking(options)
        card = renderer._ready(renderer.cards[0])
        assert card.torn is None and card.tear is None
    _, still = breaking(PliegueOptions(reduced=True))
    word = still._ready(still.cards[0]).words[0]
    assert all(still.kick(word, k, word.reach_at[k]) == 0.0 for k in word.reach_at)


def test_ink_arrives_with_the_singing_and_never_ahead_of_it():
    renderer = PliegueRenderer(song("Navegando despacio"), (270, 480), PliegueOptions())
    word = renderer._ready(renderer.cards[0]).words[0]
    letters = sorted(word.reach_at)
    times = [word.reach_at[k] for k in letters]
    assert times == sorted(times) and word.begin <= times[0] and times[-1] <= word.end
    middle = letters[len(letters) // 2]
    before = word.reach_at[middle] - 0.2
    assert renderer.ink_at(word, middle, before) == renderer.pending != renderer.ink_at(word, letters[0], before)
    assert renderer.ink_at(word, middle, word.end + 1.0) == renderer.ink
    assert renderer.kick(word, middle, word.reach_at[middle]) > 0.2 and renderer.kick(word, middle, word.end + 1.0) == 0.0
