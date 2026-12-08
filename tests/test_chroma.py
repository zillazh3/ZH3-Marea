"""Chroma timing, aspect safety, alpha rendering, and editor/export integration."""
from dataclasses import replace

import numpy as np
import pytest
import skia
from PySide6.QtGui import QColor

from marea.demo_cover import demo_cover
from marea.export.job import ExportJob, render_frames
from marea.model.background import BackgroundConfig
from marea.model.chroma import AtmosphereOptions, ChromaColors, ChromaOptions
from marea.model.lyrics import BgVocal, Line, Lyrics, Syllable, spread
from marea.project import load_project_file, save_project
from marea.render.chroma import ChromaRenderer
from marea.render.scene import Scene, Style
from marea.wordfx.plan import build_plan


@pytest.fixture
def lyrics():
    return Lyrics([
        Line(1000, 3400, syllables=[Syllable("Rain", 1000, 1600, True),
                                  Syllable("bow", 1600, 2400)],
             bg=[BgVocal(1800, 3400, [Syllable("echo", 1800, 3400)])]),
        Line(9000, 11500, syllables=spread("A quiet approximate line", 9000, 11500), approx=True),
    ])

def draw_frame(renderer, t, size=(270, 480)):
    surface = skia.Surface(*size)
    surface.getCanvas().clear(skia.ColorTRANSPARENT)
    renderer.draw(surface.getCanvas(), t)
    return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)


def renderer(lyrics, size=(270, 480), **kw):
    return ChromaRenderer(lyrics, size, ChromaOptions(**kw), None)


@pytest.mark.parametrize("t", [1.2, 1.9, 2.8, 6.0, 10.0])
def test_frames_depend_only_on_timestamp_after_playback_backward_seek_and_repeat(lyrics, t):
    expected = draw_frame(renderer(lyrics, texture=True), t)
    played = renderer(lyrics, texture=True)
    for prior in (0.0, 1.0, 2.0, 10.5, 0.5, t, t):
        draw_frame(played, prior)
    assert np.array_equal(draw_frame(played, t), expected)


def test_syllable_timing_and_overlapping_background_vocals_are_rendered(lyrics):
    options = dict(transparent=True, animation=0, semantic=0, accent=0)
    with_bg = renderer(lyrics, **options)
    no_bg = renderer(replace(lyrics, lines=[replace(lyrics.lines[0], bg=[]), lyrics.lines[1]]), **options)
    assert not np.array_equal(draw_frame(no_bg, 1.2), draw_frame(no_bg, 1.9))
    assert not np.array_equal(draw_frame(with_bg, 2.8), draw_frame(no_bg, 2.8))


def test_approximate_line_has_readable_fallback_and_quiet_gap_has_no_stale_lyrics(lyrics):
    r = renderer(lyrics, transparent=True)
    assert (draw_frame(r, 10.0)[..., 3] > 100).sum() > 50
    assert draw_frame(r, 6.0)[..., 3].max() == 0


@pytest.mark.parametrize("size", [(270, 480), (320, 320), (480, 270)])
def test_long_text_stays_inside_safe_edges_in_each_aspect(size):
    text = "Extraordinary " * 14
    ly = Lyrics([Line(1000, 5000, syllables=spread(text, 1000, 5000))])
    frame = draw_frame(renderer(ly, size, transparent=True, animation=0), 2.5, size)
    ys, xs = np.nonzero(frame[..., 3] > 100)
    assert len(xs) > 50
    assert xs.min() > 0 and xs.max() < size[0] - 1
    assert ys.min() > 0 and ys.max() < size[1] - 1


def test_opaque_palette_preserves_blue_white_poles_and_alpha_keeps_corners_clear(lyrics):
    red = draw_frame(renderer(lyrics, palette=((180, 30, 40), (240, 80, 60))), 1.9)
    blue = draw_frame(renderer(lyrics, palette=((20, 40, 180), (60, 90, 240))), 1.9)
    assert np.all(red[..., 3] == 255)
    assert np.array_equal(red[0, 0], blue[0, 0])
    assert tuple(red[0, 0, :3]) in ((22, 72, 216), (255, 255, 255))
    alpha = draw_frame(renderer(lyrics, transparent=True), 1.9)
    assert alpha[0, 0, 3] == alpha[-1, -1, 3] == 0
    assert (alpha[..., 3] > 100).sum() > 50


def test_semantic_accent_uses_artwork_and_energy_inverts_at_phrase_boundary():
    ly = Lyrics([
        Line(1000, 2500, syllables=[Syllable("Amor", 1000, 2500)]),
        Line(5000, 6500, syllables=[Syllable("Arder", 5000, 6500)]),
    ])
    plan = replace(build_plan(ly, track_id="chroma-test"), rms=np.array([0.3] * 50 + [0.9] * 20), rms_rate=10)
    size = (270, 480)
    warm = ChromaRenderer(ly, size, ChromaOptions(palette=((255, 185, 143),)), plan)
    cool = ChromaRenderer(ly, size, ChromaOptions(palette=((120, 220, 255),)), plan)
    assert plan.get(0, 0) is not None
    assert not np.array_equal(draw_frame(warm, 1.8), draw_frame(cool, 1.8))
    assert tuple(draw_frame(warm, 1.8)[-1, 0, :3]) == (22, 72, 216)
    assert tuple(draw_frame(warm, 5.8)[-1, 0, :3]) == (255, 255, 255)


def test_custom_colors_can_keep_a_fixed_palette_and_adjust_unreadable_ink(lyrics):
    colors = ChromaColors(background=(220, 130, 90), lyrics=(220, 130, 90), invert=False)
    mode = renderer(lyrics, colors=colors)
    assert tuple(draw_frame(mode, 1.8)[-1, 0, :3]) == colors.background
    assert tuple(draw_frame(mode, 10)[-1, 0, :3]) == colors.background
    assert mode.foreground_at(10) == (0, 0, 0)


@pytest.mark.parametrize("transparent", [False, True])
def test_export_and_same_size_scene_render_identical_frames(lyrics, tmp_path, transparent):
    size, start = (180, 320), 1740  # inside the second syllable's rebound
    options = ChromaOptions(transparent=transparent)
    background = BackgroundConfig(source="transparent" if transparent else "cover")
    cover = demo_cover()
    style = Style()
    job = ExportJob(lyrics, bytes(cover.encodeToData()), tmp_path / "chroma.png", start, start + 34,
                    size=size, fps=30, prefer_gpu=False, chroma=options, style=style,
                    background=background, target="png" if transparent else "mp4")
    exported = next(render_frames(job))
    scene = Scene(lyrics, cover, size, chroma=options, style=style, background=background)
    scene.clip_start_ms = start
    try:
        scene.snapshot(2260)
        preview = scene.snapshot(start).toarray(colorType=skia.kRGBA_8888_ColorType)
        assert np.array_equal(exported, preview)
    finally:
        scene.close()


@pytest.fixture
def editor(make_window, qapp):
    win = make_window()
    win.load_demo()
    qapp.processEvents()
    return win.editor


def test_switching_modes_mid_playback_keeps_clock_and_never_restarts_audio(editor, monkeypatch):
    preview = editor.preview
    preview.seek(1200)
    preview.set_playing(True)
    preview._timer.stop()
    before = preview.scene.engine.t
    calls = []
    for name in ("play", "pause", "stop", "seek", "set_samples", "set_range", "set_offset"):
        monkeypatch.setattr(preview._audio, name, lambda *a, _name=name, **kw: calls.append(_name))
    monkeypatch.setattr(preview._audio, "current_song_ms", lambda: before * 1000)
    editor.settings.setValue("chroma/aspect", "1:1")
    editor.set_lyrics_mode("chroma")
    assert preview.playing and preview.scene.engine.t == pytest.approx(before)
    assert preview._canvas == (1080, 1080)
    editor.set_lyrics_mode("standard")
    assert preview.playing and preview.scene.engine.t == pytest.approx(before)
    assert preview._canvas == (1080, 1920)
    assert calls == []


def test_editor_jobs_capture_overrides_aspect_and_alpha_without_mutating_settings(editor):
    settings = editor.settings
    for key, value in {"animation": 21, "semantic": 32, "accent": 43,
                       "texture": True, "reduced": True, "aspect": "1:1"}.items():
        settings.setValue("chroma/" + key, value)
    editor.set_lyrics_mode("chroma")
    clip, full = editor.build_job(), editor.build_job(full=True)
    assert clip.size == full.size == (1080, 1080)
    assert clip.chroma == full.chroma
    assert clip.chroma.animation == pytest.approx(.21)
    assert clip.chroma.semantic == pytest.approx(.32)
    assert clip.chroma.accent == pytest.approx(.43)
    assert clip.chroma.texture and clip.chroma.reduced
    background = editor.project.background.source
    editor.target_actions["png"].trigger()
    alpha = editor.build_job()
    assert alpha.chroma.transparent and alpha.size == clip.size
    assert editor.preview.scene.canvas_transparent and editor.project.background.source == background
    assert not clip.chroma.transparent
    editor.set_lyrics_mode("standard")
    assert editor.build_job().chroma is None
    editor.set_lyrics_mode("chroma")
    assert editor.build_job().chroma.animation == pytest.approx(.21)


def test_project_custom_colors_roundtrip_with_original_defaults_on_reset(editor, tmp_path):
    editor.set_lyrics_mode("chroma")
    editor.set_chroma_color("background", (12, 32, 44))
    editor.set_chroma_color("lyrics", (238, 219, 199))
    editor.set_chroma_color("accent", (130, 255, 207))
    editor.set_chroma_inversion(False)
    colors = editor.chroma_colors
    job = editor.build_job()
    assert editor.preview.scene.chroma.colors == job.chroma.colors == colors
    path = save_project(editor.project, tmp_path / "colors.marea", editor.editor_state())
    project, state = load_project_file(path)
    editor.set_project(project, state)
    assert editor.chroma_colors == colors
    editor.reset_chroma_colors()
    assert editor.chroma_colors == ChromaColors()
    assert "chroma_colors" not in editor.editor_state()
    assert job.chroma.colors == colors


def test_reduced_motion_preserves_visible_content_and_changes_the_motion_frame(lyrics):
    full = draw_frame(renderer(lyrics, transparent=True), 1.11)
    calm = draw_frame(renderer(lyrics, transparent=True, reduced=True), 1.11)
    assert (calm[..., 3] > 100).sum() > 50
    assert not np.array_equal(full, calm)


def test_empty_lyrics_and_line_timing_have_a_safe_fallback():
    empty = draw_frame(renderer(Lyrics([]), transparent=True), 2)
    assert empty[..., 3].max() == 0
    ly = Lyrics([Line(1000, 3000, syllables=[Syllable("Still", 1000, 1000)])])
    frame = draw_frame(renderer(ly, transparent=True), 1.5)
    assert (frame[..., 3] > 100).sum() > 20


def _ink_bounds(frame):
    ys, xs = np.nonzero(frame[..., 3])
    assert len(xs), "Expected visible lyric ink"
    return xs.min(), ys.min(), xs.max() + 1, ys.max() + 1


@pytest.mark.parametrize("options", [{"animation": 0}, {"reduced": True}, {}])
def test_future_words_have_no_ink_until_their_own_onset(options):
    ly = Lyrics([Line(1000, 4000, syllables=[Syllable("FIRST", 1000, 2100, True),
                                          Syllable("FUTURE", 2000, 4000)])])
    r = renderer(ly, transparent=True, **options)
    complete = draw_frame(r, 3.5)
    occupied = np.flatnonzero(complete[..., 3].any(axis=1))
    gaps = np.flatnonzero(np.diff(occupied) > 1)
    assert len(gaps), "The two portrait words must occupy distinct rows"
    future_y = occupied[gaps[-1] + 1]
    assert not draw_frame(r, 1.999)[future_y:, :, 3].any()
    assert draw_frame(r, 2.0)[future_y:, :, 3].any()
    assert draw_frame(r, 1.999)[:future_y, :, 3].any()


@pytest.mark.parametrize("first_end,onset,end", [(1200, 2000, 3500), (2005, 2000, 3500),
                                                 (1002, 1001, 3500), (3500, 2000, 2000)])
@pytest.mark.parametrize("options", [{"animation": 0}, {"reduced": True}, {}])
def test_future_syllable_first_ink_is_at_exact_onset_and_previous_syllable_stays(first_end, onset, end, options):
    ly = Lyrics([Line(1000, 4000, syllables=[Syllable("M", 1000, first_end),
                                          Syllable("WWWW", onset, end)])])
    r = renderer(ly, transparent=True, **options)
    after = draw_frame(r, onset / 1000 + .01)
    left, top, right, bottom = _ink_bounds(after)
    # The final W is well outside the first M, independent of font side bearings.
    future_x = left + (right - left) * 3 // 4
    before = draw_frame(r, (onset - .001) / 1000)
    exact = draw_frame(r, onset / 1000)
    assert not before[top:bottom, future_x:right, 3].any()
    assert exact[top:bottom, future_x:right, 3].any()
    assert before[..., 3].any() and exact[..., 3].any()
    assert after[top:bottom, left:left + max(1, (right - left) // 8), 3].any()


@pytest.mark.parametrize("options", [{"animation": 0}, {"reduced": True}])
def test_disabled_motion_reveals_instantly_and_holds_identical_ink(options):
    ly = Lyrics([Line(1000, 4000, syllables=[Syllable("STEADY", 1000, 4000)])])
    r = renderer(ly, transparent=True, **options)
    onset = draw_frame(r, 1)
    assert onset[..., 3].any()
    assert np.array_equal(onset, draw_frame(r, 1.05))
    assert np.array_equal(onset, draw_frame(r, 3.5))


def test_backing_words_echo_in_one_by_one_and_leave_the_lead_lane_alone():
    ly = Lyrics([Line(1000, 4000, syllables=[Syllable("LEAD", 1000, 4000)],
                     bg=[BgVocal(1200, 4000, [Syllable("EARLY", 1200, 2100, True), Syllable("LATER", 2000, 4000)])])])
    lead_only = Lyrics([Line(1000, 4000, syllables=[Syllable("LEAD", 1000, 4000)])])
    r, plain = renderer(ly, transparent=True, animation=0), renderer(lead_only, transparent=True, animation=0)

    def echo(t):
        return np.abs(draw_frame(r, t)[..., 3].astype(int) - draw_frame(plain, t)[..., 3].astype(int)).sum()

    assert echo(1.1) == 0  # nothing before the first backing syllable
    early = echo(1.9)
    assert early > 0
    assert echo(2.7) > early * 1.3  # LATER joins at its own onset
    assert echo(1.9) == early  # a pure function of the timestamp
    muted = renderer(ly, transparent=True, animation=0, atmosphere=AtmosphereOptions(echo=False))
    assert np.array_equal(draw_frame(muted, 2.7), draw_frame(plain, 2.7))


def test_the_lead_keeps_the_whole_lane_when_there_are_backing_vocals():
    ly = Lyrics([Line(1000, 4000, syllables=[Syllable("LEAD", 1000, 4000)], bg=[BgVocal(1000, 4000, [Syllable("OOH", 1000, 4000)])])])
    plain = Lyrics([Line(1000, 4000, syllables=[Syllable("LEAD", 1000, 4000)])])
    options = dict(transparent=True, animation=0, atmosphere=AtmosphereOptions(echo=False))
    assert np.array_equal(draw_frame(renderer(ly, **options), 2.5), draw_frame(renderer(plain, **options), 2.5))


def test_default_motion_moves_a_neutral_word_then_settles_to_disabled_geometry():
    ly = Lyrics([Line(1000, 1700, syllables=[Syllable("NEUTRAL", 1000, 1700)])])  # short: no held-syllable wave
    moving = renderer(ly, transparent=True, semantic=0)
    still = renderer(ly, transparent=True, semantic=0, animation=0)
    a, b = draw_frame(moving, 1.11), draw_frame(moving, 1.23)
    assert np.count_nonzero((a[..., 3] > 0) != (b[..., 3] > 0)) > 100
    assert np.count_nonzero((a[..., 3] > 0) != (draw_frame(still, 1.11)[..., 3] > 0)) > 100
    assert np.array_equal(draw_frame(moving, 1.5)[..., 3], draw_frame(still, 1.5)[..., 3])
    assert np.array_equal(draw_frame(moving, 1.65), draw_frame(still, 1.65))  # the kick's accent flash has faded too


def test_sung_syllable_rebounds_letter_by_letter(monkeypatch):
    ly = Lyrics([Line(1000, 2000, syllables=[Syllable("MA", 1000, 1450), Syllable("REA", 1450, 2000)])])
    r = renderer(ly, transparent=True, semantic=0)
    draw_frame(r, 1.03)
    word = r.cards[0].words[0]
    first_peak = r._rebound(word, 1.03)
    second_peak = r._rebound(word, 1.075)
    assert first_peak[0] > first_peak[1] >= 0.0
    assert second_peak[1] > second_peak[0] >= 0.0
    assert r._rebound(word, 1.11)[0] < 0.0
    assert r._rebound(word, 1.15)[1] < 0.0
    assert first_peak[2:] == (0.0, 0.0, 0.0)
    assert r._rebound(word, 1.4) is None
    assert r._rebound(word, 1.48)[2] > 0.0

    bounced = draw_frame(r, 1.12)
    monkeypatch.setattr(r, "_rebound", lambda *_: None)
    assert not np.array_equal(bounced[..., 3], draw_frame(r, 1.12)[..., 3])


def test_fast_syllable_has_a_smaller_rebound_and_shorter_stagger():
    ly = Lyrics([Line(1000, 1800, syllables=[Syllable("MA", 1000, 1050), Syllable("REA", 1050, 1800)])])
    r = renderer(ly, transparent=True, semantic=0)
    draw_frame(r, 1.03)
    word = r.cards[0].words[0]
    fast_first, fast_last, slow_first, *_, slow_last = word.rebound_peaks
    assert 0.0 < fast_last - fast_first < slow_last - slow_first
    assert 0.0 < r._rebound(word, 1.03)[0] < r._rebound(word, 1.08)[2]


@pytest.mark.parametrize("size", [(270, 480), (320, 320), (480, 270)])
def test_large_rebounding_word_stays_inside_the_chroma_clip(size):
    ly = Lyrics([Line(1000, 1800, syllables=[Syllable("MAREA", 1000, 1800)])])
    r = renderer(ly, size, transparent=True, semantic=0)
    frames = [draw_frame(r, t, size) for t in (1.03, 1.075, 1.12, 1.15)]
    for frame in frames:
        left, top, right, bottom = _ink_bounds(frame)
        assert r._clip.left() < left < right < r._clip.right()
        assert r._clip.top() < top < bottom < r._clip.bottom()


def test_letters_move_independently_not_as_a_rigid_word():
    ly = Lyrics([Line(1000, 1700, syllables=[Syllable("NEUTRAL", 1000, 1700)])])
    moving, still = renderer(ly, transparent=True, semantic=0), renderer(ly, transparent=True, semantic=0, animation=0)
    a, rest = draw_frame(moving, 1.1)[..., 3] > 0, draw_frame(still, 1.1)[..., 3] > 0
    xs = np.flatnonzero(a.any(axis=0))
    left, right = xs[: len(xs) // 3], xs[-len(xs) // 3:]
    # Different letters of the same word have different vertical extents: the word is not one shifted blob.
    def ink_top(columns, frame):
        return np.flatnonzero(frame[:, columns].any(axis=1)).min()
    assert ink_top(left, a) - ink_top(left, rest) != ink_top(right, a) - ink_top(right, rest)


def test_a_finished_word_ripples_again_when_it_ends_while_the_phrase_goes_on():
    ly = Lyrics([Line(1000, 3000, syllables=[Syllable("ONE", 1000, 1500, True), Syllable("TWO", 1600, 3000)])])
    moving, still = renderer(ly, transparent=True, semantic=0), renderer(ly, transparent=True, semantic=0, animation=0)
    alpha = lambda r, t: draw_frame(r, t)[..., 3]
    assert np.array_equal(alpha(moving, 1.45), alpha(still, 1.45))
    assert not np.array_equal(alpha(moving, 1.53), alpha(still, 1.53))


def test_a_held_syllable_gets_a_travelling_letter_wave_and_reduced_motion_removes_it():
    ly = Lyrics([Line(1000, 4000, syllables=[Syllable("OOOOH", 1000, 4000)])])
    moving = renderer(ly, transparent=True, semantic=0)
    still = renderer(ly, transparent=True, semantic=0, animation=0)
    calm = renderer(ly, transparent=True, semantic=0, reduced=True)
    assert not np.array_equal(draw_frame(moving, 2.2), draw_frame(still, 2.2))
    assert not np.array_equal(draw_frame(moving, 2.2), draw_frame(moving, 2.6))
    assert np.array_equal(draw_frame(calm, 2.2), draw_frame(still, 2.2))


def test_semantic_motion_varies_geometry_for_the_same_word():
    ly = Lyrics([Line(1000, 4000, syllables=[Syllable("Amor", 1000, 4000)])])
    love = build_plan(ly, track_id="chroma-motion-test", overrides=[])
    fx = love.words[(0, 0)]
    fire = replace(love, words={(0, 0): replace(fx, match=replace(fx.match, categories=("fire",)))})
    options = ChromaOptions(transparent=True, accent=0)
    a = draw_frame(ChromaRenderer(ly, (270, 480), options, love), 1.9)
    b = draw_frame(ChromaRenderer(ly, (270, 480), options, fire), 1.9)
    assert not np.array_equal(a[..., 3] > 0, b[..., 3] > 0)


@pytest.mark.parametrize("t", [2.0, 2.033, 2.1])
def test_exact_onset_is_seek_safe_even_after_later_frames(t):
    ly = Lyrics([Line(1000, 4000, syllables=[Syllable("A", 1000, 1500, True),
                                          Syllable("B", 2000, 4000)])])
    expected = draw_frame(renderer(ly, transparent=True), t)
    r = renderer(ly, transparent=True)
    for prior in (1, 1.999, 3.5, .5):
        draw_frame(r, prior)
    assert np.array_equal(expected, draw_frame(r, t))


@pytest.mark.parametrize("start,onset,index", [(1900, 2000, 3), (0, 1000, 30)])
def test_export_frame_grid_reveals_word_at_exact_integer_millisecond_onset(tmp_path, start, onset, index):
    ly = Lyrics([Line(0, 4000, syllables=[Syllable("EXACT", onset, 4000)])])
    options = ChromaOptions(transparent=True, watermark=False)
    size = (180, 320)
    job = ExportJob(ly, bytes(demo_cover().encodeToData()), tmp_path / "onset", start, onset + 34,
                    size=size, fps=30, prefer_gpu=False, chroma=options,
                    background=BackgroundConfig(source="transparent"), target="png")
    frames = list(render_frames(job))
    expected = draw_frame(ChromaRenderer(ly, size, options, None), onset / 1000, size)
    assert not frames[index - 1][..., 3].any()
    assert frames[index][..., 3].any()
    assert np.array_equal(frames[index], expected)


def test_background_tab_shows_chroma_colors_only_in_chroma_mode_and_edits_the_project_colors(editor, monkeypatch):
    ctl = editor._bgctl
    assert ctl.chroma.isHidden()
    editor.set_lyrics_mode("chroma")
    assert not ctl.chroma.isHidden()
    monkeypatch.setattr("marea.ui.editor.export_bar.QColorDialog.getColor", lambda *a, **k: QColor(12, 32, 44))
    ctl.chroma_buttons["background"].click()
    assert editor.chroma_colors.background == (12, 32, 44)
    assert editor.preview.scene.chroma.colors.background == (12, 32, 44)
    assert "#0C202C" in ctl.chroma_buttons["background"].text()
    ctl.chroma_invert.setChecked(False)
    assert not editor.chroma_colors.invert
    editor.set_lyrics_mode("standard")
    assert ctl.chroma.isHidden()


def test_the_last_word_of_a_fast_phrase_lingers_and_is_fully_inked():
    ly = Lyrics([Line(1000, 1450, syllables=[Syllable("QUIERO", 1000, 1200, True), Syllable("VOLAR", 1250, 1450)]),
                 Line(5000, 6000, syllables=[Syllable("NEXT", 5000, 6000)])])
    moving = renderer(ly, transparent=True, semantic=0)
    still = renderer(ly, transparent=True, semantic=0, animation=0)
    ink = lambda r, t: int((draw_frame(r, t)[..., 3] > 100).sum())
    assert ink(moving, 1.75) > 0.9 * ink(still, 1.75) > 0  # long after the word ended (1.45), still on screen and complete
    assert ink(moving, 1.85) > 0 and ink(moving, 1.97) == 0
    assert ink(moving, 1.6) > 0.9 * ink(still, 1.6)


@pytest.mark.parametrize("size", [(270, 480), (320, 320), (480, 270)])
def test_chroma_departure_shrinks_the_full_block_for_a_gap(size):
    ly = Lyrics([Line(1000, 2300, syllables=[Syllable("QUIERO", 1000, 1500, True), Syllable("VOLAR", 1500, 2300)]),
                 Line(3000, 4000, syllables=[Syllable("NEXT", 3000, 4000)])])
    r = renderer(ly, size, transparent=True, semantic=0)
    full = draw_frame(r, 2.30, size)[..., 3]
    out = draw_frame(r, 2.40, size)[..., 3]
    fy, fx = np.nonzero(full > 0)
    oy, ox = np.nonzero(out > 0)
    assert np.ptp(ox) < np.ptp(fx) and np.ptp(oy) < np.ptp(fy)
    assert abs((ox.min() + ox.max()) - (fx.min() + fx.max())) <= 3
    assert abs((oy.min() + oy.max()) - (fy.min() + fy.max())) <= 3
    assert 0 < out.max() < full.max()
    assert not draw_frame(r, 2.47, size)[..., 3].any()
    draw_frame(r, 3.6, size)
    assert np.array_equal(out, draw_frame(r, 2.40, size)[..., 3])


def test_chroma_departure_finishes_before_an_immediate_change():
    ly = Lyrics([Line(1000, 2000, syllables=[Syllable("QUIERO", 1000, 2000)]),
                 Line(2000, 3000, syllables=[Syllable("VOLAR", 2000, 3000)])])
    r = renderer(ly, transparent=True, semantic=0)
    end = draw_frame(r, 1.96)[..., 3]
    assert 0 < end.max() < 200
    assert np.array_equal(draw_frame(r, 2.0), draw_frame(renderer(Lyrics(ly.lines[1:]), transparent=True, semantic=0), 2.0))
    assert draw_frame(r, 3.08)[..., 3].any()  # the final line also gets a departure


def test_chroma_departure_skips_a_final_syllable_with_too_little_reading_time():
    ly = Lyrics([Line(1000, 2000, syllables=[Syllable("SO", 1000, 1980), Syllable("LAR", 1980, 2000)]),
                 Line(2000, 3000, syllables=[Syllable("VOY", 2000, 3000)])])
    r = renderer(ly, transparent=True, semantic=0)
    assert draw_frame(r, 1.99)[..., 3].max() == 255
    assert np.array_equal(draw_frame(r, 2.0), draw_frame(renderer(Lyrics(ly.lines[1:]), transparent=True, semantic=0), 2.0))


def test_every_visible_block_of_a_split_line_gets_a_departure():
    ly = Lyrics([Line(1000, 2600, syllables=[Syllable("UNO", 1000, 1200, True),
                                            Syllable("DOS", 1200, 1400, True),
                                            Syllable("TRES", 1400, 1600, True),
                                            Syllable("CUATRO", 1600, 1900, True),
                                            Syllable("CINCO", 1900, 2600)])])
    r = renderer(ly, transparent=True, semantic=0)
    first, second = r.cards
    assert first.line == second.line and first.out_start < first.out_end == second.begin
    assert second.out_start == second.end < second.out_end
    assert second.out_end - second.out_start < first.out_end - first.out_start
    assert draw_frame(r, 1.85)[..., 3].max() < 255
    assert draw_frame(r, 1.9)[..., 3].any()
    assert draw_frame(r, 2.65)[..., 3].max() < 255


def test_chroma_departure_does_not_extend_an_existing_voice_overlap():
    ly = Lyrics([Line(1000, 2800, syllables=[Syllable("PRIMERA", 1000, 2800)]),
                 Line(2000, 2600, syllables=[Syllable("SEGUNDA", 2000, 2600)])])
    r = renderer(ly, transparent=True, semantic=0)
    first, second = r.cards
    assert first.out_end == first.end and second.out_end == second.end
    assert r._active(2.2) == [first, second]
    assert r._active(2.65) == [first]


def test_only_unbroken_words_shrink_in_a_mixed_block(monkeypatch):
    ly = Lyrics([Line(1000, 2000, syllables=[Syllable("STAY", 1000, 1450, True), Syllable("broken", 1450, 2000)]),
                 Line(2000, 3000, syllables=[Syllable("NEXT", 2000, 3000)])])
    plan = build_plan(ly, track_id="fragment-exit")
    r = ChromaRenderer(ly, (270, 480), ChromaOptions(transparent=True), plan)
    first, broken = r.cards[0].words
    assert broken.fragments and not first.fragments
    scales = {}
    draw = r._draw_word

    def capture(canvas, word, *args):
        scales[word.text] = canvas.getTotalMatrix().getScaleX()
        draw(canvas, word, *args)

    monkeypatch.setattr(r, "_draw_word", capture)
    draw_frame(r, 1.96)
    assert scales["STAY"] < 1.0
    assert scales["BROKEN"] == 1.0


def test_export_matches_a_preview_seek_during_the_block_departure(tmp_path):
    ly = Lyrics([Line(1000, 2200, syllables=[Syllable("QUIERO", 1000, 1500, True), Syllable("VOLAR", 1500, 2200)])])
    options = ChromaOptions(transparent=True)
    size, time = (270, 480), 2270
    cover = demo_cover()
    background = BackgroundConfig(source="transparent")
    job = ExportJob(ly, bytes(cover.encodeToData()), tmp_path / "chroma.png", time, time + 34,
                    size=size, fps=30, prefer_gpu=False, chroma=options, background=background, target="png")
    scene = Scene(ly, cover, size, chroma=options, background=background)
    scene.clip_start_ms = time
    try:
        scene.snapshot(2450)
        preview = scene.snapshot(time).toarray(colorType=skia.kRGBA_8888_ColorType)
        assert 0 < preview[..., 3].max() < 255
        assert np.array_equal(preview, next(render_frames(job)))
    finally:
        scene.close()


@pytest.mark.parametrize("options", [{"animation": 0}, {"reduced": True}])
def test_chroma_departure_is_off_when_animation_is_disabled(options):
    ly = Lyrics([Line(1000, 2100, syllables=[Syllable("QUIERO", 1000, 2100)])])
    r = renderer(ly, transparent=True, **options)
    assert np.array_equal(draw_frame(r, 2.0), draw_frame(r, 2.09))
    assert not draw_frame(r, 2.1)[..., 3].any()


# ---------------- Oleaje in Chroma ----------------
def _assigned(params, text="NEUTRAL", **options):
    from marea.wordfx.fxtypes import KineticWord
    ly = Lyrics([Line(1000, 2600, syllables=[Syllable(text, 1000, 2400)])])
    plan = replace(build_plan(ly, track_id="kin"), kinetic={(0, 0): KineticWord(params, "x", 1)})
    return ChromaRenderer(ly, (270, 480), ChromaOptions(transparent=True, **options), plan), ly


def test_an_oleaje_assignment_plays_exactly_as_authored():
    from marea.kinetic.params import KineticParams
    r, _ = _assigned(KineticParams(behavior="wave", intensity=1.1, settle_s=0.55, release_s=0.9, trails=True, blur=True, active_gain=0.18))
    word = r.cards[0].words[0]
    p = r._kin_params(word, r.cards[0], False)
    assert (p.behavior, p.intensity, p.trails, p.blur) == ("wave", 1.1, True, True)  # nothing stripped
    assert (p.settle_s, p.release_s, p.active_gain) == (0.55, 0.9, 0.18)  # no readability floors either
    draw_frame(r, 1.075)
    assert r._rebound(word, 1.075) is None
    quick, _ = _assigned(KineticParams(behavior="wave", intensity=3.0, settle_s=0.05, release_s=0.1, active_gain=0.0))
    q = quick._kin_params(quick.cards[0].words[0], quick.cards[0], False)
    assert (q.intensity, q.settle_s, q.release_s, q.active_gain) == (1.5, 0.05, 0.1, 0.0)  # only the preset's own ranges clamp


def test_an_assigned_word_travels_the_stage_without_the_old_reach_or_pace_caps():
    from marea.kinetic.params import KineticParams
    r, _ = _assigned(KineticParams(behavior="gravity", intensity=1.5, gravity=1.0, floor_em=5.0, active_gain=0.2), semantic=0)
    word = r.cards[0].words[0]
    draw_frame(r, 1.5)
    assert word.oleaje and r._letter_amp(word, 1.5) == r._animation / 0.65  # pace never halves an authored motion
    views = [r._view(word, float(t)) for t in np.arange(1.0, 5.0, 0.1)]
    view = max(views, key=lambda v: max(abs(d) for d in v.dy))
    assert max(abs(d) for d in view.dy) > 0.30  # the simulation really travels past the old REACH_EM
    pose = ChromaRenderer._letter_pose(word, 0, word.glyphs[0], (), view, None, None, 1.0)
    assert max(abs(ChromaRenderer._letter_pose(word, i, lt, (), view, None, None, 1.0)[1]) for i, lt in enumerate(word.glyphs)) > 0.30
    word.oleaje = False
    assert max(abs(ChromaRenderer._letter_pose(word, i, lt, (), view, None, None, 1.0)[1]) for i, lt in enumerate(word.glyphs)) <= 0.30 + 1e-9


def test_oleaje_wordfx_effects_draw_on_chroma_letters(monkeypatch):
    import marea.render.chroma as chroma
    from marea.kinetic.params import KineticParams
    calls = []
    real = chroma.draw_word_fx
    monkeypatch.setattr(chroma, "draw_word_fx", lambda *a, **k: (calls.append(k["kin"]), real(*a, **k))[1])
    ly = Lyrics([Line(1000, 2600, syllables=[Syllable("fue", 1000, 1500, True), Syllable("go", 1500, 2400)])])
    plan = build_plan(ly, track_id="fx-in-chroma")
    r = ChromaRenderer(ly, (270, 480), ChromaOptions(transparent=True), plan)
    word = r.cards[0].words[0]
    assert word.fx is not None
    assert not draw_frame(r, 0.9)[..., 3].any() and not calls  # nothing before the onset
    first = draw_frame(r, 1.8)
    assert calls and any(len(k.alpha) == len(word.glyphs) for k in calls)
    assert first[..., 3].any()
    off = ChromaRenderer(ly, (270, 480), ChromaOptions(transparent=True, semantic=0), plan)
    n = len(calls)
    draw_frame(off, 1.8)
    assert len(calls) == n  # semantic 0 keeps the plain letters
    for t in (1.2, 2.0, 1.8):  # seeking is bit-exact on this path too
        draw_frame(r, t)
    assert np.array_equal(draw_frame(r, 1.8), first)


def test_a_fragment_assignment_breaks_letters_into_two_halves(monkeypatch):
    import marea.render.chroma as chroma
    from marea.kinetic.params import KineticParams
    calls = []
    real = chroma._body_split
    monkeypatch.setattr(chroma, "_body_split", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    moving, _ = _assigned(KineticParams(behavior="fragment", intensity=1.2, dispersion=1.0), semantic=0)
    still, _ = _assigned(KineticParams(behavior="neutral", intensity=0.0), semantic=0)
    worst = max(np.count_nonzero((draw_frame(moving, t)[..., 3] > 0) != (draw_frame(still, t)[..., 3] > 0)) for t in np.arange(1.0, 1.6, 0.04))
    assert worst > 200 and calls  # the halves were really drawn


def test_big_chroma_words_keep_their_glow_cheap():
    """A 400 px word used to blur and draw a megapixel glow per letter per frame (0.3 s stalls, audio underruns)."""
    import marea.wordfx.render as wfx
    from marea.render.text import Fonts
    fonts, color = Fonts(), (255, 120, 40)
    big = wfx._glow_image(fonts, "A", 400, 240, 2, color)
    assert big[2] < 1.0 and big[0].width() < 300 and big[0].height() < 400  # small sprite, scaled up when drawn
    small = wfx._glow_image(fonts, "A", 76, 46, 2, color)
    assert small[2] == 1.0 and wfx._glow_image(fonts, "A", 76, 46, 2, (1, 2, 3))[0] is small[0]  # editor sizes: same white sprite, any tint
    ly = Lyrics([Line(1000, 2600, syllables=[Syllable("fuego", 1000, 2400)])])
    r = ChromaRenderer(ly, (270, 480), ChromaOptions(transparent=True), build_plan(ly, track_id="cheap-glow"))
    params = r._word_fx_params(r.cards[0].words[0], (255, 255, 255), (0, 0, 0))
    assert params.blur_em == 0.0 and params.trail == 0.0  # the two costliest word effects stay off in Chroma


def test_particles_finish_behind_the_next_phrase(monkeypatch):
    ly = Lyrics([Line(1000, 2250, syllables=[Syllable("amor", 1000, 2250)]),
                 Line(2250, 4400, syllables=[Syllable("siguiente", 2250, 4400)])])
    options = ChromaOptions(transparent=True)
    plan = build_plan(ly, track_id="chroma-tail")
    moving, plain = (ChromaRenderer(ly, (270, 480), options, plan) for _ in range(2))
    monkeypatch.setattr(plain._letterfx, "draw", lambda *a: None)
    for t in (2.249, 2.25, 2.36):
        actual, clean = draw_frame(moving, t), draw_frame(plain, t)
        assert not np.array_equal(actual, clean)
        if t >= 2.25:
            glyphs = clean[..., 3] > 64  # the letters themselves; a faint halo lets what flies behind show through
            assert np.array_equal(actual[glyphs], clean[glyphs])
    assert np.array_equal(draw_frame(moving, 3.05), draw_frame(plain, 3.05))
    next_frame = draw_frame(moving, 2.36)
    draw_frame(moving, 3.5)
    assert np.array_equal(next_frame, draw_frame(moving, 2.36))


@pytest.mark.parametrize("size,transparent", [((270, 480), True), ((320, 320), False), ((480, 270), True)])
@pytest.mark.parametrize("before_end", ["broken", "horizontal"])
def test_chroma_fragments_fall_at_word_exit_and_leave_the_next_word_clean(monkeypatch, size, transparent, before_end):
    from marea.kinetic.params import KineticParams
    from marea.wordfx.fxtypes import KineticWord

    ly = Lyrics([Line(1000, 1400, syllables=[Syllable(before_end, 1000, 1400)]),
                 Line(1400, 3200, syllables=[Syllable("siguiente", 1400, 3200)])])
    plan = build_plan(ly, track_id="chroma-fall")
    if before_end != "broken":
        plan = replace(plan, kinetic={(0, 0): KineticWord(KineticParams(behavior="fragment"), "fragment", 1)})
    options = ChromaOptions(transparent=transparent, accent=0)
    moving, clean = (ChromaRenderer(ly, size, options, plan) for _ in range(2))
    mask = ChromaRenderer(ly, size, replace(options, transparent=True), plan)
    for r in (clean, mask):
        monkeypatch.setattr(r, "_draw_fall", lambda *a: None)

    sung = draw_frame(moving, 1.399, size)
    assert np.array_equal(sung, draw_frame(clean, 1.399, size))
    centers = []
    for t in (1.62, 1.76):
        actual, plain = draw_frame(moving, t, size), draw_frame(clean, t, size)
        changed = np.any(actual != plain, axis=2)
        assert changed.any()
        assert not np.any(changed & (draw_frame(mask, t, size)[..., 3] > 0))
        centers.append(np.nonzero(changed)[0].mean())
    assert centers[1] > centers[0]
    assert np.array_equal(draw_frame(moving, 2.051, size), draw_frame(clean, 2.051, size))


@pytest.mark.parametrize("options", [{"reduced": True}, {"animation": 0}])
def test_disabled_word_motion_omits_tail_and_preserves_sung_ink(options):
    ly = Lyrics([Line(1000, 2200, syllables=[Syllable("broken", 1000, 2200)])])
    r = ChromaRenderer(ly, (270, 480), ChromaOptions(transparent=True, **options), build_plan(ly, track_id="chroma-off"))
    assert not r.cards[0].words[0].fragments
    assert draw_frame(r, 2.1)[..., 3].any()
    assert not draw_frame(r, 2.4)[..., 3].any()


def test_broken_word_does_not_reappear_in_a_phrase_that_keeps_playing(monkeypatch):
    ly = Lyrics([Line(1000, 3200, syllables=[Syllable("broken", 1000, 1550, True),
                                            Syllable("siguiente", 1550, 3200)])])
    plan = build_plan(ly, track_id="chroma-same-phrase")
    options = ChromaOptions(transparent=True)
    moving, clean = (ChromaRenderer(ly, (270, 480), options, plan) for _ in range(2))
    assert len(moving.cards) == 1
    monkeypatch.setattr(clean, "_draw_fall", lambda *a: None)
    during, plain = draw_frame(moving, 1.72), draw_frame(clean, 1.72)
    next_ink = plain[..., 3] > 0
    assert next_ink.any() and np.array_equal(during[next_ink], plain[next_ink])
    assert not np.array_equal(during, plain)
    assert np.array_equal(draw_frame(moving, 2.3), draw_frame(clean, 2.3))


def test_export_matches_a_preview_seek_into_a_falling_word_and_its_particles(tmp_path):
    from marea.kinetic.params import KineticParams
    from marea.wordfx.fxtypes import KineticWord

    ly = Lyrics([Line(1000, 2250, syllables=[Syllable("amor", 1000, 2250)]),
                 Line(2250, 4400, syllables=[Syllable("siguiente", 2250, 4400)])])
    plan = replace(build_plan(ly, track_id="chroma-tail"),
                   kinetic={(0, 0): KineticWord(KineticParams(behavior="fragment"), "fragment", 1)})
    size, start = (270, 480), 2460
    options = ChromaOptions(transparent=True)
    cover = demo_cover()
    background = BackgroundConfig(source="transparent")
    job = ExportJob(ly, bytes(cover.encodeToData()), tmp_path / "chroma.png", start, start + 34,
                    size=size, fps=30, prefer_gpu=False, wordfx=plan, chroma=options, background=background, target="png")
    exported = next(render_frames(job))
    scene = Scene(ly, cover, size, chroma=options, wordfx=plan, background=background)
    scene.clip_start_ms = start
    try:
        scene.snapshot(4000)
        preview = scene.snapshot(start).toarray(colorType=skia.kRGBA_8888_ColorType)
        assert np.array_equal(exported, preview)
    finally:
        scene.close()


def _bloom(text, colors, **kw):
    ly = Lyrics([Line(1000, 3600, syllables=[Syllable(text, 1000, 3300)])])
    r = ChromaRenderer(ly, (640, 360), ChromaOptions(colors=colors, **kw), build_plan(ly, track_id="bloom"))
    return r, r.cards[0].words[0]


def test_a_dark_inked_bloom_word_turns_white_as_it_is_sung():
    colors = ChromaColors(background=(0, 0, 0), lyrics=(225, 45, 45), accent=(225, 45, 45), invert=False)
    r, word = _bloom("fuego", colors, transparent=True)
    assert not draw_frame(r, 0.9, (640, 360))[..., 3].any()
    frame = draw_frame(r, 3.28, (640, 360))
    assert word.whiten and word.purge.recipe == "ash"
    solid = frame[frame[..., 3] == 255]
    assert (solid[:, :3].min(axis=1) > 235).mean() > 0.5


def test_a_light_background_keeps_the_ink_dark_and_the_aura_vivid():
    ink = (22, 72, 216)
    r, word = _bloom("fuego", ChromaColors(background=(255, 255, 255), lyrics=ink, invert=False))
    draw_frame(r, 2.0, (640, 360))
    assert word.purge is not None and not word.whiten
    glow = r._word_fx_params(word, ink, (255, 255, 255)).glow_color
    assert max(glow) >= 170 and max(glow) - min(glow) >= 0.8 * max(glow)


def test_the_halo_of_a_huge_word_is_not_cut_at_the_stage_edge():
    r, word = _bloom("amor", ChromaColors(background=(0, 0, 0), invert=False), transparent=True)
    alpha = draw_frame(r, 3.0, (640, 360))[..., 3]
    assert alpha[:int(r._clip.top())].any()


def test_a_huge_accented_word_keeps_its_accent_inside_the_frame():
    r, word = _bloom("mío", ChromaColors(background=(0, 0, 0), invert=False), animation=0)
    draw_frame(r, 3.0, (640, 360))
    assert word.y + r.cards[0].sy * word.bounds.top() >= r._clip.top()
