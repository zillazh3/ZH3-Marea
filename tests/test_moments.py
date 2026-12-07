"""Cinematic moments: long, merged, slow envelopes on the strongest lines; deterministic and identical in preview and export."""
import random

import numpy as np
import pytest
import skia

from marea.audio.analysis import AudioAnalysis
from marea.demo_cover import demo_cover
from marea.demo_song import exact_lyrics
from marea.engine.engine import Params
from marea.export.job import PREROLL_MS, ExportJob, render_frames
from marea.model import cinematic as cine_model
from marea.model.lyrics import Line, Lyrics, Syllable
from marea.model.moments import (
    TUNING, Moment, MomentPlan, MomentSettings, MomentState, _line_scores, build_moments)
from marea.render.gpu import make_context
from marea.render.scene import Scene, Style

WORDS = random.Random(7).sample([
    "amber", "violet", "harbor", "candle", "meadow", "copper", "lantern", "velvet", "orchard", "thunder", "marble", "willow", "ember",
    "pepper", "glacier", "saddle", "tundra", "cobalt", "ribbon", "falcon", "garden", "pillar", "quartz", "rooftop", "sunrise", "tobacco",
    "umbrella", "voyage", "walnut", "yonder", "zephyr", "anchor", "bridge", "canyon", "dolphin", "engine", "forest", "granite", "hammer",
    "island", "jungle", "kettle", "ladder", "mirror", "needle", "oyster", "puzzle", "rocket", "silver", "turtle"], 50)
CHORUS = ["hold me in the tide tonight", "never let the ocean go", "we are the light we are the sea", "carry me home carry me home"]


def mk_line(start_ms, dur_ms, text, hold_ms=0):
    ws = text.split()
    each = dur_ms / len(ws)
    syl = []
    for k, w in enumerate(ws):
        b = start_ms + k * each
        e = b + each + (hold_ms if k == len(ws) - 1 else 0)
        syl.append(Syllable(w, int(b), int(e), word_end=True))
    return Line(int(start_ms), syl[-1].end, "v1", syl)


def song(sections=3, spacing=5000):
    """verse x4 + chorus x4 per section (the last chorus word is held), 3 s lines, 2 s apart, 8 s between sections."""
    lines, t, n = [], 8000, 0
    for _ in range(sections):
        for _ in range(4):
            n += 1
            lines.append(mk_line(t, 3000, " ".join(random.Random(n).sample(WORDS, 5))))  # every verse line is different
            t += spacing
        for k, txt in enumerate(CHORUS):
            lines.append(mk_line(t, 3000, txt, hold_ms=2600 if k == 3 else 0))
            t += spacing
        t += 8000
    return Lyrics(lines)


def grid_analysis(duration_ms, bpm_ms=500.0):
    """A steady 120 bpm grid whose accents sit on every 4th beat, so the bar phase is unambiguous (downbeats at k * 2000 ms)."""
    beats = list(np.arange(0.0, duration_ms, bpm_ms))
    accents = [(b, 1.0) for i, b in enumerate(beats) if i % 4 == 0]
    n = int(duration_ms / 10)
    return AudioAnalysis(rate=100.0, duration_ms=duration_ms, rms=np.full(n, 0.5, np.float32), onset=np.zeros(n, np.float32),
                         contrast=np.zeros(n, np.float32), pauses_ms=[], accents_ms=accents, beat_period_ms=bpm_ms, beats_ms=beats)


def test_every_moment_holds_the_minimum_and_never_snaps():
    ly = song()
    plan = build_moments(ly, MomentSettings(min_duration_s=6.0))
    assert plan.moments
    st = MomentState()
    for m in plan.moments:
        assert m.end_ms - m.start_ms >= 6000.0
        assert m.release_ms >= TUNING.release_ms  # the release always comes on top of the minimum
        env = [m.envelope_at(t) for t in np.arange(m.start_ms - 100, m.fade_end_ms + 100, 1000 / 60)]
        assert max(abs(a - b) for a, b in zip(env, env[1:])) < 0.03  # no frame-to-frame jump anywhere
        assert env[0] == 0.0 and env[-1] == 0.0 and max(env) == 1.0
    a, b = plan.moments[0], plan.moments[0]
    assert plan.sample((a.start_ms - 50) / 1000, st).env == 0.0
    assert 0.0 < plan.sample((a.start_ms + a.pre_ms * 0.9) / 1000, st).env <= TUNING.pre_level  # anticipation: subtle, not on
    assert plan.sample((b.end_ms - 100) / 1000, st).env == 1.0


def test_custom_minimum_is_honoured_and_clamped():
    assert MomentSettings(min_duration_s=1).clamped().min_duration_s == 3.0
    for secs in (3.0, 10.0):
        for m in build_moments(song(), MomentSettings(min_duration_s=secs)).moments:
            assert m.end_ms - m.start_ms >= secs * 1000 - 1e-6
            assert m.pre_ms + m.attack_ms <= m.end_ms - m.start_ms  # tiny minimums scale the ramps down instead of overlapping them


def test_close_lines_merge_into_one_moment():
    first = mk_line(10_000, 2000, CHORUS[0], hold_ms=2600)  # the strong line (held note) ends at 14.6 s
    block = [first, mk_line(15_500, 2000, CHORUS[1])]       # the next one starts 0.9 s later
    filler = [mk_line(30_000 + 5000 * i, 3000, " ".join(WORDS[5 * i:5 * i + 5])) for i in range(4)]
    again = [mk_line(60_000, 2000, CHORUS[0]), mk_line(63_000, 2000, CHORUS[1])]
    plan = build_moments(Lyrics(block + filler + again), MomentSettings(frequency="frequent"))
    near = [m for m in plan.moments if m.start_ms < 25_000]
    assert len(near) == 1 and near[0].start_ms <= first.start and near[0].end_ms >= block[1].end  # one moment over both lines
    for a, b in zip(plan.moments, plan.moments[1:]):
        assert b.start_ms - a.fade_end_ms >= TUNING.cooldown_s[2] * 1000  # and never two moments glued together


@pytest.mark.parametrize("freq,idx", [("rare", 0), ("balanced", 1), ("frequent", 2)])
def test_cooldown_and_rarity(freq, idx):
    plan = build_moments(song(), MomentSettings(frequency=freq))
    for a, b in zip(plan.moments, plan.moments[1:]):
        assert b.start_ms - a.fade_end_ms >= TUNING.cooldown_s[idx] * 1000 - 1e-6
    assert sum(m.fade_end_ms - m.start_ms for m in plan.moments) <= TUNING.max_coverage[idx] * 190_000 + max(
        m.fade_end_ms - m.start_ms for m in plan.moments)


def test_peaks_are_rare_and_stronger_than_soft_ones():
    plan = build_moments(song(), MomentSettings(frequency="frequent"))
    peaks = [m for m in plan.moments if m.tier == "peak"]
    assert 1 <= len(peaks) <= 3
    assert all(m.score >= TUNING.peak_score for m in peaks)
    assert all(p.depth > m.depth for p in peaks for m in plan.moments if m.tier == "soft")
    assert all(p.release_ms > m.release_ms for p in peaks for m in plan.moments if m.tier != "peak")
    assert not any(m.tier == "peak" for m in build_moments(Lyrics([mk_line(1000, 3000, "a b c d e f")]),
                                                           MomentSettings()).moments)  # one bland line is never a peak


def test_chorus_ending_and_held_note_outscore_a_plain_line():
    ly = song()
    sc = _line_scores(ly, TUNING, None, 0.0, None, None, 190_000.0)
    verse, chorus_mid, chorus_last = sc[0], sc[5], sc[7]
    assert chorus_last > chorus_mid > verse  # repeated block > plain; the held last line of the block is the strongest


def test_moments_snap_to_bars_when_there_is_a_beat_grid():
    ly = song()
    plan = build_moments(ly, MomentSettings(), analysis=grid_analysis(200_000.0))
    assert plan.moments
    for m in plan.moments:
        assert m.start_ms % 2000 < 1 or m.start_ms % 2000 > 1999  # starts on a downbeat
        assert m.end_ms % 2000 < 1 or m.end_ms % 2000 > 1999      # and releases on one
        assert m.end_ms - m.start_ms >= 6000.0


def test_limits_keep_every_envelope_inside_them():
    ly = song()
    free = build_moments(ly, MomentSettings(frequency="frequent"))
    lo, hi = 30_000.0, 120_000.0
    plan = build_moments(ly, MomentSettings(frequency="frequent"), start_limit_ms=lo, end_limit_ms=hi)
    assert plan.moments and len(plan.moments) <= len(free.moments)
    for m in plan.moments:
        assert m.start_ms >= lo and m.fade_end_ms <= hi + 1e-6
    assert build_moments(ly, MomentSettings(enabled=False)).moments == []


def test_a_long_sustain_eases_the_slow_motion_back_but_a_short_one_keeps_it():
    from marea.model.moments import TUNING as T
    rate = lambda plan, t_ms: (plan.lost_at(t_ms / 1000 + 0.25) - plan.lost_at(t_ms / 1000 - 0.25)) / 0.5
    long_m = Moment(start_ms=5000.0, end_ms=40_000.0, pre_ms=1200.0, attack_ms=1300.0, release_ms=2500.0, tier="medium", depth=1.0)
    plan = MomentPlan([long_m])
    a0 = long_m.start_ms + long_m.pre_ms + long_m.attack_ms
    assert rate(plan, a0 + 2000.0) == pytest.approx(T.dilation, rel=0.02)  # full slow motion at first
    late = a0 + (T.dilation_hold_s + T.dilation_ease_s + 3.0) * 1000.0
    assert rate(plan, late) == pytest.approx(T.dilation * T.dilation_floor, rel=0.02)  # then it eases back to the floor, still slowing
    lost = np.array([plan.lost_at(x) for x in np.arange(0.0, 50.0, 0.01)])
    assert np.all(np.diff(lost) >= 0.0) and plan.total_lost_s < T.dilation * (long_m.end_ms - a0) / 1000.0
    short = MomentPlan([Moment(start_ms=5000.0, end_ms=12_000.0, pre_ms=1200.0, attack_ms=1300.0, release_ms=2500.0, tier="medium", depth=1.0)])
    assert rate(short, 5000.0 + 1200.0 + 1300.0 + 3000.0) == pytest.approx(T.dilation, rel=0.02)  # a phrase-length sustain never reaches the ease


def test_time_dilation_only_ever_slows_and_never_runs_backwards():
    plan = build_moments(song(), MomentSettings())
    t = np.arange(0.0, 200.0, 0.01)
    lost = np.array([plan.lost_at(x) for x in t])
    assert lost[0] == 0.0 and np.all(np.diff(lost) >= 0.0) and lost[-1] == pytest.approx(plan.total_lost_s)
    assert np.all(np.diff(t - lost) > 0.0)  # the background clock still moves forward, just slower
    assert plan.total_lost_s > 0.0
    assert build_moments(song(), MomentSettings(time_dilation=False)).total_lost_s == 0.0


def test_settings_round_trip_and_old_projects_load():
    cfg = cine_model.CinematicConfig()
    cfg.moments = MomentSettings(intensity=0.9, frequency="rare", min_duration_s=8.0, letterbox=False)
    back = cine_model.from_dict(cine_model.to_dict(cfg))
    assert back.moments == cfg.moments
    old = cine_model.to_dict(cine_model.CinematicConfig())
    old.pop("moments")
    assert cine_model.from_dict(old).moments == MomentSettings(enabled=False)  # saved before the feature: it stays off until the user turns it on
    assert MomentSettings.from_dict({"intensity": "x", "frequency": 3}) == MomentSettings()  # garbage never raises


# ---------------------------------------------------------------- rendering

MOMENT = Moment(start_ms=8000.0, end_ms=20_000.0, pre_ms=1200.0, attack_ms=1300.0, release_ms=2500.0, tier="peak", depth=1.0,
                rgb=(150, 160, 210), saturation=0.9)
MID_MS = 15_000.0  # sustain


def frame_at(size, t_ms, plan, **kw):
    return Scene(exact_lyrics(), demo_cover(), size, moments=plan, **kw).snapshot(t_ms).toarray()


def test_a_moment_changes_the_picture_and_is_deterministic():
    plan = MomentPlan([MOMENT])
    base = frame_at((270, 480), MID_MS, None)
    a, b = frame_at((270, 480), MID_MS, plan), frame_at((270, 480), MID_MS, plan)
    assert np.array_equal(a, b)  # same song time, same pixels
    assert not np.array_equal(a, base)
    assert np.array_equal(frame_at((270, 480), 2000.0, plan), frame_at((270, 480), 2000.0, None))  # outside a moment nothing changes
    still = MomentPlan([MOMENT], time_dilation=False)  # (dilation leaves the background permanently behind, by design: no jump later)
    assert np.array_equal(frame_at((270, 480), 24_000.0, still), frame_at((270, 480), 24_000.0, None))  # nothing is left after the release


@pytest.mark.parametrize("size", [(270, 480), (480, 270), (270, 270)])
def test_letterbox_and_zoom_never_touch_the_header_lyrics_or_watermark(size):
    sc = Scene(exact_lyrics(), demo_cover(), size, moments=MomentPlan([MOMENT]))
    st = sc.stage
    assert 0.0 < sc._lb_cap <= min(st.top(), sc.h - st.bottom(), sc._hdr_box.top())
    z = sc._zoom_cap
    assert z >= 0.0
    cx, cy = st.centerX(), st.centerY()
    assert cx - (cx - st.left()) * (1 + z) >= 0 and cx + (st.right() - cx) * (1 + z) <= sc.w
    assert cy - (cy - st.top()) * (1 + z) >= 0 and cy + (st.bottom() - cy) * (1 + z) <= sc.h
    img = Scene(exact_lyrics(), demo_cover(), size, moments=MomentPlan([MOMENT])).snapshot(MID_MS).toarray()
    bar = int(sc._lb_cap * 0.9)
    assert bar >= 1
    assert (img[:bar, :, :3] == 0).all() and (img[-bar:, :, :3] == 0).all()  # the bars are black ...
    assert (img[int(st.top()) + 2:int(st.bottom()) - 2, :, :3] != 0).any()  # ... and stop short of the lyric stage


def test_alpha_background_gets_no_bars_or_grade():
    from marea.model.background import BackgroundConfig
    cfg = BackgroundConfig()
    cfg.source = "transparent"
    img = Scene(exact_lyrics(), demo_cover(), (270, 480), moments=MomentPlan([MOMENT]), background=cfg).snapshot(MID_MS).toarray()
    assert img[0, :, 3].max() == 0  # still transparent at the top edge: no black bar was painted


def test_moment_layers_add_no_wall_clock_and_reuse_one_state():
    sc = Scene(exact_lyrics(), demo_cover(), (270, 480), moments=MomentPlan([MOMENT]))
    sc.engine.warmup(MID_MS)
    s1 = sc._moments_now()
    assert s1 is not None and s1.env == 1.0 and s1.letterbox > 0 and s1.focus == 1.0
    assert sc._moments_now() is s1  # one state object, reused (no per-frame allocation)


def test_export_frames_equal_the_preview_scene_frame_for_frame():
    plan = MomentPlan([MOMENT])
    ly, size, fps = exact_lyrics(), (270, 480), 60
    job = ExportJob(ly, bytes(demo_cover().encodeToData()), "x.mp4", MID_MS - 1500, MID_MS + 100, size=size, fps=fps, prefer_gpu=False,
                    params=Params(), style=Style(), moments=plan)
    ctx = make_context(False)
    try:
        exported = list(render_frames(job, ctx))
        scene = Scene(ly, skia.Image.MakeFromEncoded(skia.Data.MakeWithCopy(job.cover_png)), size, Params(), Style(), moments=plan)
        scene.clip_start_ms = job.start_ms
        surf = ctx.make_surface(*size)
        scene.engine.warmup(job.start_ms, 1 / fps, PREROLL_MS)
        for i, frame in enumerate(exported):
            if i:
                scene.engine.advance(1 / fps)
            scene.render(surf.getCanvas())
            assert np.array_equal(frame, ctx.read_rgba(surf)), f"frame {i} differs"
        assert len(exported) == job.frames > 60
        assert not np.array_equal(exported[0], exported[-1])
    finally:
        ctx.close()


# ---------------------------------------------------------------- phase 2: marks, breath beat, held notes, spacing, leaks, overlay

def _trigger(moment):
    return moment.start_ms + moment.pre_ms  # a moment starts `pre_ms` before the line that triggered it


def test_marks_force_and_silence_lines_and_survive_a_round_trip():
    ly = song()
    base = build_moments(ly, MomentSettings(frequency="rare"))
    # a plain verse in each section, far apart: all three are forced even though "rare" would never pick them and the budget is small
    verses = [ly.lines[i] for i in (1, 9, 17)]
    plan = build_moments(ly, MomentSettings(frequency="rare", marks={int(ln.start): "on" for ln in verses}))
    forced = [m for m in plan.moments if m.forced]
    assert sorted(round(_trigger(m)) for m in forced) == sorted(ln.start for ln in verses)
    assert all(m.tier in ("medium", "peak") and m.end_ms - m.start_ms >= 6000.0 for m in forced)
    for a, b in zip(plan.moments, plan.moments[1:]):  # automatic picks still keep their distance from the forced ones
        assert b.start_ms - a.fade_end_ms >= TUNING.cooldown_s[0] * 1000 - 1e-6
    # silence the line that triggered the strongest automatic moment: nothing triggers there any more
    top = max(base.moments, key=lambda m: m.score)
    trig = next(ln for ln in ly.lines if abs(ln.start - _trigger(top)) < 1)
    muted = build_moments(ly, MomentSettings(frequency="rare", marks={int(trig.start): "off"}))
    assert not any(abs(_trigger(m) - trig.start) < 1 for m in muted.moments)
    cfg = MomentSettings(marks={1000: "on", 2500: "off"})
    assert MomentSettings.from_dict(cfg.to_dict()) == cfg
    assert MomentSettings.from_dict({"marks": [[5, "bogus"], [7, "on"]]}).marks == {7: "on"}
    assert MomentSettings.from_dict({"marks": 3}) == MomentSettings()  # garbage never raises


def test_only_peaks_get_a_breath_beat_and_it_hushes_then_lands():
    plan = build_moments(song(), MomentSettings(frequency="frequent"))
    assert all(m.key_ms is None for m in plan.moments if m.tier != "peak")
    peaks = [m for m in plan.moments if m.tier == "peak" and m.key_ms is not None]
    assert peaks
    m = peaks[0]
    k = m.key_ms
    assert m.start_ms + m.pre_ms + m.attack_ms + m.breath_ms <= k <= m.end_ms  # the breath fits inside the sustain
    assert m.hush_at(k - m.breath_ms - 1) == 0.0 and m.hush_at(k - 1) > 0.99 and m.hush_at(k + 1000) == 0.0
    assert m.hit_at(k - 1) == 0.0 and m.hit_at(k + 300) > m.hit_at(k + 900) > m.hit_at(k + 2000) > 0.0
    assert m.hit_at(k + 4 * TUNING.hit_tau_ms) == 0.0
    frames = np.arange(k - 800, k + 3500, 1000 / 60)
    for f in (m.hush_at, m.hit_at):
        v = [f(t) for t in frames]
        assert max(abs(a - b) for a, b in zip(v, v[1:])) < 0.25  # the hit is quick but never a one-frame snap
    plan2 = MomentPlan([m])
    assert plan2.lost_at(k / 1000) - plan2.lost_at(k / 1000 - 0.3) >= 0.85 * 0.3  # the background all but stops in the breath
    t = np.arange(0.0, 200.0, 0.01)
    assert np.all(np.diff(t - np.array([plan2.lost_at(x) for x in t])) > 0.0)  # ... but never runs backwards
    st = MomentState()
    quiet = plan2.sample((k - 50) / 1000, st).glow
    landed = plan2.sample((k + 150) / 1000, st).glow
    assert landed > quiet and landed > plan2.sample((k - 1500) / 1000, st).glow  # a hush below the sustain level, then a spike above it


def test_held_words_get_a_glow_extension_that_follows_the_voice():
    from marea.model.moments import _Energy, _holds
    plan = build_moments(song(), MomentSettings())
    for m in plan.moments:
        assert m.holds
        for b, (e, ext) in m.holds.items():
            assert e - b / 1000 >= TUNING.held_word_ms / 1000 - 1e-9 and e < ext <= m.fade_end_ms / 1000 + 1e-9
    approx = Lyrics([Line(ln.start, ln.end, ln.agent, ln.syllables, approx=True) for ln in song().lines])
    assert all(not m.holds for m in build_moments(approx, MomentSettings()).moments)  # invented timings never count as held notes
    line = mk_line(1000, 1500, "ooh")  # a 1.5 s note ending at 2.5 s
    n = 1000
    loud = np.ones(n, np.float32)
    drops = np.concatenate([np.ones(250, np.float32), np.full(n - 250, 0.05, np.float32)])

    def ana(rms):
        return AudioAnalysis(100.0, 10_000.0, rms, rms, rms, [], [], beats_ms=[])

    (_e, ext_loud), = _holds([line], 0.0, 9000.0, 9000.0, _Energy(ana(loud), 0.0)).values()
    (_e, ext_drop), = _holds([line], 0.0, 9000.0, 9000.0, _Energy(ana(drops), 0.0)).values()
    (_e, ext_none), = _holds([line], 0.0, 9000.0, 9000.0, None).values()
    assert ext_loud - 2.5 == pytest.approx(TUNING.hold_ext_max_ms / 1000)
    assert ext_drop - 2.5 == pytest.approx(TUNING.hold_ext_min_ms / 1000)
    assert ext_none - 2.5 == pytest.approx(TUNING.hold_ext_ms / 1000)


def _held_word():
    from marea.model.moments import _words
    for ln in exact_lyrics().lines:
        for b, e in _words(ln):
            if e - b >= 900 and 10_000 <= b <= 35_000:
                return b, e
    raise AssertionError("the demo song has no held word")


def _peak(b, e):
    return Moment(start_ms=b - 7000.0, end_ms=e + 9000.0, pre_ms=1200.0, attack_ms=1300.0, release_ms=2500.0, tier="peak", depth=1.0,
                  rgb=(150, 160, 210), saturation=0.9, key_ms=float(b), breath_ms=450.0, holds={round(b): (e / 1000, e / 1000 + 0.8)})


def test_held_note_glow_lingers_after_the_word_ends():
    b, e = _held_word()
    with_hold, without = _peak(b, e), _peak(b, e)
    without.holds = {}
    t = e + 300.0
    a, c = frame_at((270, 480), t, MomentPlan([with_hold])), frame_at((270, 480), t, MomentPlan([without]))
    diff = a.astype(int)[..., :3].sum(axis=2) - c.astype(int)[..., :3].sum(axis=2)
    assert (diff != 0).any() and diff.sum() > 0 and (diff != 0).mean() < 0.1  # only light, only around the word
    gone = e + 2000.0  # after the extension: identical again
    assert np.array_equal(frame_at((270, 480), gone, MomentPlan([with_hold])), frame_at((270, 480), gone, MomentPlan([without])))


def _spy_words(monkeypatch):
    """Records (text, x, width, stage width, letters, gap, begin ms) of every plain word drawn."""
    seen = []
    orig = Scene._word

    def spy(self, canvas, word, x, line_top, ww, size, ba, da, gap=0.0):
        seen.append((word.text, round(x, 3), ww, self.stage.width(), sum(len(p.text) for p in word.parts), gap, round(word.b * 1000)))
        return orig(self, canvas, word, x, line_top, ww, size, ba, da, gap)

    monkeypatch.setattr(Scene, "_word", spy)
    return seen


@pytest.mark.parametrize("size", [(270, 480), (480, 270), (270, 270)])
def test_letter_tracking_opens_the_sung_line_inside_its_margins(size, monkeypatch):
    seen = _spy_words(monkeypatch)
    b, e = _held_word()
    t = b + 400.0
    frame_at(size, t, None)
    plain = list(seen)
    seen.clear()
    frame_at(size, t, MomentPlan([_peak(b, e)]))
    moved = list(seen)
    assert all(r[5] == 0.0 for r in plain)
    # the focus pull blurs lines more, so a few more of them are drawn: compare the words that are unique on screen in both frames
    uniq = lambda rows: {r[0]: r for r in rows if sum(1 for q in rows if q[0] == r[0]) == 1}
    a, c = uniq(plain), uniq(moved)
    tracked = [k for k in a.keys() & c.keys() if c[k][5] > 0.0]
    assert tracked  # the sung line really opened up
    assert all(c[k][2] == pytest.approx(a[k][2] + c[k][4] * c[k][5]) for k in tracked)  # every word grew by its letters times the gap
    assert all(m[1] >= 0.0 and m[1] + m[2] <= m[3] for m in moved)  # and nothing left the lyric stage


def test_a_held_word_opens_its_letters_while_it_is_held_then_closes_like_the_line(monkeypatch):
    seen = _spy_words(monkeypatch)
    b, e = _held_word()
    held, none = _peak(b, e), _peak(b, e)
    none.holds = {}

    def gap_at(t, m):
        seen.clear()
        frame_at((270, 480), t, MomentPlan([m]))
        return [r[5] for r in seen if r[6] == round(b)]

    during = gap_at(b + 0.9 * (e - b), held)
    assert during and during[0] > gap_at(b + 0.9 * (e - b), none)[0] > 0.0  # opens beyond the line's own tracking
    assert gap_at(e + 900.0, held)[0] == pytest.approx(gap_at(e + 900.0, none)[0])  # past the extension it is the line's again
    assert gap_at(b - 3000.0, held)[0] == pytest.approx(gap_at(b - 3000.0, none)[0])  # before the word it was not opening


def test_soft_moments_and_reduced_motion_leave_the_letters_alone(monkeypatch):
    seen = _spy_words(monkeypatch)
    b, e = _held_word()
    soft = _peak(b, e)
    soft.tier = "soft"
    frame_at((270, 480), b + 400.0, MomentPlan([soft]))
    assert seen and all(r[5] == 0.0 for r in seen)
    seen.clear()
    frame_at((270, 480), b + 400.0, MomentPlan([_peak(b, e)]), params=Params(reduce=True))
    assert seen and all(r[5] == 0.0 for r in seen)


def test_only_peaks_draw_light_leaks():
    st = MomentState()
    for tier, leaks in (("peak", True), ("medium", False), ("soft", False)):
        m = _peak(15_000, 16_000)
        m.tier = tier
        assert (MomentPlan([m]).sample(20.0, st).leak > 0.0) is leaks
    off = MomentPlan([_peak(15_000, 16_000)], grade=False)
    assert off.sample(20.0, st).leak == 0.0  # leaks belong to the colour grade toggle


def test_export_matches_the_scene_through_breath_hit_and_held_glow():
    b, e = _held_word()
    plan = MomentPlan([_peak(b, e)])
    ly, size, fps = exact_lyrics(), (270, 480), 60
    job = ExportJob(ly, bytes(demo_cover().encodeToData()), "x.mp4", b - 500.0, e + 900.0, size=size, fps=fps, prefer_gpu=False,
                    params=Params(), style=Style(), moments=plan)
    ctx = make_context(False)
    try:
        exported = list(render_frames(job, ctx))
        scene = Scene(ly, skia.Image.MakeFromEncoded(skia.Data.MakeWithCopy(job.cover_png)), size, Params(), Style(), moments=plan)
        scene.clip_start_ms = job.start_ms
        surf = ctx.make_surface(*size)
        scene.engine.warmup(job.start_ms, 1 / fps, PREROLL_MS)
        for i, frame in enumerate(exported):
            if i:
                scene.engine.advance(1 / fps)
            scene.render(surf.getCanvas())
            assert np.array_equal(frame, ctx.read_rgba(surf)), f"frame {i} differs"
        assert len(exported) > 90
    finally:
        ctx.close()


def test_the_editor_marks_verses_with_a_right_click_without_moving_the_range(make_window, qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from marea.ui.editor import cinematic_tab
    w = make_window()
    w.show()
    w.load_demo()
    qapp.processEvents()
    e = w.editor
    e.select_range(0, 1)
    asked = []
    monkeypatch.setattr(cinematic_tab.CinematicController, "show_mark_menu", lambda self, row, pos: asked.append(row))
    pos = e.list.visualItemRect(e.list.item(3)).center()
    QTest.mouseClick(e.list.viewport(), Qt.RightButton, Qt.NoModifier, pos)
    assert asked == [3] and (e.first, e.last) == (0, 1)  # the menu was requested; the clip range stayed put
    c = e._cinematic
    assert c.mark_of(3) is None
    c.set_mark(3, "on")
    c.set_mark(4, "off")
    lines = e.project.lyrics.lines
    assert (c.mark_of(3), c.mark_of(4)) == ("on", "off")
    assert e.project.cinematic.moments.marks == {int(lines[3].start): "on", int(lines[4].start): "off"}
    e.list.viewport().grab()  # the delegate paints the markers without raising
    c.moments_edited()  # touching a control must never wipe the marks
    assert len(e.project.cinematic.moments.marks) == 2
    c.set_mark(3, None)
    assert c.mark_of(3) is None and len(e.project.cinematic.moments.marks) == 1


def test_the_timeline_overlay_paints_over_the_preview_only(make_window, qapp):
    w = make_window()
    w.show()
    w.load_demo()
    qapp.processEvents()
    pv = w.editor.preview
    pv.set_range((0.0, 60_000.0))
    pv.set_moments(MomentPlan([MOMENT, _peak(*_held_word())]))
    base = pv.grab().toImage()
    pv.set_moments_timeline(True)
    shown = pv.grab().toImage()
    assert shown != base
    pv.set_moments_timeline(False)
    assert pv.grab().toImage() == base  # the scene frame itself never carries the overlay (so neither does the export)


# ---------------------------------------------------------------- phase 3: clip range, report, signals
from marea.model.moments import _line_signals, score_lines  # noqa: E402


def test_a_clip_plan_keeps_every_envelope_inside_the_clip_and_the_peak_quota_per_clip():
    ly = song()
    full = build_moments(ly, MomentSettings(frequency="frequent"))
    for lo, hi in ((0, 140_000), (20_000, 80_000), (50_000, 70_000), (0, 40_000)):
        plan = build_moments(ly, MomentSettings(frequency="frequent"), range_ms=(lo, hi))
        for m in plan.moments:
            assert m.start_ms >= lo - 1e-6 and m.fade_end_ms <= hi + 1e-6
        assert sum(m.tier == "peak" for m in plan.moments) <= max(1, min(3, round((hi - lo) / 1000 / 75)))
    assert build_moments(ly, MomentSettings(frequency="frequent"), range_ms=(0, max(l.end for l in ly.lines) + 10_000.0)).moments == full.moments  # a range holding the whole song changes nothing
    assert build_moments(ly, MomentSettings(), range_ms=(5000, 5000)).moments == build_moments(ly, MomentSettings()).moments  # empty range = none


def test_scores_are_over_the_whole_song_and_computed_once_for_any_range(monkeypatch):
    import marea.model.moments as M
    ly = song()
    scores = score_lines(ly)
    calls = []
    orig = M._line_scores
    monkeypatch.setattr(M, "_line_scores", lambda *a: calls.append(1) or orig(*a))
    plans = [build_moments(ly, MomentSettings(), range_ms=r, scores=scores) for r in ((0, 60_000), (30_000, 90_000), (60_000, 140_000))]
    assert not calls  # the supplied scores were used: only the cheap selection reran
    assert all(plans) and plans[0].moments != plans[2].moments
    build_moments(ly, MomentSettings())
    assert len(calls) == 1


def test_the_report_says_why_a_line_did_or_did_not_get_a_moment():
    ly = song()
    rep = []
    plan = build_moments(ly, MomentSettings(frequency="rare", marks={int(ly.lines[9].start): "off"}), range_ms=(20_000, 100_000), report=rep)
    assert [i for i, _ in rep] == list(range(len(ly.lines)))
    why = dict(rep)
    triggers = [i for i, r in why.items() if r == "trigger"]
    assert len(triggers) == len(plan.moments) and all(
        r in {"trigger", "covered", "muted", "below_min_score", "no_room_start", "too_short_after_limit", "cooldown", "coverage", "below_priority"}
        for r in why.values())
    assert why[9] == "muted" and why[0] in ("no_room_start", "below_min_score", "too_short_after_limit")  # outside the clip nothing can trigger
    assert any(r in ("cooldown", "coverage") for r in why.values())


def test_the_signal_breakdown_adds_up_to_the_score():
    from marea.model.moments import _combine
    ly = song()
    sig = _line_signals(ly, TUNING, grid_analysis(150_000), 0.0, None, None, 150_000.0)
    assert [round(_combine(s, TUNING), 9) for s in sig] == [round(x, 9) for x in _line_scores(ly, TUNING, grid_analysis(150_000), 0.0, None, None, 150_000.0)]
    assert sig[0]["emotion"] is None and all(0.0 <= v <= 1.0 for s in sig for v in s.values() if v is not None)


def test_the_editor_plans_inside_the_exported_range_and_replans_when_the_selection_changes(make_window, qapp):
    w = make_window()
    w.show()
    w.load_demo()
    qapp.processEvents()
    e = w.editor
    e.project.cinematic.enabled = True
    e.project.cinematic.moments.enabled = True
    e.select_range(0, 2)
    c = e._cinematic
    c.sync_moments()
    first = e.preview._moments
    job = e.build_job(10_000, 30_000)
    assert job.moments is not None and job.moments.moments
    assert all(m.start_ms >= 10_000 and m.fade_end_ms <= 30_000 for m in job.moments.moments)
    full = e.build_job(0, e._full_end_ms(), full=True)
    assert full.moments is not None and full.moments.moments != job.moments.moments
    e.select_range(len(e.project.lyrics.lines) - 4, len(e.project.lyrics.lines) - 1)
    qapp.processEvents()
    assert e.preview._moments is not first  # a new selection is a new plan, and the preview got it
    lo, hi = e._clip_range()
    assert all(m.start_ms >= lo and m.fade_end_ms <= hi for m in (e.preview._moments.moments if e.preview._moments else []))


def test_the_report_tool_explains_the_demo_and_draws_the_timeline(tmp_path, capsys):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("moments_report", Path(__file__).resolve().parent.parent / "tools" / "moments_report.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    out = tmp_path / "t.png"
    assert tool.main(["demo", "--range", "5-50", "--frequency", "frequent", "--png", str(out)]) == 0
    text = capsys.readouterr().out
    assert "MOMENTS (" in text and "trigger" in text and "below_min_score" in text and "no energy signal" in text
    assert out.stat().st_size > 1000


# ---------------------------------------------------------------- phase 4: particles and loops
def test_only_peaks_with_the_grade_on_get_particles():
    st = MomentState()
    for tier, on in (("peak", True), ("medium", False), ("soft", False)):
        m = _peak(15_000, 16_000)
        m.tier = tier
        assert (MomentPlan([m]).sample(20.0, st).particles > 0.0) is on
    assert MomentPlan([_peak(15_000, 16_000)], grade=False).sample(20.0, st).particles == 0.0
    assert MomentPlan([_peak(15_000, 16_000)]).sample(1.0, st).particles == 0.0  # no moment, no embers


def _layer_pixels(size, st, t_s):
    from marea.render.moments import MomentLayer
    layer = MomentLayer(*size)
    surf = skia.Surface(*size)
    surf.getCanvas().clear(skia.ColorSetRGB(20, 20, 30))
    layer._draw_particles(surf.getCanvas(), st, t_s)
    return surf.makeImageSnapshot().toarray().astype(int)[..., :3], layer


def test_particles_are_a_pure_function_of_song_time_and_rebuild_their_sprite_only_when_the_colour_changes():
    st = MomentState()
    st.particles, st.rgb = 0.55, (200, 120, 80)
    a, layer = _layer_pixels((270, 480), st, 31.25)
    b, _ = _layer_pixels((270, 480), st, 31.25)
    assert np.array_equal(a, b)
    assert (a.sum(axis=2) != 20 + 20 + 30).any()  # something was drawn
    other, _ = _layer_pixels((270, 480), st, 33.0)
    assert not np.array_equal(a, other)  # and it moves
    img = layer._sprite((200, 120, 80))
    assert layer._sprite((200, 120, 80)) is img and layer._sprite((10, 20, 30)) is not img


def test_particles_sit_behind_the_lyrics_and_never_on_a_transparent_background():
    import marea.render.moments as RM
    plan = MomentPlan([_peak(10_000, 20_000)])
    with_p = frame_at((270, 480), 15_000.0, plan)
    orig = RM.MomentLayer._draw_particles
    try:
        RM.MomentLayer._draw_particles = lambda self, canvas, st, t: None
        without = frame_at((270, 480), 15_000.0, plan)
    finally:
        RM.MomentLayer._draw_particles = orig
    assert not np.array_equal(with_p, without)
    from marea.model.background import BackgroundConfig
    alpha = frame_at((270, 480), 15_000.0, plan, background=BackgroundConfig(source="transparent"))
    assert alpha[0, :, 3].max() == 0  # no bars, no grade, no embers over an alpha export


def _loop_scene(plan):
    from marea.model.lyrics import Line as L, Lyrics as Ly, Syllable as S
    from marea.model.loop import LoopSpec
    lines = [L(1000, 1800, syllables=[S("First", 1000, 1800)]), L(2500, 3300, agent="v2", syllables=[S("Second", 2500, 3300)])]
    spec = LoopSpec(start_ms=500, first=0, last=1, ticks=210, video_fade_ms=250)
    return Scene(Ly(lines), demo_cover(), (180, 320), loop=spec, moments=plan), spec


def _tick_pixels(scene, tick):
    scene.seek_loop(tick)
    surf = skia.Surface(scene.w, scene.h)
    scene.render(surf.getCanvas())
    return surf.makeImageSnapshot().toarray().astype(float)


def test_a_loop_shows_its_moment_and_still_wraps_seamlessly():
    m = Moment(start_ms=700.0, end_ms=3000.0, pre_ms=200.0, attack_ms=300.0, release_ms=500.0, tier="peak", depth=1.0, rgb=(150, 160, 210), saturation=0.9)
    plan = MomentPlan([m])  # the plan lies inside the loop range [500, 4000]
    plain, _ = _loop_scene(None)
    scene, spec = _loop_scene(plan)
    mid = 100  # 500 + 1667 ms: inside the sustain
    assert not np.array_equal(_tick_pixels(scene, mid), _tick_pixels(plain, mid))  # the moment is drawn in a loop
    assert np.abs(_tick_pixels(scene, 0) - _tick_pixels(scene, spec.ticks)).mean() < 0.03  # env is 0 at both ends: seamless
    assert np.array_equal(_tick_pixels(scene, 0), _tick_pixels(plain, 0))
    assert np.array_equal(_tick_pixels(scene, mid), _tick_pixels(scene, mid))
    a = _tick_pixels(scene, mid)
    _tick_pixels(scene, spec.ticks)
    assert np.array_equal(a, _tick_pixels(scene, mid))  # random seek == sequential
    assert scene._moments_now() is not None and scene._moments_now().lost_s == 0.0  # no slow motion in a loop


def test_loop_export_frames_equal_the_scene_frames_with_moments():
    from marea.model.loop import LoopSpec
    m = Moment(start_ms=700.0, end_ms=3000.0, pre_ms=200.0, attack_ms=300.0, release_ms=500.0, tier="medium", depth=0.7, rgb=(150, 160, 210), saturation=0.9)
    plan = MomentPlan([m])
    ly = exact_lyrics()
    spec = LoopSpec(start_ms=500, first=0, last=1, ticks=120)
    size, fps = (180, 320), 30
    job = ExportJob(ly, bytes(demo_cover().encodeToData()), "x.mp4", spec.start_ms, spec.end_ms, size=size, fps=fps, prefer_gpu=False,
                    params=Params(), style=Style(), loop=spec, moments=plan)
    ctx = make_context(False)
    try:
        exported = list(render_frames(job, ctx))
        scene = Scene(ly, skia.Image.MakeFromEncoded(skia.Data.MakeWithCopy(job.cover_png)), size, Params(), Style(), loop=spec, moments=plan)
        surf = ctx.make_surface(*size)
        step = 60 // fps
        for i, frame in enumerate(exported):
            scene.seek_loop(min(i * step, spec.ticks))
            scene.render(surf.getCanvas())
            assert np.array_equal(frame, ctx.read_rgba(surf)), f"frame {i} differs"
        assert len(exported) >= 60
    finally:
        ctx.close()


# ---------------------------------------------------------------- phase 5: reduced motion, robustness, editor UX
def test_reduced_motion_keeps_colour_and_light_but_nothing_moves():
    b, e = _held_word()
    plan = MomentPlan([_peak(b, e)])
    t = b + 400.0
    calm = Scene(exact_lyrics(), demo_cover(), (270, 480), Params(reduce=True), Style(), moments=plan)
    calm.engine.warmup(t)
    st = calm._moments_now()
    assert st is not None and st.env == 1.0
    for name in ("bg_zoom", "lyric_zoom", "line_scale", "spacing", "particles", "leak", "lost_s"):
        assert getattr(st, name) == 0.0, name  # everything that moves is gone
    assert st.grade > 0 and st.vignette > 0 and st.glow > 1.0 and st.letterbox > 0 and st.focus > 0  # colour, light and bars stay
    assert calm._bg_phase(t / 1000.0) == calm.bg_phase_s  # no slow motion either
    normal = Scene(exact_lyrics(), demo_cover(), (270, 480), Params(), Style(), moments=plan)
    normal.engine.warmup(t)
    assert normal._moments_now().bg_zoom > 0 and normal._bg_phase(t / 1000.0) != normal.bg_phase_s
    a = Scene(exact_lyrics(), demo_cover(), (270, 480), Params(reduce=True), Style(), moments=plan).snapshot(t).toarray()
    assert np.array_equal(a, Scene(exact_lyrics(), demo_cover(), (270, 480), Params(reduce=True), Style(), moments=plan).snapshot(t).toarray())
    plain = Scene(exact_lyrics(), demo_cover(), (270, 480), Params(reduce=True), Style()).snapshot(t).toarray()
    assert not np.array_equal(a, plain)  # still a visible moment


def _export_equals_scene(plan, params, size=(270, 480), background=None, fps=60, frames_from=None, gpu=False):
    b, e = _held_word()
    ly = exact_lyrics()
    kw = {"background": background} if background is not None else {}
    job = ExportJob(ly, bytes(demo_cover().encodeToData()), "x.mp4", b - 200.0, b + 500.0, size=size, fps=fps, prefer_gpu=gpu,
                    params=params, style=Style(), moments=plan, **kw)
    ctx, scene = make_context(gpu), None
    try:
        exported = list(render_frames(job, ctx))
        scene = Scene(ly, skia.Image.MakeFromEncoded(skia.Data.MakeWithCopy(job.cover_png)), size, params, Style(), moments=plan, gpu=ctx.gpu, **kw)
        scene.clip_start_ms = job.start_ms
        surf = ctx.make_surface(*size)
        scene.engine.warmup(job.start_ms, 1 / fps, PREROLL_MS)
        for i, frame in enumerate(exported):
            if i:
                scene.engine.advance(1 / fps)
            scene.render(surf.getCanvas())
            assert np.array_equal(frame, ctx.read_rgba(surf)), f"frame {i} differs"
        assert len(exported) > 30
        return ctx.gpu
    finally:
        if scene is not None and scene.bgvideo is not None:
            scene.bgvideo.close()
        ctx.close()


def test_export_matches_the_scene_with_reduced_motion():
    b, e = _held_word()
    _export_equals_scene(MomentPlan([_peak(b, e)]), Params(reduce=True))


def test_moments_work_over_a_video_background(tmp_path):
    from marea.model.background import BackgroundConfig
    from marea.render.cinematic import probe_video
    from tests.test_video_background import make_video
    res = probe_video(make_video(tmp_path / "bg.mp4", "testsrc2=s=270x480:r=30:d=40"))
    cfg = BackgroundConfig(source="video", video=res)
    b, e = _held_word()
    plan = MomentPlan([_peak(b, e)])
    t = b + 400.0

    def frame(p):
        sc = Scene(exact_lyrics(), demo_cover(), (270, 480), moments=p, background=cfg)
        try:
            return sc.snapshot(t).toarray()
        finally:
            sc.bgvideo is not None and sc.bgvideo.close()

    plain, moved = frame(None), frame(plan)
    assert not np.array_equal(plain, moved) and np.array_equal(moved, frame(plan))  # the moment shows over the video, deterministically
    assert (moved[:6, :, :3] == 0).all() and (moved[-6:, :, :3] == 0).all()  # the letterbox bars are on the video too
    _export_equals_scene(plan, Params(), background=cfg)


def test_the_gpu_path_matches_too_when_there_is_a_gpu():
    b, e = _held_word()
    ctx = make_context(True)
    gpu = ctx.gpu
    ctx.close()
    if not gpu:
        pytest.skip("no GPU context on this machine")
    assert _export_equals_scene(MomentPlan([_peak(b, e)]), Params(), gpu=True)


def test_the_moment_layer_allocates_nothing_per_frame(monkeypatch):
    import marea.render.moments as RM

    class Spy:
        hits = 0

        def __getattr__(self, name):
            if name in ("Paint", "Rect", "Surface", "Path", "Image"):
                Spy.hits += 1
            return getattr(skia, name)

    layer = RM.MomentLayer(270, 480)
    st = MomentState()
    st.env, st.grade, st.vignette, st.letterbox, st.leak, st.particles, st.sat = 1.0, 0.35, 0.45, 0.07, 0.16, 0.55, 0.9
    st.rgb = (150, 160, 210)
    surf = skia.Surface(270, 480)
    layer.draw(surf.getCanvas(), st, 30.0, 1.0)  # warm-up: the leak shader and the sprite are built once per colour
    monkeypatch.setattr(RM, "skia", Spy())
    for k in range(20):
        layer.draw(surf.getCanvas(), st, 30.0, 2.0 + k / 60.0)
        layer.begin_grade(surf.getCanvas(), st) and surf.getCanvas().restore()
    assert Spy.hits == 0


def _editor_with_moments(make_window, qapp):
    w = make_window()
    w.show()
    w.load_demo()
    qapp.processEvents()
    e = w.editor
    e.project.cinematic.enabled = True
    e.project.cinematic.moments.enabled = True
    e.select_range(0, len(e.project.lyrics.lines) - 1)
    e._cinematic.sync_moment_controls()
    e._cinematic.sync_moments()
    return e, e._cinematic


def test_verse_tooltips_say_why_a_line_did_or_did_not_get_a_moment(make_window, qapp):
    from marea.ui import lang
    e, c = _editor_with_moments(make_window, qapp)
    lines = e.project.lyrics.lines
    why = dict(c._mom_report)
    trig = next(i for i, r in why.items() if r == "trigger")
    tip = e.list.item(trig).toolTip()
    assert tip.startswith(lines[trig].text) and lang.t("cinematic.moments.why.trigger") in tip and f"{c._mom_scores[1][trig]:.2f}" in tip
    other = next(i for i, r in why.items() if r == "below_min_score")
    assert lang.t("cinematic.moments.why.belowMinScore") in e.list.item(other).toolTip()
    c.set_mark(other, "off")  # a mark changes the plan, and the tooltip follows
    assert lang.t("cinematic.moments.why.muted") in e.list.item(other).toolTip()
    e.project.cinematic.moments.enabled = False
    c.sync_moments()
    assert all(e.list.item(i).toolTip() == ln.text for i, ln in enumerate(lines))  # moments off: just the line


def test_previous_and_next_moment_jump_the_preview(make_window, qapp, monkeypatch):
    e, c = _editor_with_moments(make_window, qapp)
    assert c._mom_plan and e.btn_mom_prev.isEnabled() and e.btn_mom_next.isEnabled()
    plan = c._mom_plan = MomentPlan([MOMENT, _peak(30_000, 31_000)])  # two known moments: the jump only reads the plan and the position
    seen = []
    monkeypatch.setattr(e.preview, "seek", lambda ms, fast=False: seen.append(ms))
    monkeypatch.setattr(e.preview, "set_playing", lambda on: seen.append(on))
    start0 = e._clip_range()[0]
    first, second = plan.moments[0], plan.moments[1]
    e._pos_ms = 0.0
    c.jump_moment(1)
    assert seen == [first.start_ms - start0, True]
    seen.clear()
    e._pos_ms = first.start_ms - start0 + 1000.0  # inside the first moment
    c.jump_moment(1)
    assert seen[0] == second.start_ms - start0
    seen.clear()
    c.jump_moment(-1)
    assert seen[0] == first.start_ms - start0
    seen.clear()
    e._pos_ms = 0.0
    c.jump_moment(-1)
    assert seen == []  # nothing before the first one
    e.project.cinematic.moments.enabled = False
    c.sync_moments()
    assert not e.btn_mom_prev.isEnabled() and not e.btn_mom_next.isEnabled()


def test_intensity_presets_set_both_controls_and_light_up_only_while_they_match(make_window, qapp):
    from marea.ui.editor.cinematic_tab import INTENSITY_PRESETS
    e, c = _editor_with_moments(make_window, qapp)
    for key, (intensity, freq) in INTENSITY_PRESETS.items():
        c.preset_clicked(key)
        ms = e.project.cinematic.moments
        assert (ms.intensity, ms.frequency) == (pytest.approx(intensity), freq)
        assert e.sl_mom_intensity.value() == round(intensity * 100) and e.cmb_mom_freq.currentData() == freq
        assert [k for k, b in e.btn_mom_presets.items() if b.isChecked()] == [key]
    e.sl_mom_intensity.setValue(60)  # a custom value: no preset is lit
    assert not any(b.isChecked() for b in e.btn_mom_presets.values())
    assert c._mom_plan is not None and e.preview._moments is c._mom_plan


# ---------------------------------------------------------------- review fixes
def test_a_moment_without_an_emotion_colour_never_inherits_the_previous_ones():
    red = Moment(start_ms=1000.0, end_ms=9000.0, pre_ms=500.0, attack_ms=500.0, release_ms=1000.0, tier="peak", depth=1.0, rgb=(250, 20, 20), saturation=1.0)
    bare = Moment(start_ms=20_000.0, end_ms=29_000.0, pre_ms=500.0, attack_ms=500.0, release_ms=1000.0, tier="peak", depth=1.0, rgb=None, saturation=1.0)
    plan, st = MomentPlan([red, bare]), MomentState()
    plan.sample(5.0, st)
    assert st.rgb == (250, 20, 20)
    after = plan.sample(25.0, st).rgb
    assert after == MomentState().rgb  # the neutral colour, the same as when seeking straight there
    assert MomentPlan([red, bare]).sample(25.0, MomentState()).rgb == after


def test_one_bad_mark_does_not_reset_the_other_settings_and_marks_follow_surviving_lines():
    from marea.model.moments import remap_marks
    got = MomentSettings.from_dict({"intensity": 0.9, "frequency": "frequent", "marks": [["x", "on"], [5], [7, "on"], [9, "off"]]})
    assert (got.intensity, got.frequency, got.marks) == (0.9, "frequent", {7: "on", 9: "off"})
    old = Lyrics([mk_line(1000, 1000, "alpha beta"), mk_line(3000, 1000, "gamma delta"), mk_line(5000, 1000, "epsilon zeta")])
    new = Lyrics([mk_line(1200, 1000, "alpha beta"), mk_line(3300, 1000, "gamma delta")])  # re-timed, the last line is gone
    assert remap_marks(old, new, {1000: "on", 3000: "off", 5000: "on", 777: "on"}) == {1200: "on", 3300: "off"}


def test_toggling_reduced_motion_in_a_paused_preview_takes_effect_at_once():
    b, e = _held_word()
    sc = Scene(exact_lyrics(), demo_cover(), (270, 480), Params(), Style(), moments=MomentPlan([_peak(b, e)]))
    sc.engine.warmup(b + 400.0)
    assert sc._moments_now().bg_zoom > 0
    sc.engine.p.reduce = True
    sc.reconfigure()
    assert sc._moments_now().bg_zoom == 0.0
    sc.engine.p.reduce = False
    sc.reconfigure()
    assert sc._moments_now().bg_zoom > 0


def test_the_chorus_search_is_done_once_per_text_even_when_the_audio_offset_changes():
    from marea.model.moments import _repetition
    ly = song()
    score_lines(ly, grid_analysis(150_000), 0.0, None, None, 150_000.0)
    before = _repetition.cache_info().hits
    a = score_lines(ly, grid_analysis(150_000), 40.0, None, None, 150_000.0)  # a dragged offset: only the energy part is new
    assert _repetition.cache_info().hits == before + 1 and len(a) == len(ly.lines)


def test_an_export_does_not_overwrite_the_tooltip_report_and_a_failed_analysis_is_not_retried(make_window, qapp, monkeypatch):
    from marea.ui.editor import cinematic_tab
    e, c = _editor_with_moments(make_window, qapp)
    report = c._mom_report
    assert report
    e.build_job(10_000, 30_000)  # another range: the verse tooltips keep describing the preview's clip
    assert c._mom_report is report
    calls = []
    monkeypatch.setattr(cinematic_tab, "cached_audio_analysis", lambda *a: None)
    monkeypatch.setattr(cinematic_tab, "analyze_audio", lambda *a: calls.append(1) or (_ for _ in ()).throw(ValueError("bad audio")))
    samples = np.zeros((480, 2), np.float32)
    assert c._moment_analysis(e.project, samples, wait=True) is None and len(calls) == 1
    assert c._moment_analysis(e.project, samples, wait=True) is None and len(calls) == 1  # remembered: no retry on every edit


# ---------------------------------------------------------------- phase 6: old projects, shared starts, bundled looks, GPU
def test_moments_are_opt_in_and_older_projects_look_as_they_did():
    assert not cine_model.CinematicConfig().moments.enabled  # new projects: nothing turns itself on
    old = cine_model.to_dict(cine_model.CinematicConfig(enabled=True))
    old.pop("moments")
    back = cine_model.from_dict(old)
    assert back.enabled and back.moments == MomentSettings(enabled=False)  # a re-export of an old project looks as it did
    kept = cine_model.to_dict(cine_model.CinematicConfig(enabled=True, moments=MomentSettings()))
    assert cine_model.from_dict(kept).moments.enabled  # a file that has the key keeps what it says
    hidden = cine_model.to_dict(cine_model.CinematicConfig(moments=MomentSettings()))
    assert cine_model.from_dict(hidden).moments.enabled  # saved now, without the cinematic mode: they are independent
    hidden.pop("moments_standalone")
    assert not cine_model.from_dict(hidden).moments.enabled  # saved back when they needed it: still invisible
    assert cine_model.from_dict(cine_model.to_dict(cine_model.from_dict(old))).moments.enabled is False  # and the choice survives a save


def _duet():
    """Two lines that start at the same time (simultaneous agents) between plain lines."""
    lines = [mk_line(2000, 3000, "alpha beta gamma"), mk_line(9000, 3000, "ooh ooh ooh"), mk_line(9000, 3000, "ahh ahh ahh"), mk_line(30_000, 3000, "delta epsilon zeta")]
    lines[2].agent = "v2"
    return Lyrics(lines)


def test_lines_that_share_a_start_have_marks_of_their_own():
    from marea.model.moments import MARK_STRIDE, mark_keys, mark_start, remap_marks
    ly = _duet()
    keys = mark_keys(ly.lines)
    assert keys == [2000, 9000, 9000 + MARK_STRIDE, 30_000] and [mark_start(k) for k in keys] == [2000, 9000, 9000, 30_000]
    cfg = MomentSettings(marks={keys[1]: "off", keys[2]: "on"})
    assert MomentSettings.from_dict(cfg.to_dict()) == cfg  # the keys survive the JSON round trip
    rep = []
    plan = build_moments(ly, cfg, report=rep)
    why = dict(rep)
    assert why[1] == "muted" and why[2] == "trigger" and any(abs(m.start_ms + m.pre_ms - 9000.0) < 1 and m.forced for m in plan.moments)  # one muted, the other forced
    assert remap_marks(ly, ly, cfg.marks) == cfg.marks  # a replacement with the same lines keeps both


def test_the_editor_marks_the_two_lines_of_a_duet_apart(make_window, qapp):
    e, c = _editor_with_moments(make_window, qapp)
    lines = e.project.lyrics.lines
    lines[3].start = lines[2].start  # two simultaneous lines
    c.set_mark(3, "off")
    assert c.mark_of(3) == "off" and c.mark_of(2) is None  # the first line of the pair is untouched
    c.set_mark(2, "on")
    assert (c.mark_of(2), c.mark_of(3)) == ("on", "off")
    c.set_mark(3, None)
    assert (c.mark_of(2), c.mark_of(3)) == ("on", None)


def test_every_bundled_corriente_carries_moments_settings_and_bajamar_is_the_default():
    from marea.presets.store import PresetStore
    from marea.presets.schema import FIELDS
    store = PresetStore()
    for name in ("Bajamar", "Pleamar", "Niebla", "Abisal"):
        info = store.get(name)
        sec = info.preset["cinematica"]
        # no "mom_enabled": applying a Corriente keeps the user's Moments switch, so nothing turns on by itself
        assert set(sec) == {k for k, v in FIELDS.items() if v[0] == "cinematica"} - {"mom_enabled"}, name
    base = MomentSettings()
    b = store.get("Bajamar").preset["cinematica"]
    assert (b["mom_intensity"], b["mom_frequency"], b["mom_min_duration_s"], b["mom_letterbox"], b["mom_time_dilation"], b["mom_grade"]) == (
        base.intensity, base.frequency, base.min_duration_s, base.letterbox, base.time_dilation, base.grade)
    assert store.get("Pleamar").preset["cinematica"]["mom_frequency"] == "frequent" and not store.get("Niebla").preset["cinematica"]["mom_letterbox"]


_GPU_SCRIPT = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
import numpy as np, skia
from marea.demo_cover import demo_cover
from marea.demo_song import exact_lyrics
from marea.engine.engine import Params
from marea.export.job import PREROLL_MS, ExportJob, render_frames
from marea.model.moments import Moment, MomentPlan
from marea.render.gpu import make_context
from marea.render.scene import Scene, Style
ctx = make_context(True)
if not ctx.gpu:
    print("NOGPU"); sys.exit(0)
ly = exact_lyrics()
b = 44050.0
plan = MomentPlan([Moment(b - 7000.0, b + 9000.0, 1200.0, 1300.0, 2500.0, "peak", 1.0, (150, 160, 210), 0.9, key_ms=b, breath_ms=450.0, holds={round(b): (b / 1000 + 0.9, b / 1000 + 1.7)})])
size, fps = (360, 640), 60
job = ExportJob(ly, bytes(demo_cover().encodeToData()), "x.mp4", b - 300.0, b + 400.0, size=size, fps=fps, prefer_gpu=True, params=Params(), style=Style(), moments=plan)
t0 = time.perf_counter()
frames = list(render_frames(job, ctx))
ms = (time.perf_counter() - t0) / len(frames) * 1000
scene = Scene(ly, skia.Image.MakeFromEncoded(skia.Data.MakeWithCopy(job.cover_png)), size, Params(), Style(), moments=plan, gpu=True)
scene.clip_start_ms = job.start_ms
surf = ctx.make_surface(*size)
scene.engine.warmup(job.start_ms, 1 / fps, PREROLL_MS)
for i, f in enumerate(frames):
    if i:
        scene.engine.advance(1 / fps)
    scene.render(surf.getCanvas())
    if not np.array_equal(f, ctx.read_rgba(surf)):
        print("DIFF", i); sys.exit(1)
print("OK", len(frames), "frames", round(ms, 2), "ms/frame")
ctx.close()
'''


def test_the_real_gpu_path_matches_the_scene_frame_for_frame():
    import os
    import subprocess
    import sys
    from pathlib import Path
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}  # the test session runs Qt offscreen, which has no OpenGL
    root = str(Path(__file__).resolve().parent.parent)
    r = subprocess.run([sys.executable, "-c", _GPU_SCRIPT, root], capture_output=True, text=True, timeout=180, env=env, cwd=root)
    out = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
    if out == "NOGPU":
        pytest.skip("no OpenGL 3.3 context on this machine")
    assert r.returncode == 0 and out.startswith("OK"), (r.stdout, r.stderr[-800:])


# ---------------------------------------------------------------- phase 7: musical signals and live loudness (written, not yet run)
def _rich_analysis(duration_ms, pause_before_line=None, contrast_at=None, lines=None):
    base = grid_analysis(duration_ms)
    n = len(base.rms)
    contrast = np.zeros(n, np.float32)
    if contrast_at is not None:
        contrast[int(contrast_at / 10)] = 0.4
    pauses = [(pause_before_line - 3000.0, pause_before_line - 200.0)] if pause_before_line is not None else []
    return AudioAnalysis(100.0, duration_ms, base.rms, base.onset, contrast, pauses, [], beats_ms=base.beats_ms)


def test_silence_and_build_are_only_scored_when_the_audio_has_them():
    from marea.model.moments import SIGNALS
    ly = song()
    plain = []
    base = score_lines(ly, grid_analysis(150_000), 0.0, None, None, 150_000.0, plain)
    assert all(s["silence"] is None and s["build"] is None for s in plain)  # no data: left out, scores exactly as before
    assert "silence" in SIGNALS and "build" in SIGNALS
    start = ly.lines[4].start
    rich = []
    scores = score_lines(ly, _rich_analysis(150_000, pause_before_line=start, contrast_at=start), 0.0, None, None, 150_000.0, rich)
    assert rich[4]["silence"] == pytest.approx(1.0) and rich[4]["build"] == pytest.approx(1.0)
    assert rich[0]["silence"] == 0.0 and rich[0]["build"] == 0.0  # present, but nothing special at this line
    assert scores[4] > base[4]  # a dramatic re-entry before a build-up outscores the same line without them
    shifted = score_lines(ly, _rich_analysis(150_000, pause_before_line=start + 40.0, contrast_at=start + 40.0), 40.0, None, None, 150_000.0)
    assert shifted[4] == pytest.approx(scores[4])  # the audio offset moves the lookup, like the energy


def test_the_plan_carries_the_loudness_and_the_glow_breathes_with_it_even_without_wordfx():
    import pickle
    ly = song()
    loud = np.full(15_000, 2.0, np.float32)
    quiet = np.zeros(15_000, np.float32)

    def ana(r):
        a = grid_analysis(150_000)
        return AudioAnalysis(a.rate, a.duration_ms, r, a.onset, a.contrast, a.pauses_ms, a.accents_ms, beats_ms=a.beats_ms)

    p_loud = build_moments(ly, MomentSettings(), analysis=ana(loud), audio_offset_ms=100.0)
    p_quiet = build_moments(ly, MomentSettings(), analysis=ana(quiet), audio_offset_ms=100.0)
    assert p_loud.rms_at(10.0) == pytest.approx(2.0) and p_quiet.rms_at(10.0) == 0.0 and build_moments(ly, MomentSettings()).rms_at(10.0) is None
    assert p_loud.rms_at(-5.0) == 2.0 and p_loud.rms_at(1e6) == 2.0  # clamped to the curve
    assert pickle.loads(pickle.dumps(p_loud)).rms_at(10.0) == pytest.approx(2.0)  # it travels inside the export job
    assert p_loud == build_moments(ly, MomentSettings(), analysis=ana(loud), audio_offset_ms=100.0)  # plan equality never compares the arrays
    m = p_loud.moments[0]
    t = (m.start_ms + m.pre_ms + m.attack_ms + 500.0) / 1000.0
    st_loud, st_quiet = MomentState(), MomentState()
    p_loud.sample(t, st_loud, p_loud.rms_at(t))
    p_quiet.sample(t, st_quiet, p_quiet.rms_at(t))
    assert st_loud.glow > st_quiet.glow
    sc = Scene(exact_lyrics(), demo_cover(), (270, 480), moments=p_loud)  # no wordfx plan attached: the scene still takes the plan's loudness
    sc.engine.warmup(t * 1000.0)
    assert sc.wordfx is None and sc._moments_now() is not None


def test_the_report_tool_knows_the_new_signals(capsys):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("moments_report2", Path(__file__).resolve().parent.parent / "tools" / "moments_report.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    assert {"silence", "build"} <= set(tool.ABBR)


# ---------------------------------------------------------------- stanza length: the moment spans the emotional stanza and eases off as it fades
def _falling_energy(duration_ms, drop_at_ms):
    """A flat grid-free analysis whose normalised RMS is strong until `drop_at_ms` and weak after it."""
    n = int(duration_ms / 10)
    rms = np.where(np.arange(n) * 10.0 < drop_at_ms, 0.8, 0.15).astype(np.float32)
    return AudioAnalysis(rate=100.0, duration_ms=duration_ms, rms=rms, onset=np.zeros(n, np.float32), contrast=np.zeros(n, np.float32),
                         pauses_ms=[], accents_ms=[], beat_period_ms=0.0, beats_ms=[])


def _covering(plan, ly, a, b):
    """The moment that spans lines a..b of the song, or None."""
    return next((m for m in plan.moments if m.start_ms <= ly.lines[a].start and m.end_ms >= ly.lines[b].end), None)


def test_a_stanza_moment_covers_the_whole_chorus_not_just_its_last_line():
    ly = song(2)
    phrase = build_moments(ly, MomentSettings(frequency="frequent"), song_ms=100_000.0)
    stanza = build_moments(ly, MomentSettings(length="stanza", frequency="frequent"), song_ms=100_000.0)
    m = _covering(stanza, ly, 4, 7)  # chorus lines 4-7 of the first section
    assert m is not None and _covering(phrase, ly, 4, 7) is None
    assert m.end_ms - m.start_ms > phrase.moments[0].end_ms - phrase.moments[0].start_ms + 8000.0
    assert m.start_ms >= ly.lines[3].end and m.fade_end_ms <= 100_000.0  # inside its own stanza: the verse before it stays out
    assert m.settle_ms > 0.0 and all(p.settle_ms == 0.0 for p in phrase.moments)


def test_the_default_length_is_phrase_for_anything_saved_and_stanza_for_new_projects():
    assert MomentSettings().length == "phrase" and cine_model.CinematicConfig().moments.length == "stanza"
    assert MomentSettings.from_dict({"enabled": True, "intensity": 0.7}).length == "phrase"  # a file without the key keeps what it was made with
    assert MomentSettings.from_dict({"length": "nonsense"}).length == "phrase"
    for length in ("phrase", "stanza"):
        assert MomentSettings.from_dict(MomentSettings(length=length).to_dict()).length == length
    old = cine_model.from_dict({"enabled": True})  # saved before the moments existed
    assert not old.moments.enabled and old.moments.length == "phrase"
    from marea.presets.schema import FxSettings
    assert FxSettings().mom_length == "stanza"


def test_the_moment_eases_off_when_the_energy_falls_and_holds_while_it_stays():
    ly = song(2)
    last = ly.lines[7]
    falls = build_moments(ly, MomentSettings(length="stanza", frequency="frequent"), analysis=_falling_energy(100_000.0, last.end), song_ms=100_000.0)
    stays = build_moments(ly, MomentSettings(length="stanza", frequency="frequent"), analysis=_falling_energy(100_000.0, 10 ** 9), song_ms=100_000.0)
    a, b = _covering(falls, ly, 4, 7), _covering(stays, ly, 4, 7)
    assert a is not None and b is not None
    assert a.end_ms < b.end_ms  # the emotion dissipated with the energy: the moment let go earlier
    assert b.end_ms <= last.end + TUNING.decay_max_ms + 1.0  # and a strong tail is still bounded
    assert a.settle_ms > 0.0


def test_the_settled_envelope_is_continuous_and_never_snaps():
    m = _covering(build_moments(song(2), MomentSettings(length="stanza", frequency="frequent"), song_ms=100_000.0), song(2), 4, 7)
    s = m.end_ms - m.settle_ms
    assert m.envelope_at(s) == pytest.approx(1.0) and m.envelope_at(m.end_ms) == pytest.approx(m.settle_level)
    assert m.envelope_at(m.fade_end_ms) == 0.0 and m.envelope_at(m.start_ms) == 0.0
    vals = [m.envelope_at(t) for t in np.arange(s - 50.0, m.fade_end_ms + 50.0, 10.0)]
    assert max(abs(x - y) for x, y in zip(vals, vals[1:])) < 0.02  # smooth through the sustain -> settle -> release hand-over
    assert all(x >= y - 1e-9 for x, y in zip(vals, vals[1:]))


def test_a_muted_line_ends_the_run_and_a_forced_line_anchors_its_stanza():
    from marea.model.moments import mark_keys
    ly = song(2)
    keys = mark_keys(ly.lines)
    muted = build_moments(ly, MomentSettings(length="stanza", frequency="frequent", marks={keys[5]: "off"}), song_ms=100_000.0)
    m = next(x for x in muted.moments if x.start_ms > ly.lines[3].end and x.end_ms >= ly.lines[7].end)
    assert m.start_ms >= ly.lines[5].end  # the run could not cross the muted line backwards
    forced = build_moments(ly, MomentSettings(length="stanza", frequency="frequent", marks={keys[4]: "on"}), song_ms=100_000.0)
    f = next(x for x in forced.moments if x.forced)
    assert f.start_ms < ly.lines[4].start <= ly.lines[7].end <= f.end_ms


def test_a_stanza_moment_shrinks_to_fit_a_limit_or_a_clip_instead_of_vanishing():
    ly = song(2)
    tight = build_moments(ly, MomentSettings(length="stanza", frequency="frequent"), song_ms=100_000.0, end_limit_ms=44_000.0)
    assert any(m.fade_end_ms <= 44_000.0 for m in tight.moments) and all(m.fade_end_ms <= 44_000.0 for m in tight.moments)
    clip = build_moments(ly, MomentSettings(length="stanza", frequency="frequent"), song_ms=100_000.0, range_ms=(20_000.0, 52_000.0))
    assert clip.moments and all(20_000.0 <= m.start_ms and m.fade_end_ms <= 52_000.0 for m in clip.moments)


def test_stanzas_split_on_gaps_pauses_and_repeated_blocks():
    from marea.model.moments import _stanza_bounds
    ly = song(sections=2)
    bounds = _stanza_bounds(ly.lines, TUNING, None, 0.0)
    assert bounds[0] == (0, 3) and bounds[1] == (4, 7)  # verse | chorus (a repeated block), then the gap before the next section
    long_gap = Lyrics([mk_line(1000, 2000, "alpha beta gamma"), mk_line(4000, 2000, "delta epsilon zeta"), mk_line(12_000, 2000, "eta theta iota")])
    assert _stanza_bounds(long_gap.lines, TUNING, None, 0.0) == [(0, 1), (2, 2)]
    pause = AudioAnalysis(rate=100.0, duration_ms=20_000.0, rms=np.full(2000, 0.5, np.float32), onset=np.zeros(2000, np.float32),
                          contrast=np.zeros(2000, np.float32), pauses_ms=[(5800.0, 6800.0)], accents_ms=[], beat_period_ms=0.0, beats_ms=[])
    close = Lyrics([mk_line(1000, 2000, "alpha beta gamma"), mk_line(3500, 2000, "delta epsilon zeta"), mk_line(6500, 2000, "eta theta iota")])
    assert _stanza_bounds(close.lines, TUNING, None, 0.0) == [(0, 2)] and _stanza_bounds(close.lines, TUNING, pause, 0.0) == [(0, 1), (2, 2)]
    many = Lyrics([mk_line(1000 + 2200 * k, 2000, f"line number {k}") for k in range(20)])
    assert all(b - a + 1 <= TUNING.stanza_max_lines for a, b in _stanza_bounds(many.lines, TUNING, None, 0.0))


def test_bundled_corrientes_carry_stanza_length_and_the_report_tool_accepts_it(capsys):
    import json
    from pathlib import Path
    for f in sorted((Path(__file__).resolve().parent.parent / "assets" / "presets").glob("*.json")):
        assert json.loads(f.read_text(encoding="utf-8"))["cinematica"]["mom_length"] == "stanza", f.name
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import moments_report
    assert moments_report.main(["demo", "--length", "stanza"]) == 0 and "length=stanza" in capsys.readouterr().out


def test_the_length_control_stores_the_choice_and_a_corriente_brings_its_own(make_window, qapp):
    from marea.presets.schema import apply, capture
    w = make_window()
    w.show()
    w.load_demo()
    qapp.processEvents()
    e = w.editor
    assert e.project.cinematic.moments.length == "stanza" and e.cmb_mom_length.currentData() == "stanza"  # a new project
    e.cmb_mom_length.setCurrentIndex(e.cmb_mom_length.findData("phrase"))
    assert e.project.cinematic.moments.length == "phrase"
    raw = capture(*e.look())
    raw["cinematica"]["mom_length"] = "stanza"
    from marea.presets.schema import validate
    e.set_look(*apply(validate(raw).preset, *e.look()))
    assert e.project.cinematic.moments.length == "stanza" and e.cmb_mom_length.currentData() == "stanza"
