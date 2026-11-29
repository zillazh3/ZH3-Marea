"""Song intensity: curve, loud spans and rises."""
from dataclasses import replace

import numpy as np

from marea.model.chroma import AtmosphereOptions
from marea.model.lyrics import Line, Lyrics, Syllable
from marea.render.intensity import RATE, Intensity
from marea.wordfx.plan import build_plan


def song(seconds=40):
    return Lyrics([Line(1000 * i, 1000 * i + 900, syllables=[Syllable("la", 1000 * i, 1000 * i + 900)]) for i in range(seconds)])


def with_rms(values_per_second, offset_ms=0.0):
    ly = song()
    plan = build_plan(ly, track_id="int")
    return ly, replace(plan, rms=np.repeat(np.asarray(values_per_second, dtype=np.float32), 100), rms_rate=100.0, audio_offset_ms=offset_ms)


QUIET_LOUD_QUIET = [0.1] * 10 + [0.95] * 10 + [0.1] * 20


def test_curve_follows_the_audio_and_is_deterministic():
    ly, plan = with_rms(QUIET_LOUD_QUIET)
    a, b = Intensity.build(plan, ly), Intensity.build(plan, ly)
    assert a.source == "audio" and np.array_equal(a.curve, b.curve)
    assert a.at(15.0) > 0.9 and a.at(3.0) < 0.1 and a.at(30.0) < 0.1
    assert 0.0 <= a.at(-5) <= 1.0 and 0.0 <= a.at(500) <= 1.0


def test_loud_stretch_becomes_one_span_and_one_rise():
    ly, plan = with_rms(QUIET_LOUD_QUIET)
    it = Intensity.build(plan, ly)
    (start, end, amount), = it.spans()
    assert 8.5 < start < 11.5 and 18.5 < end < 21.5 and 0.35 <= amount <= 1.0
    (rise,) = it.rises()
    assert 8.0 < rise < 11.0


def test_short_blips_are_ignored_and_close_spans_merge():
    ly, plan = with_rms([0.1] * 40)
    blip = np.full(4000, 0.1, dtype=np.float32)
    blip[1000:1040] = 0.95  # 0.4 s
    assert Intensity.build(replace(plan, rms=blip), ly).spans() == ()
    ly, plan = with_rms([0.1] * 5 + [0.95] * 6 + [0.1] * 1 + [0.95] * 6 + [0.1] * 22)
    assert len(Intensity.build(plan, ly).spans()) == 1


def test_audio_offset_shifts_the_curve():
    ly, plan = with_rms(QUIET_LOUD_QUIET)
    plain = Intensity.build(plan, ly)
    ly, shifted_plan = with_rms(QUIET_LOUD_QUIET, offset_ms=3000)
    shifted = Intensity.build(shifted_plan, ly)
    assert shifted.at(8.5) > 0.9 > plain.at(8.5)  # song second 8.5 plays audio second 11.5


def test_without_audio_the_curve_is_estimated_from_the_lyrics():
    ly = Lyrics([Line(1000 * i, 1000 * i + 100, syllables=[Syllable("a", 1000 * i, 1000 * i + 100)]) for i in range(5)]
                + [Line(10_000 + 200 * i, 10_100 + 200 * i, syllables=[Syllable("b", 10_000 + 200 * i, 10_100 + 200 * i)]) for i in range(40)])
    it = Intensity.build(build_plan(ly, track_id="dense"), ly)
    assert it.source == "lyrics" and it.at(14.0) > it.at(2.0)
    assert Intensity.build(None, Lyrics([])).spans() == ()


def test_glitch_options_migrate_and_validate():
    legacy = AtmosphereOptions.from_project({"glitch": "manual", "glitch_start_s": 61.5, "glitch_amount": 0.8})
    assert legacy.glitch == "custom" and legacy.glitch_spans == ((61.5, 36000.0, 0.8),)
    assert AtmosphereOptions.from_project({"glitch": "song"}).glitch_spans == ((0.0, 36000.0, 0.5),)
    spans = [[5, 9, 0.5], [1, 2, 2], [4, 4.05, 0.3], "x", [3, 1, 0.2], [True, 3, 0.1]]
    clean = AtmosphereOptions.from_project({"glitch": "custom", "glitch_spans": spans}).glitch_spans
    assert clean == ((1.0, 2.0, 1.0), (5.0, 9.0, 0.5))
    a = AtmosphereOptions(glitch="custom", glitch_spans=clean, echo=False, echo_amount=0.3)
    assert AtmosphereOptions.from_project(a.to_dict()) == a
