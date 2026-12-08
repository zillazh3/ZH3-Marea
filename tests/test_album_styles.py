"""Albums with every lyric style: the saved looks and watermark, what reaches each song's renderer, transitions and determinism."""
import dataclasses
import hashlib
import json
import pickle
import threading
from dataclasses import replace

import numpy as np
import pytest
import skia

from marea.album import render as R
from marea.album.moments import album_moment_plans
from marea.album.scene import AlbumScene
from marea.album.timing import AlbumTiming
from marea.album.wordfx import album_wordfx_plans, plans_digest
from marea.demo_cover import demo_cover
from marea.engine.engine import Params
from marea.model.background import BackgroundConfig
from marea.album.model import AlbumProject, AlbumWatermark, album_from_dict, album_to_dict, load_album, save_album
from marea.model.chroma import ChromaColors, ChromaOptions
from marea.model.pliegue import PliegueOptions
from marea.presets.look import TrackLook, full_frame_options, look_from_settings
from marea.project import ProjectError
from marea.render.gpu import make_context
from marea.render.scene import Scene, Style
from marea.ui.album.preview_window import AlbumPreviewDialog
from tests.test_album_render import FPS, RATE, make_job, video_frames
from tests.test_album_scene import make_album, solid

SIZE = (270, 480)
STYLES = ("standard", "chroma", "pliegue")


def custom_look(mode: str) -> TrackLook:
    look = TrackLook(mode, preset="Mine")
    look.style = replace(look.style, font_family="Arial", credit=False, text_rgb=(10, 200, 30), glow_rgb=(1, 2, 3), bg_veil=0.5)
    look.params.reduce, look.params.blurm = True, 0.7
    look.fx.pl_folds, look.fx.pl_ink, look.fx.fx_intensity, look.fx.adapt_bg = 4.0, (9, 8, 7), 0.5, False
    look.chroma.animation, look.chroma.texture = 0.2, True
    look.colors = ChromaColors((1, 1, 1), (250, 250, 250), (5, 6, 7), False)
    look.atmosphere = replace(look.atmosphere, enabled=True, vhs=True, mood="rain")
    return look


def test_a_look_survives_the_round_trip():
    for mode in STYLES:
        look = custom_look(mode)
        back = TrackLook.from_dict(json.loads(json.dumps(look.to_dict())))
        assert back.to_dict() == look.to_dict()
        assert (back.style.font_family, back.style.credit, back.style.text_rgb, back.params.reduce) == ("Arial", False, (10, 200, 30), True)
        assert (back.fx.pl_ink, back.chroma.texture, back.colors.accent, back.atmosphere.mood) == ((9, 8, 7), True, (5, 6, 7), "rain")


def test_a_look_never_holds_what_belongs_to_the_song_or_the_album():
    look = TrackLook()
    look.style = replace(look.style, title="T", artist="A", wm_text="mine", wm_alpha=0.9)
    look.fx.mom_enabled, look.fx.mom_intensity = False, 0.9
    look.atmosphere = replace(look.atmosphere, glitch_spans=((1.0, 2.0, 0.5),))
    back = TrackLook.from_dict(look.to_dict())
    assert (back.style.title, back.style.artist, back.style.wm_text, back.style.wm_alpha) == ("", "", Style.wm_text, Style.wm_alpha)
    assert back.fx.mom_enabled is True and back.atmosphere.glitch_spans == ()


@pytest.mark.parametrize("data", [None, 7, "x", [], {"mode": "neon", "style": 3, "params": [], "fx": "x", "chroma": 1, "preset": 5},
                                  {"style": {"font_frac": "big", "credit": "no", "text_rgb": [1, 2]}, "params": {"blurm": float("nan"), "reduce": 1},
                                   "chroma": {"animation": "fast", "texture": 1}, "chroma_colors": {"background": [999, 0, 0]}}])
def test_untrusted_look_data_falls_back_to_the_defaults(data):
    assert TrackLook.from_dict(data).to_dict() == TrackLook().to_dict()


def test_untrusted_values_are_clamped_and_unknown_keys_ignored():
    look = TrackLook.from_dict({"style": {"font_frac": 9, "wm_text": "x", "evil": 1}, "fx": {"pl_folds": 99, "mom_enabled": False},
                                "chroma": {"animation": 5}, "preset": "p" * 200})
    assert (look.style.font_frac, look.fx.pl_folds, look.chroma.animation, len(look.preset)) == (0.10, 4.0, 1.0, 60)
    assert look.style.wm_text == Style.wm_text and look.fx.mom_enabled is True and not hasattr(look.style, "evil")


def test_the_resolver_picks_the_renderer_of_the_mode():
    assert full_frame_options(TrackLook("standard")) is None
    chroma = full_frame_options(custom_look("chroma"), glitch_spans=((1.0, 2.0, 0.5),), reduced=False, watermark=False)
    assert isinstance(chroma, ChromaOptions) and chroma.animation == 0.2 and not chroma.watermark
    assert chroma.atmosphere.glitch_spans == ((1.0, 2.0, 0.5),) and not chroma.reduced
    assert full_frame_options(custom_look("chroma"), reduced=True).reduced
    pliegue = full_frame_options(custom_look("pliegue"), chorus=(1, 2), reduced=True, palette=((1, 2, 3),))
    assert isinstance(pliegue, PliegueOptions)
    assert (pliegue.folds, pliegue.ink, pliegue.chorus_lines, pliegue.reduced, pliegue.palette) == (4, (9, 8, 7), (1, 2), True, ((1, 2, 3),))


def test_the_default_resolver_values_match_the_renderer_defaults():
    options = full_frame_options(TrackLook("pliegue"))
    assert options == PliegueOptions(font="Segoe Print")
    assert full_frame_options(TrackLook("chroma")) == ChromaOptions()


class Settings(dict):
    def value(self, key, default=None, type=None):  # noqa: A002 - QSettings' own signature
        v = self.get(key, default)
        return type(v) if type is not None and v is not None else v


def test_a_new_album_starts_from_the_editor_settings():
    look = look_from_settings(Settings({"chroma/mode": "pliegue", "chroma/animation": 20, "pliegue/folds": 2, "pliegue/ink": "#0a0b0c",
                                        "chroma/atmosphere": "not json", "wordfx/adapt_bg": False}))
    assert (look.mode, look.chroma.animation, look.fx.pl_folds, look.fx.pl_ink, look.fx.adapt_bg) == ("pliegue", 0.2, 2.0, (10, 11, 12), False)
    assert look_from_settings(Settings()).to_dict() == TrackLook().to_dict()


# ---- the album file ----
def styled_album() -> AlbumProject:
    album = make_album([8000, 8000, 8000])
    album.look = custom_look("chroma")
    album.watermark = AlbumWatermark(False, "me", "right", True, 0.8)
    album.tracks[1].look = custom_look("pliegue")
    album.tracks[1].chorus = (0, 2)
    album.tracks[2].glitch_spans = ((1.0, 2.0, 0.5),)
    return album


def test_inheritance_and_overrides():
    album = styled_album()
    assert [album.look_for(i).mode for i in range(3)] == ["chroma", "pliegue", "chroma"]
    album.look = TrackLook("standard")
    assert [album.look_for(i).mode for i in range(3)] == ["standard", "pliegue", "standard"]  # only inheriting tracks follow


def test_save_and_load_keep_looks_watermark_chorus_and_spans(tmp_path):
    album = styled_album()
    back = load_album(save_album(album, tmp_path / "a.marea-album.json"))
    assert back.look.to_dict() == album.look.to_dict() and back.watermark == album.watermark
    assert [t.look and t.look.to_dict() for t in back.tracks] == [t.look and t.look.to_dict() for t in album.tracks]
    assert [(t.chorus, t.glitch_spans) for t in back.tracks] == [(None, ()), ((0, 2), ()), (None, ((1.0, 2.0, 0.5),))]


def test_a_version_1_album_loads_as_standard_with_the_old_watermark():
    raw = album_to_dict(make_album([8000, 8000]))
    raw["version"] = 1
    del raw["look"], raw["watermark"]
    for track in raw["tracks"]:
        del track["look"], track["chorus"], track["glitch_spans"]
    album = album_from_dict(raw)
    assert album.look.to_dict() == TrackLook().to_dict() and album.watermark == AlbumWatermark()
    assert album.watermark.style_fields() == {k: getattr(Style(), k) for k in ("wm_text", "wm_side", "wm_glyph", "wm_alpha")}
    assert all(t.look is None and t.chorus is None and t.glitch_spans == () for t in album.tracks)


@pytest.mark.parametrize("version", [0, 3, "2", None, 1.0, True])
def test_unknown_versions_are_rejected(version):
    raw = album_to_dict(make_album([8000]))
    raw["version"] = version
    with pytest.raises(ProjectError):
        album_from_dict(raw)


def test_untrusted_album_values_are_dropped():
    raw = album_to_dict(make_album([8000]))
    raw["watermark"] = {"on": "yes", "text": 5, "side": "top", "glyph": "x", "alpha": 40}
    raw["look"] = "chroma"
    raw["tracks"][0] |= {"look": 3, "chorus": [1, "2", -1, 10**9], "glitch_spans": [[1, "x", 2], None]}
    album = album_from_dict(raw)
    assert album.watermark == AlbumWatermark(alpha=1.0) and album.look.mode == "standard"
    assert (album.tracks[0].look, album.tracks[0].chorus, album.tracks[0].glitch_spans) == (None, (1,), ())


# ---- rendering ----
def album_of(*modes, durations=None, **kw) -> AlbumProject:
    album = make_album(durations or [8000] * len(modes), **kw)
    for track, mode in zip(album.tracks, modes):
        track.look = TrackLook(mode)
    return album


def frame_of(album, t_ms, size=SIZE, **kw) -> np.ndarray:
    scene = AlbumScene(album, size, transition_ms=2000, **kw)
    try:
        return scene.snapshot(t_ms).toarray().astype(np.int16)
    finally:
        scene.close()


def test_every_song_is_drawn_with_the_renderer_of_its_look():
    scene = AlbumScene(album_of(*STYLES), SIZE, transition_ms=2000)
    try:
        for i, kind in enumerate((None, ChromaOptions, PliegueOptions)):
            sc = scene._scene(i)
            assert (sc.chroma is None) if kind is None else isinstance(sc.chroma, kind), i
            assert sc.style.title == f"Song {i + 1}" and sc.style.wm_text == Style.wm_text
    finally:
        scene.close()


@pytest.mark.parametrize("a", STYLES)
@pytest.mark.parametrize("b", STYLES)
def test_all_nine_hand_overs(a, b):
    album = album_of(a, b, covers={1: solid((20, 120, 60))})
    scene = AlbumScene(album, SIZE, transition_ms=2000)
    try:
        mid = scene.snapshot(8000).toarray().astype(np.int16)
        alone = []
        for i in (0, 1):
            s = skia.Surface(*SIZE)
            scene._scene(i).render(s.getCanvas())
            alone.append(s.makeImageSnapshot().toarray().astype(np.int16))
        if (a, b) == ("standard", "standard"):
            assert all(np.abs(mid - x).mean() > 0.1 for x in alone)  # neither song's frame: a mix
        else:  # staggered: on the way out at a quarter, and halfway only the incoming backdrop is left, no lyrics of either song
            quarter = scene.snapshot(7600).toarray().astype(np.int16)
            s = skia.Surface(*SIZE)
            scene._scene(0).render(s.getCanvas())
            assert np.abs(quarter - s.makeImageSnapshot().toarray().astype(np.int16)).mean() > 0.1
            album.watermark.on = False
            bare = AlbumScene(album, SIZE, transition_ms=2000)
            try:
                half = bare.snapshot(8000).toarray().astype(np.int16)
                s = skia.Surface(*SIZE)
                bare._scene(1).render_backdrop(s.getCanvas())
                assert np.abs(half - s.makeImageSnapshot().toarray().astype(np.int16)).max() <= 2  # OKLab round trip rounding
            finally:
                bare.close()
        for edge, song in ((7000, 0), (9000, 1)):  # the window's edges are plain single-song frames
            out = scene.snapshot(edge).toarray()
            s = skia.Surface(*SIZE)
            scene._scene(song).render(s.getCanvas())
            assert np.array_equal(out, s.makeImageSnapshot().toarray()), (edge, song)
    finally:
        scene.close()


@pytest.mark.parametrize("modes", [("standard", "standard"), ("chroma", "chroma"), ("pliegue", "pliegue"), ("standard", "chroma"),
                                   ("pliegue", "standard"), ("chroma", "pliegue")])
def test_the_watermark_is_drawn_exactly_once_in_every_frame(modes, monkeypatch):
    calls = []
    real = Scene._watermark

    def count(self, canvas, *a, **kw):
        calls.append(self)
        real(self, canvas, *a, **kw)

    monkeypatch.setattr(Scene, "_watermark", count)
    scene = AlbumScene(album_of(*modes), SIZE, transition_ms=2000)
    try:
        for t in (3000, 7000, 7500, 8000, 8500, 9000, 12000):
            scene.engine.warmup(t)
            calls.clear()
            scene.render(skia.Surface(*SIZE).getCanvas())
            assert len(calls) == 1, t
    finally:
        scene.close()


@pytest.mark.parametrize("mode", STYLES)
def test_the_album_watermark_can_be_switched_off(mode, monkeypatch):
    album = album_of(mode, mode)
    on = [frame_of(album, t) for t in (3000, 8000)]
    album.watermark.on = False
    off = [frame_of(album, t) for t in (3000, 8000)]
    monkeypatch.setattr(Scene, "_watermark", lambda *a, **kw: None)
    for t, shown, hidden in zip((3000, 8000), on, off):
        assert np.array_equal(hidden, frame_of(album, t)) and not np.array_equal(hidden, shown), t


@pytest.mark.parametrize("size", [(270, 480), (480, 270), (360, 360)])
@pytest.mark.parametrize("mode", STYLES)
def test_every_style_draws_in_every_aspect_ratio(mode, size):
    out = frame_of(album_of(mode, mode), 3000, size)
    assert out.shape[:2] == (size[1], size[0]) and out[..., :3].std() > 5


def test_a_song_without_lyrics_renders_in_every_style():
    for mode in STYLES:
        album = album_of(mode, mode)
        album.tracks[1].clip = None
        assert frame_of(album, 12000)[..., 3].min() == 255


@pytest.mark.parametrize("mode", STYLES)
def test_album_reduced_motion_reaches_every_style(mode):
    scene = AlbumScene(album_of(mode), SIZE, params=Params(reduce=True))
    try:
        sc = scene._scene(0)
        assert sc.engine.p.reduce and (sc.chroma is None or sc.chroma.reduced)
    finally:
        scene.close()


def test_full_frame_songs_get_no_moments_and_do_not_slow_the_shared_background(monkeypatch):
    album = album_of("chroma", "standard")
    clip = album.tracks[0].clip
    clip.cinematic.enabled = clip.cinematic.moments.enabled = True
    monkeypatch.setattr("marea.album.scene.plan_for_track", lambda *a, **kw: pytest.fail("a full-frame song got a moment plan"))
    scene = AlbumScene(album, SIZE, transition_ms=2000)
    try:
        assert scene._moment_plan(0) is None and scene._lost_before(1) == 0
        assert scene._scene(0).moments is None and scene._scene(0).cinematic_bg is None
    finally:
        scene.close()
    assert album_moment_plans(album, 2000)[0] is None and clip.cinematic.enabled  # the stored values are kept


def test_a_transparent_background_falls_back_to_the_cover():
    album = album_of("standard", "standard")
    plain = frame_of(album, 3000)
    album.tracks[0].clip.background = BackgroundConfig("transparent")
    assert np.array_equal(frame_of(album, 3000), plain)
    assert album.tracks[0].clip.background.source == "transparent"  # the user's project is not touched


def test_songs_with_one_cover_but_different_background_looks_are_mixed():
    cover = demo_cover()
    album = album_of("standard", "standard", covers={0: cover, 1: cover})
    album.tracks[1].look.style = replace(album.tracks[1].look.style, bg_veil=0.7)
    scene = AlbumScene(album, SIZE, transition_ms=2000)
    try:
        scene.engine.warmup(8000)
        assert not scene._same_look(1, scene._scene(0), scene._scene(1))
        assert scene._scene(0).bg is not scene._scene(1).bg
    finally:
        scene.close()


# ---- effect plans and determinism ----
def test_effect_plans_follow_the_styles_and_are_picklable(tmp_path):
    job, _ = make_job(tmp_path, n_tracks=3)
    album = album_from_dict(job.album)
    for track, mode in zip(album.tracks, STYLES):
        track.look = TrackLook(mode)
    plans = album_wordfx_plans(album)
    assert sorted(plans) == [1, 2]  # Standard only with the Editor's experimental switch
    assert sorted(album_wordfx_plans(album, {"standard": True})) == [0, 1, 2]
    assert plans_digest(pickle.loads(pickle.dumps(plans))) == plans_digest(plans) == plans_digest(album_wordfx_plans(album))
    assert plans_digest(plans) != plans_digest({})


def test_the_work_folder_changes_with_every_look_the_watermark_and_the_plans(tmp_path):
    job, _ = make_job(tmp_path)
    album = album_from_dict(job.album)
    key = R.job_key(job, album)

    def changed(edit) -> str:
        other = album_from_dict(job.album)
        edit(other)
        return R.job_key(dataclasses.replace(job, album=album_to_dict(other)), other)

    edits = [lambda a: setattr(a, "look", TrackLook("chroma")), lambda a: setattr(a.tracks[0], "look", TrackLook("pliegue")),
             lambda a: setattr(a.watermark, "alpha", 0.9), lambda a: setattr(a.watermark, "on", False),
             lambda a: setattr(a.tracks[1], "chorus", (1,)), lambda a: setattr(a.tracks[1], "glitch_spans", ((1.0, 2.0, 0.5),))]
    keys = [changed(e) for e in edits]
    keys.append(R.job_key(dataclasses.replace(job, wordfx=album_wordfx_plans(album, {"standard": True})), album))
    assert key not in keys and len(set(keys)) == len(keys)


def chunk_hashes(project, job, c, ctx) -> list[str]:
    return [hashlib.md5(f.tobytes()).hexdigest() for f in R.render_chunk_frames(project, job, c, ctx)]


@pytest.mark.parametrize("mode", STYLES)
def test_serial_parallel_and_resumed_renders_are_identical_in_every_style(mode, tmp_path):
    job, _ = make_job(tmp_path)
    album = album_from_dict(job.album)
    album.look = TrackLook(mode)
    album.look.atmosphere = replace(album.look.atmosphere, enabled=True, vhs=True)
    job = dataclasses.replace(job, album=album_to_dict(album))
    frames = video_frames(R.render_album(job))
    assert video_frames(R.render_album(dataclasses.replace(job, workers=2, out_path=tmp_path / "parallel.mkv"))) == frames

    folder_job = dataclasses.replace(job, wordfx=album_wordfx_plans(album_from_dict(job.album)))
    folder = R.work_dir(folder_job, album_from_dict(job.album))
    stop = threading.Event()

    def progress(p):
        if p.stage == "render" and p.done >= 2 * FPS:
            stop.set()

    with pytest.raises(R.AlbumRenderCancelled):
        R.render_album(dataclasses.replace(job, out_path=tmp_path / "cut.mkv"), progress, cancelled=stop.is_set)
    assert list(folder.glob("chunk_?????.mkv"))
    assert video_frames(R.render_album(dataclasses.replace(job, out_path=tmp_path / "resumed.mkv"))) == frames


@pytest.mark.parametrize("mode", ["chroma", "pliegue"])
def test_a_scene_started_mid_song_draws_what_a_continuous_one_draws(mode):
    album = album_of(mode)
    album.look = album.tracks[0].look
    album.look.atmosphere = replace(album.look.atmosphere, enabled=True, vhs=True)
    plans = album_wordfx_plans(album)
    run, jump = (AlbumScene(album, SIZE, wordfx_plans=plans) for _ in range(2))
    try:
        run.engine.warmup(0)
        surface = skia.Surface(*SIZE)
        for i in range(1, 7 * 30):
            run.engine.advance(1 / 30)
            run.render(surface.getCanvas())
        assert np.array_equal(surface.makeImageSnapshot().toarray(), jump.snapshot(1000 * (7 * 30 - 1) / 30).toarray())
    finally:
        run.close()
        jump.close()


@pytest.mark.parametrize("mode", STYLES)
def test_the_preview_draws_the_very_frame_the_export_does(mode, tmp_path, qapp):
    job, _ = make_job(tmp_path)
    album = album_from_dict(job.album)
    album.look = TrackLook(mode)
    album.timing = AlbumTiming(RATE, tuple(round(2.2 * RATE) for _ in album.tracks))
    plans = album_wordfx_plans(album)
    job = dataclasses.replace(job, album=album_to_dict(album), wordfx=plans)
    ctx = make_context(False)
    exported = next(iter(R.render_chunk_frames(album, job, 1, ctx))).copy()  # the first frame of the second chunk: t = 1 s
    dialog = AlbumPreviewDialog(album, (0.0, 4400.0), np.zeros((48, 2), np.float32), "t", job.size, transition_ms=1000,
                                prefer_gpu=False, wordfx_plans=plans)
    try:
        scene = dialog.preview._scene_factory(None, job.size, False, None)
        try:
            shown = ctx.make_surface(*job.size)
            scene.engine.warmup(1000, 1 / FPS, R.PREROLL_MS)
            scene.render(shown.getCanvas())
            assert np.array_equal(ctx.read_rgba(shown), exported)
        finally:
            scene.close()
    finally:
        dialog.done(0)
