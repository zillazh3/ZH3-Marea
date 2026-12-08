"""The fill is one continuous sweep per word and only medium-slow words move."""
import pytest

from marea.engine.engine import BOUNCE_LIFT, BOUNCE_SCALE, Engine, _spread
from marea.engine.tuning import TUNING
from marea.model.lyrics import Line, Lyrics, Syllable

DT = 1 / 240


def one_word(*syllables):
    syls = [Syllable(text, b, e, i == len(syllables) - 1) for i, (text, b, e) in enumerate(syllables)]
    return Lyrics([Line(syls[0].begin, syls[-1].end, syllables=syls)])


def play(lyrics, dt=DT):
    """(t, front, parts' (scale, y, letter offsets)) of the first word, as the renderer weighs it (by letters here)."""
    eng = Engine(lyrics, lambda line, active: 60.0, 900)
    eng.start(0)
    word = next(L for L in eng.items if L.kind == "line").words[0]
    out = []
    while eng.t < word.e + 1.0:
        eng.advance(dt)
        n = sum(len(u.text) for u in word.parts)
        out.append((eng.t, sum(len(u.text) * u.p for u in word.parts) / n,
                    [(u.scale, u.y, tuple(u.wdy or ()), tuple(u.wds or ())) for u in word.parts]))
    return word, out


def test_front_never_goes_back_nor_jumps_even_with_zero_length_syllables():
    word, frames = play(one_word(("ca", 1000, 1150), ("mi", 1150, 1150), ("no", 1150, 1400)))
    fronts = [f for _, f, _ in frames]
    assert fronts == sorted(fronts) and fronts[-1] == 1.0
    fastest = max((len(u.text) / 6) / (u.e - u.b) for u in word.parts)
    assert max(b - a for a, b in zip(fronts, fronts[1:])) <= fastest * DT + 1e-9


def test_short_syllables_borrow_time_inside_the_word():
    spans = _spread([(1.0, 1.4), (1.4, 1.4), (1.4, 1.41)], 0.06)
    assert spans[0][0] == 1.0 and spans[-1][1] == 1.41
    assert all(e - b >= 0.06 - 1e-9 for b, e in spans) and all(a[1] <= b[0] + 1e-9 for a, b in zip(spans, spans[1:]))
    assert _spread([(1.0, 1.5), (1.7, 2.0)], 0.06) == [(1.0, 1.5), (1.7, 2.0)]  # real timing is left alone, pauses included


@pytest.mark.parametrize("syllables", [
    (("ho", 1000, 1150), ("la", 1150, 1300)),  # 300 ms
    (("extra", 1000, 1200), ("ordina", 1200, 1450), ("rio", 1450, 1600)),  # a long word sung quickly: 600 ms for 14 letters
], ids=["short", "long-but-fast"])
def test_fast_and_normal_words_do_not_bounce_and_only_ripple_gently(syllables):
    word, frames = play(one_word(*syllables))
    assert word.amp == 0.0
    assert all(scale == 1.0 and y == 0.0 for _, _, parts in frames for scale, y, _, _ in parts)  # the word itself stays put
    lift = lambda fr: max((-d for _, _, parts in fr for _, _, wdy, _ in parts for d in wdy), default=0.0)
    slow = play(one_word(("ho", 1000, 1350), ("la", 1350, 1700)))[1]
    assert 0.0 < lift(frames) < 0.6 * lift(slow)


def test_a_slow_word_moves_once_as_a_whole_and_never_overshoots():
    word, frames = play(one_word(("ho", 1000, 1350), ("la", 1350, 1700)))  # 700 ms
    assert word.amp == 1.0 and TUNING.bounce_full_s <= 0.7
    assert all(len({(scale, y) for scale, y, _, _ in parts}) == 1 for _, _, parts in frames)  # syllables never move apart
    lifts = [parts[0][1] for _, _, parts in frames]
    peak = lifts.index(min(lifts))
    assert lifts[:peak] == sorted(lifts[:peak], reverse=True) and lifts[peak:] == sorted(lifts[peak:])  # up once, down once
    assert max(lifts) == 0.0 and min(lifts) >= BOUNCE_LIFT * TUNING.lift_gain * (1 + TUNING.sustain_lift * word.sus) - 1e-12
    assert max(parts[0][0] for _, _, parts in frames) <= 1.0 + BOUNCE_SCALE * (1 + TUNING.sustain_scale * word.sus) + 1e-12


def test_the_ramp_is_gradual():
    amps = [play(one_word(("hola", 1000, 1000 + ms)), dt=1 / 60)[0].amp for ms in (340, 420, 480, 540, 610)]
    assert amps[0] == 0.0 and amps[-1] == 1.0 and amps == sorted(amps) and 0.0 < amps[2] < 1.0


def test_debug_overlay_flags_backward_steps_and_spikes():
    from marea.ui.preview import fill_anomalies
    samples = [(0.00, None, "a", 0.0, 2.0), (0.02, None, "a", 0.04, 2.0), (0.04, None, "a", 0.02, 2.0),
               (0.06, None, "a", 0.9, 2.0), (0.08, None, "b", 0.0, 2.0), (0.02, None, "b", 0.5, 2.0)]
    assert fill_anomalies(samples) == [2, 3]  # a new word and a seek back are not errors
