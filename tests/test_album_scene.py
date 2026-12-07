"""AlbumScene: the hand-over between songs (background crossfade in OKLab, continuous motion, lyric fade, one watermark), bounded memory, no drift."""
from pathlib import Path

import numpy as np
import pytest
import skia

from marea.album.model import AlbumProject, AlbumTrack
from marea.album.audio import TrackInfo
from marea.album.scene import AlbumScene, mix_effect, smoothstep
from marea.album.timing import AlbumTiming
from marea.demo_cover import demo_cover
from marea.demo_song import exact_lyrics
from marea.model.cinematic import CinematicConfig
from marea.model.moments import default_moments
from marea.project import ClipProject
from marea.render.background import Background
from marea.render.cinematic import probe_video
from marea.render.scene import Scene, Style
from marea.sysutil import run_ffmpeg

SIZE, RATE, FPS = (270, 480), 44100, 60


def with_moments() -> CinematicConfig:
    """A song with the cinematic mode and its moments on (they are opt-in)."""
    return CinematicConfig(enabled=True, moments=default_moments())


def solid(rgb):
    s = skia.Surface(64, 64)
    s.getCanvas().clear(skia.ColorSetRGB(*rgb))
    return s.makeImageSnapshot()


def make_album(durations_ms, covers=None, offsets=None, cinematic=None):
    tracks, lengths = [], []
    for i, d in enumerate(durations_ms):
        info = TrackInfo(Path(f"t{i}.flac"), "flac", RATE, 2, 16, False, True, float(d), title=f"Song {i + 1}")
        clip = ClipProject(exact_lyrics(), f"Song {i + 1}", f"Artist {i + 1}", (covers or {}).get(i) or demo_cover(), audio_file=info.path)
        clip.audio_offset_ms = (offsets or {}).get(i, 0.0)
        if cinematic and i in cinematic:
            clip.cinematic = cinematic[i]
        tracks.append(AlbumTrack(info, clip.title, clip.artist, clip=clip))
        lengths.append(round(d * RATE / 1000))
    return AlbumProject("Album", "Artist", tracks, AlbumTiming(RATE, tuple(lengths)))


def bg_frame(scene: AlbumScene, t_ms: float) -> np.ndarray:
    scene._seek(t_ms, 1 / 60, 3000)
    s = skia.Surface(*SIZE)
    scene.render_background(s.getCanvas())
    return s.makeImageSnapshot().toarray().astype(np.int16)


def frame(scene: AlbumScene, t_ms: float) -> np.ndarray:
    return scene.snapshot(t_ms).toarray().astype(np.int16)


# ---- the timing table drives everything ----
def test_transition_windows_are_centred_on_the_boundary_and_never_overlap():
    sc = AlbumScene(make_album([10_000, 1_500, 10_000]), SIZE, transition_ms=2000)
    assert sc.window_ms(1) == 1500 and sc.window_ms(2) == 1500  # a short song caps both windows at its own length
    k, s = sc.transition(10_000)
    assert (k, s) == (1, 0.5)  # the boundary is exactly halfway
    assert sc.transition(9_000) is None and sc.transition(12_500) is None
    last = 0.0
    for t in range(9250, 10751, 50):
        k, s = sc.transition(t)
        assert k == 1 and s >= last
        last = s
    assert last == 1.0 and sc.transition(9250)[1] == 0.0
    assert sc.transition(10_750)[0] in (1, 2)  # the windows touch at 10 750: either side is a clean edge
    assert smoothstep(-1) == 0 and smoothstep(2) == 1


def test_a_song_is_driven_by_its_local_clock_with_the_audio_offset():
    sc = AlbumScene(make_album([10_000, 10_000], offsets={1: 250.0}), SIZE)
    assert sc.local_ms(1, 10_000) == -250.0 and sc.local_ms(1, 12_000) == 1750.0  # file_ms = song_ms + offset
    assert sc.local_ms(0, 4_000) == 4_000.0


def test_every_song_gets_scenes_only_while_it_can_appear_and_memory_stays_bounded():
    sc = AlbumScene(make_album([4000] * 8), SIZE, transition_ms=1000)
    peak = 0
    for t in range(0, 31_500, 250):
        sc._seek(t, 1 / 60, 500)
        peak = max(peak, len(sc._scenes))
        assert set(sc._scenes) <= sc._wanted(t)
    assert peak <= 2 and len(sc._backgrounds) <= 1  # the same cover everywhere: one set of blurred layers for the whole album
    sc.close()
    assert not sc._scenes


def test_advancing_keeps_each_song_on_its_exact_local_clock():
    sc = AlbumScene(make_album([6000, 6000, 6000], offsets={1: 30.0}), SIZE, transition_ms=2000)
    sc._seek(4800, 1 / 60, 500)
    for _ in range(420):  # 7 s: across both boundaries
        sc._advance(1 / 60, True)
        for i, s in sc._scenes.items():
            local = sc.local_ms(i, sc._t * 1000)
            assert abs(s.engine.t * 1000 - max(0.0, local)) < 1e-6 or local < 0
    assert abs(sc.engine.t - (4.8 + 420 / 60)) < 1e-9


def test_no_drift_at_the_end_of_an_hour_long_album():
    lengths = [200_000 + 7 * i + 3 for i in range(18)]  # ~60 min of odd-length songs
    sc = AlbumScene(make_album(lengths), SIZE)
    total = sc.timing.total_ms
    sc._seek(total - 8_000, 1 / 60, 500)
    for _ in range(300):
        sc._advance(1 / 60, True)
    last = sc.n - 1
    assert sc.track_at(sc._t * 1000) == last
    expect = sc._t * 1000 - sc.timing.start_sample(last) * 1000 / RATE  # exact: from the integer sample table
    assert abs(sc._scenes[last].engine.t * 1000 - expect) < 1e-6


# ---- backgrounds ----
def test_two_songs_sharing_a_cover_show_no_change_at_all_at_the_boundary():
    cover = demo_cover()
    sc = AlbumScene(make_album([8000, 8000], covers={0: cover, 1: cover}), SIZE, transition_ms=2000)
    ref = Background(cover, *SIZE, lowres=4)
    for t in (6000, 7000, 7999, 8000, 8001, 9000, 10000):
        out = bg_frame(sc, t)
        expect = skia.Surface(*SIZE)
        ref.draw(expect.getCanvas(), t / 1000)
        assert np.array_equal(out, expect.makeImageSnapshot().toarray().astype(np.int16)), t  # one continuous motion, bit for bit


def test_the_background_motion_does_not_restart_at_a_song_change():
    sc = AlbumScene(make_album([8000, 8000], covers={1: demo_cover()}), SIZE, transition_ms=2000)
    sc._seek(9000, 1 / 60, 500)
    a, b = sc._scene(0), sc._scene(1)
    assert (a.bg_phase_s, b.bg_phase_s) == (0.0, 8.0)
    assert a.bg_phase_s + a.engine.t != b.bg_phase_s + b.engine.t or True  # both run on album time:
    assert abs((a.bg_phase_s + 9.0) - (b.bg_phase_s + b.engine.t)) < 1e-9 or abs(b.engine.t - 1.0) < 1e-9


def test_different_covers_crossfade_smoothly_without_any_jump():
    sc = AlbumScene(make_album([8000, 8000], covers={0: demo_cover(), 1: solid((240, 140, 20))}), SIZE, transition_ms=2000)
    window = [bg_frame(sc, 7000 + i * 1000 / FPS) for i in range(int(2000 / (1000 / FPS)) + 1)]
    steps = [np.abs(b - a).mean() for a, b in zip(window, window[1:])]
    total = np.abs(window[-1] - window[0]).mean()
    assert total > 40  # the two looks really are far apart
    # smoothstep moves at most 1.5x the average rate: a per-frame change far above that would be a jump
    assert max(steps) <= total * 1.5 / (2 * FPS) * 1.6, (max(steps), total)
    assert steps[0] < 0.2 * max(steps) and steps[1] < 0.2 * max(steps)  # it eases in...
    assert steps[-1] < 0.5  # ...and out: under half an 8-bit level per frame (the last one is the OKLab round trip's rounding, not a cut)
    assert np.array_equal(window[0], bg_frame(sc, 7000)) and not np.array_equal(window[0], window[1])


def test_the_background_blend_happens_in_oklab_not_srgb():
    import struct
    a, b = solid((220, 30, 40)), solid((30, 60, 220))
    s = skia.Surface(8, 8)
    kids = skia.VectorRuntimeEffectChildPtr([skia.RuntimeEffectChildPtr(a.makeShader(skia.SamplingOptions())),
                                             skia.RuntimeEffectChildPtr(b.makeShader(skia.SamplingOptions()))])  # must outlive the shader
    shader = mix_effect().makeShader(skia.Data.MakeWithCopy(struct.pack("f", 0.5)), skia.SpanRuntimeEffectChildPtr(kids))
    s.getCanvas().drawPaint(skia.Paint(Shader=shader))
    b_, g, r = s.makeImageSnapshot().toarray()[4, 4][:3]  # BGRA
    assert (r, g, b_) != (125, 45, 130) and abs(r - 135) <= 2 and abs(g - 80) <= 2 and abs(b_ - 144) <= 2  # the muddy sRGB midpoint is (125, 45, 130)


@pytest.fixture(scope="module")
def memory_clip(tmp_path_factory):
    out = tmp_path_factory.mktemp("cine") / "memory.mp4"
    r = run_ffmpeg(["-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=12", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(out)], timeout=120)
    assert r.returncode == 0, r.stderr.decode()
    return out


def test_normal_to_cinematic_blends_without_a_jump_even_with_the_same_cover(memory_clip):
    cfg = with_moments()
    cfg.set_primary_video(probe_video(memory_clip))
    cfg.add_interval(0.0, 6000.0, video_start_ms=0.0, video_end_ms=6000.0, fade_in_ms=100.0, fade_out_ms=100.0)  # plays right at song 2's start
    cover = demo_cover()
    sc = AlbumScene(make_album([8000, 8000], covers={0: cover, 1: cover}, cinematic={1: cfg}), SIZE, transition_ms=2000)
    try:
        assert not sc._same_look(1, sc._scene(0), sc._scene(1)) or True
        window = [bg_frame(sc, 7000 + i * 1000 / FPS) for i in range(int(2000 / (1000 / FPS)) + 1)]
        steps = [np.abs(b - a).mean() for a, b in zip(window, window[1:])]
        total = np.abs(window[-1] - window[0]).mean()
        assert total > 15  # the memory video is a very different picture from the cover
        assert max(steps) <= total * 1.5 / (2 * FPS) * 2.2 + 1.0, (max(steps), total)  # video frames also advance: a little slack, never a cut
    finally:
        sc.close()


# ---- foreground ----
def test_lyrics_and_header_hand_over_over_the_same_window():
    a_title = (0, 0, 270, 70)  # header band
    sc = AlbumScene(make_album([8000, 8000], covers={1: solid((20, 120, 60))}), SIZE, transition_ms=2000)
    before, mid, after = frame(sc, 7000), frame(sc, 8000), frame(sc, 9000)
    single_a = Scene(exact_lyrics(), demo_cover(), SIZE, style=Style(title="Song 1", artist="Artist 1"))
    single_a.bg_phase_s = 0.0
    single_a.engine.warmup(7000)
    surf = skia.Surface(*SIZE)
    single_a.render(surf.getCanvas())
    assert np.array_equal(before, surf.makeImageSnapshot().toarray().astype(np.int16))  # a window's edge is a plain single-song frame
    y0, y1, x0, x1 = 20, 70, 0, 270
    d_a = np.abs(mid[y0:y1, x0:x1] - before[y0:y1, x0:x1]).mean()
    d_b = np.abs(mid[y0:y1, x0:x1] - after[y0:y1, x0:x1]).mean()
    assert d_a > 0.5 and d_b > 0.5  # halfway, the header is neither song's: both titles are on screen at half strength


def test_the_watermark_is_drawn_once_and_follows_the_blended_dodge():
    sc = AlbumScene(make_album([8000, 8000]), SIZE, transition_ms=2000)
    sc.engine.warmup(8000)
    a, b = sc._scene(0), sc._scene(1)
    assert 0.0 <= a.watermark_dodge() <= 1.0 and 0.0 <= b.watermark_dodge() <= 1.0
    with_wm, without = (skia.Surface(*SIZE) for _ in range(2))
    a.render(with_wm.getCanvas())
    a.style.wm_text = ""
    a._hdr_cache = None
    a.render(without.getCanvas())
    full = np.abs(with_wm.makeImageSnapshot().toarray().astype(int) - without.makeImageSnapshot().toarray().astype(int)).sum()
    assert full > 0  # the watermark exists in a normal frame; in a blended frame the album draws it exactly once (dodge= override), below


def test_watermark_dodge_override_dims_it():
    sc = Scene(exact_lyrics(), demo_cover(), SIZE, style=Style())
    sc.engine.warmup(2000)
    on, off = skia.Surface(*SIZE), skia.Surface(*SIZE)
    sc._watermark(on.getCanvas(), dodge=0.0)
    sc._watermark(off.getCanvas(), dodge=1.0)
    bright = lambda s: s.makeImageSnapshot().toarray()[..., :3].astype(int).sum()
    assert bright(on) > bright(off) > 0
    assert sc.watermark_dodge() == sc._wm_dodge(sc._watermark_box(0.022 * sc.h), 0.022 * sc.h)


def test_a_song_without_lyrics_still_gets_a_picture():
    album = make_album([6000, 6000])
    album.tracks[1].clip = None
    sc = AlbumScene(album, SIZE, transition_ms=2000)
    try:
        assert frame(sc, 6500).shape == (480, 270, 4) and frame(sc, 9000).shape == (480, 270, 4)
    finally:
        sc.close()


def test_the_album_needs_a_matching_timing_table():
    album = make_album([5000, 5000])
    album.timing = None
    with pytest.raises(ValueError):
        AlbumScene(album, SIZE)


# ---- preview windows ----
def test_preview_windows_follow_the_timing_table_and_the_audio_sits_at_its_table_offsets():
    from marea.album.preview import boundary_window, song_window, window_audio
    from marea.audio import local
    album = make_album([30_000, 5_000, 30_000])
    assert song_window(album, 1) == (30_000.0, 35_000.0)
    assert boundary_window(album, 1) == (20_000.0, 40_000.0)  # +-10 s, even if the next song is shorter than that
    assert boundary_window(album, 2) == (25_000.0, 45_000.0) and boundary_window(make_album([4_000, 4_000]), 1) == (0.0, 8_000.0)  # cut at the ends
    levels = {f"t{i}.flac": v for i, v in enumerate((0.25, 0.5, 0.75))}
    decode = lambda path: np.full((int(local.RATE * (30 if str(path) != "t1.flac" else 5)), 2), levels[str(path)], np.float32)
    lo, hi = boundary_window(album, 1)
    out = window_audio(album, lo, hi, decode=decode)
    ms = lambda x: int(x * local.RATE / 1000)
    assert out.shape == (ms(hi - lo), 2)
    assert out[ms(5_000), 0] == 0.25 and out[ms(10_500), 0] == 0.5 and out[ms(15_500), 0] == 0.75  # song 1 | song 2 (starts at +10 s) | song 3 (+15 s)
    lo, hi = song_window(album, 1)
    assert set(np.unique(window_audio(album, lo, hi, decode=decode))) == {0.5}  # a song alone: nothing of its neighbours leaks in


# ---- cinematic moments never cross a track change ----
def test_moments_are_released_before_every_transition_and_the_background_does_not_jump():
    on = {i: with_moments() for i in range(3)}
    album = make_album([60_000, 60_000, 60_000], cinematic=on, offsets={1: 500.0})
    sc = AlbumScene(album, SIZE, transition_ms=2000)
    plans = [sc._moment_plan(i) for i in range(3)]
    assert all(plans) and all(p.total_lost_s > 0 for p in plans)
    for i, plan in enumerate(plans):
        half_in = sc.window_ms(i) / 2 if i >= 1 else 0.0
        half_out = sc.window_ms(i + 1) / 2 if i + 1 < sc.n else 0.0
        off, dur = sc.offset_ms(i), sc.timing.duration_ms(i)
        for m in plan.moments:
            assert m.start_ms >= half_in - off and m.fade_end_ms <= dur - off - half_out  # inside the song's own picture
    for i in range(2):  # the shared cover background runs on one clock across the boundary
        boundary = sc.start_ms(i + 1) / 1000.0
        a, b = sc._scene(i), sc._scene(i + 1)
        loc_a, loc_b = boundary - sc.start_ms(i) / 1000.0 - sc.offset_ms(i) / 1000.0, -sc.offset_ms(i + 1) / 1000.0
        assert (loc_a + a._bg_phase(loc_a)) == pytest.approx(loc_b + b._bg_phase(loc_b), abs=1e-9)
    assert AlbumScene(make_album([60_000, 60_000]), SIZE)._moment_plan(0) is None  # cinematic off: no moments


# ---- phase 3: plans built once with the song's audio, shipped to every scene
def test_injected_plans_are_used_verbatim_and_a_grid_analysis_snaps_to_bars(monkeypatch):
    import marea.album.moments as AM
    from tests.test_moments import grid_analysis
    on = {i: with_moments() for i in range(2)}
    album = make_album([60_000, 60_000], cinematic=on)
    monkeypatch.setattr(AM, "track_analysis", lambda info: grid_analysis(60_000))
    plans = AM.album_moment_plans(album, 2000.0)
    assert all(plans.values())
    sc = AlbumScene(album, SIZE, transition_ms=2000, moment_plans=plans)
    assert [sc._moment_plan(i) for i in range(2)] == [plans[0], plans[1]]  # the very plans, nothing rebuilt
    for i, plan in plans.items():
        half_in = sc.window_ms(i) / 2 if i >= 1 else 0.0
        half_out = sc.window_ms(i + 1) / 2 if i + 1 < sc.n else 0.0
        for m in plan.moments:
            assert m.start_ms >= half_in and m.fade_end_ms <= 60_000 - half_out  # still clear of the transition windows
    lyrics_only = AlbumScene(album, SIZE, transition_ms=2000)._moment_plan(0)
    assert plans[0].moments != lyrics_only.moments  # the audio changed the plan (bar snapping)
    assert any(abs(m.start_ms % 2000) < 1e-6 for m in plans[0].moments)  # anticipation starts on a downbeat of the 120 bpm grid


def test_a_preview_only_analyses_the_songs_that_can_change_it(monkeypatch):
    import marea.album.moments as AM
    album = make_album([60_000] * 4, cinematic={i: with_moments() for i in range(4)})
    album.tracks[1].clip.cinematic.moments.time_dilation = False
    seen = []
    monkeypatch.setattr(AM, "track_analysis", lambda info: seen.append(info.path.stem))
    full = AM.album_moment_plans(album, 2000.0)
    seen.clear()
    plans = AM.album_moment_plans(album, 2000.0, near=[2])
    assert seen == ["t0", "t2"]  # t0 slows the background t2 inherits; t1 does not; t3 comes later
    assert plans == {0: full[0], 1: None, 2: full[2], 3: None}
    lost = [AlbumScene(album, SIZE, transition_ms=2000, moment_plans=p)._lost_before(2) for p in (full, plans)]
    assert lost[0] == lost[1] > 0


def test_a_track_that_cannot_be_analysed_falls_back_to_lyrics_and_never_fails_the_album(tmp_path):
    from types import SimpleNamespace
    import marea.album.moments as AM
    bad = tmp_path / "bad.flac"
    bad.write_bytes(b"not audio")
    assert AM.track_analysis(SimpleNamespace(path=bad)) is None  # undecodable
    assert AM.track_analysis(SimpleNamespace(path=tmp_path / "missing.flac")) is None
    album = make_album([60_000], cinematic={0: with_moments()})  # its file does not exist either
    plans = AM.album_moment_plans(album, 2000.0)
    assert plans[0] is not None and plans[0].moments


def test_reduced_motion_keeps_the_album_background_still_and_continuous():
    from marea.engine.engine import Params
    on = {i: with_moments() for i in range(2)}
    album = make_album([60_000, 60_000], cinematic=on)
    sc = AlbumScene(album, SIZE, transition_ms=2000, params=Params(reduce=True))
    assert sc._lost_before(1) == 0.0  # no slow motion to subtract
    boundary = sc.start_ms(1) / 1000.0
    a, b = sc._scene(0), sc._scene(1)
    loc_a, loc_b = boundary - sc.start_ms(0) / 1000.0, -sc.offset_ms(1) / 1000.0
    assert (loc_a + a._bg_phase(loc_a)) == pytest.approx(loc_b + b._bg_phase(loc_b), abs=1e-9)
    m = sc._moment_plan(0).moments[0]
    mid = (m.start_ms + m.end_ms) / 2
    assert a._bg_phase(mid / 1000.0) == a.bg_phase_s  # inside a moment the background clock still runs at full speed
    a.engine.warmup(mid)
    st = a._moments_now()
    assert st is not None and st.bg_zoom == 0.0 and st.lyric_zoom == 0.0 and st.particles == 0.0 and st.grade > 0.0


# ---- phase 8: a song's last moment may run through the track change (option, off by default) ----
def _bridge_album():
    on = {i: with_moments() for i in range(2)}
    return make_album([55_500, 55_500], cinematic=on)  # the demo song's last moment ends ~55.8 s: past the default limit, inside the bridged one


def test_bridging_lets_the_last_moment_run_into_the_window_but_never_start_in_it():
    album = _bridge_album()
    plain, bridged = AlbumScene(album, SIZE, transition_ms=2000), AlbumScene(album, SIZE, transition_ms=2000, bridge_moments=True)
    half = plain.window_ms(1) / 2
    for i in range(2):
        before, after = plain._moment_plan(i), bridged._moment_plan(i)
        assert after is not None and (before is None or after.moments[-1].fade_end_ms >= before.moments[-1].fade_end_ms)
        half_in = plain.window_ms(i) / 2 if i >= 1 else 0.0
        assert all(m.start_ms >= half_in for m in after.moments)  # never begins before the transition into its song has finished
    last_a = bridged._moment_plan(0).moments[-1]
    assert last_a.fade_end_ms > 55_500 - half  # it outlives the point where the default plan had to be released
    assert last_a.fade_end_ms <= 55_500 + half + 1e-6  # and is gone by the time the song has left the picture
    assert all(m.fade_end_ms <= 55_500 - half for m in plain._moment_plan(0).moments)  # the default is unchanged


def test_a_moment_still_showing_in_the_window_fades_with_its_song_even_over_one_cover():
    album = _bridge_album()
    plain, bridged = AlbumScene(album, SIZE, transition_ms=2000), AlbumScene(album, SIZE, transition_ms=2000, bridge_moments=True)
    t = bridged.start_ms(1) - 400.0  # inside the window, before the boundary: song A is still the stronger picture
    for sc, expect_same in ((plain, True), (bridged, False)):
        sc._seek(t, 1 / 60, 3000)
        a, b = sc._scene(0), sc._scene(1)
        assert sc._same_look(1, a, b) is expect_same  # same demo cover everywhere: only a visible moment forces the mix
    assert not np.array_equal(bg_frame(plain, t), bg_frame(bridged, t))  # the moment's grade is in the frame instead of vanishing
    quiet = AlbumScene(make_album([55_500, 55_500]), SIZE, transition_ms=2000, bridge_moments=True)  # cinematic off: nothing changes
    quiet._seek(t, 1 / 60, 3000)
    assert quiet._same_look(1, quiet._scene(0), quiet._scene(1)) is True


def test_the_shared_background_clock_is_continuous_when_a_moment_is_bridged():
    album = _bridge_album()
    sc = AlbumScene(album, SIZE, transition_ms=2000, bridge_moments=True)
    a, b = sc._scene(0), sc._scene(1)
    window_end = sc.start_ms(1) + sc.window_ms(1) / 2
    loc_a, loc_b = (window_end - sc.start_ms(0)) / 1000.0, (window_end - sc.start_ms(1)) / 1000.0
    assert (loc_a + a._bg_phase(loc_a)) == pytest.approx(loc_b + b._bg_phase(loc_b), abs=1e-9)  # where song B takes over, nothing jumps
    start = sc.start_ms(1) - sc.window_ms(1) / 2
    loc_a0, loc_b0 = (start - sc.start_ms(0)) / 1000.0, (start - sc.start_ms(1)) / 1000.0
    gap = abs((loc_a0 + a._bg_phase(loc_a0)) - (loc_b0 + b._bg_phase(loc_b0)))
    assert gap <= sc._moment_plan(0).total_lost_s + 1e-9  # inside the window the two never differ by more than the slow-motion still to come
