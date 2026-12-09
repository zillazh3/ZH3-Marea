"""Fill styles ("recorridos"), the classic fill and the micro-vibrato on long fills."""
import pytest

from marea.engine.curves import FILLS, letter_steps
from marea.engine.engine import Engine, Params
from marea.model.lyrics import Line, Lyrics, Syllable

DT = 1 / 240


def one_word(*syllables):
    syls = [Syllable(text, b, e, i == len(syllables) - 1) for i, (text, b, e) in enumerate(syllables)]
    return Lyrics([Line(syls[0].begin, syls[-1].end, syllables=syls)])


def play(lyrics, params, until=None):
    """[(t, word)] of the first word of the lyrics, one entry per 1/240 s step (the word is the live object: read it right away)."""
    eng = Engine(lyrics, lambda line, active: 60.0, 900, params=params)
    eng.start(0)
    word = next(L for L in eng.items if L.kind == "line").words[0]
    out = []
    while eng.t < (until or word.e + 1.0):
        eng.advance(DT)
        out.append((eng.t, [(u.p, u.scale, u.y, u.x, eng.fill_at(u, eng.t)) for u in word.parts], word.edge))
    return word, out


@pytest.mark.parametrize("name", FILLS)
@pytest.mark.parametrize("n", [1, 3, 6])
def test_every_fill_curve_runs_from_0_to_1_and_never_goes_back(name, n):
    xs = [i / 1000 for i in range(1001)]
    ys = [FILLS[name](x, n) for x in xs]
    assert ys[0] == 0.0 and ys[-1] == 1.0 and ys == sorted(ys)


def test_letter_by_letter_waits_on_each_letter_until_the_next_one_starts():
    assert letter_steps(0.33, 3) == pytest.approx(1 / 3) and letter_steps(0.6, 3) == pytest.approx(2 / 3)
    assert 0.0 < letter_steps(0.1, 3) < 1 / 3


def test_the_styles_differ_but_all_end_filled():
    mid = {}
    for name in FILLS:
        word, frames = play(one_word(("hola", 1000, 1800)), Params(fill=name), until=1.2)  # a quarter of the way through a regular word
        mid[name] = frames[-1][1][0][0]
    assert mid["golpe"] > mid["suave"] > mid["respiro"] and mid["letra"] != mid["suave"]
    for name in FILLS:
        assert play(one_word(("ho", 1000, 1300), ("la", 1300, 1600)), Params(fill=name))[1][-1][1][-1][0] == 1.0


def test_the_trails_ride_the_same_fill_the_letters_show():
    for name in FILLS:
        for _, parts, _ in play(one_word(("ho", 1000, 1300), ("la", 1300, 1600)), Params(fill=name))[1][::20]:
            assert all(p == pytest.approx(fill) for p, _, _, _, fill in parts)


def test_classic_restores_per_syllable_springs_and_the_bounce_slider():
    slow = one_word(("ho", 1000, 1350), ("la", 1350, 1700))
    smooth = play(slow, Params())[1]
    assert all(len({(s, y) for _, s, y, _, _ in parts}) == 1 for _, parts, _ in smooth)  # one movement for the whole word
    classic = play(slow, Params(classic=True, fill="golpe"))[1]
    assert any(len({(s, y) for _, s, y, _, _ in parts}) > 1 for _, parts, _ in classic)  # each syllable moves on its own
    assert classic[-1][1][0][0] == 1.0

    def lowest(wob):  # how far above its rest the first syllable ever rises: less damping rings more
        return min(y for _, parts, _ in play(slow, Params(classic=True, wob=wob))[1] for _, _, y, _, _ in parts)

    assert lowest(0.25) != lowest(1.0)
    assert play(slow, Params(wob=0.25))[1] == play(slow, Params(wob=1.0))[1]  # outside classic the slider does nothing


def test_pincel_widens_the_edge_at_the_start_of_the_word_and_sharpens_it():
    edges = [e for _, _, e in play(one_word(("hola", 1000, 1800)), Params(fill="pincel"))[1]]
    live = [e for e in edges if e != 1.0]
    assert live and live[0] > 2.0 and live == sorted(live, reverse=True) and live[-1] < 1.1
    assert all(e == 1.0 for _, _, e in play(one_word(("hola", 1000, 1800)), Params())[1])


def shake(lyrics, params):
    return max(abs(x) for _, parts, _ in play(lyrics, params)[1] for _, _, _, x, _ in parts)


def test_micro_vibrato_only_where_the_fill_is_long():
    held = one_word(("ah", 1000, 1900))  # 0.9 s: a regular word with a long fill
    quick = one_word(("ah", 1000, 1300))
    assert shake(held, Params(vib=0.5)) > 0.0
    assert shake(held, Params(vib=1.0)) > shake(held, Params(vib=0.5))
    assert shake(held, Params(vib=0.0)) == 0.0 and shake(held, Params(vib=0.5, reduce=True)) == 0.0
    assert shake(quick, Params(vib=1.0)) == 0.0
    assert shake(held, Params(vib=0.5, classic=True)) > 0.0


def test_micro_vibrato_shakes_the_letters_of_long_emphasised_words_and_a_word_as_one():
    assert shake(one_word(("hola", 1000, 2200)), Params(vib=0.5)) > 0.0
    assert shake(one_word(("hola", 1000, 2200)), Params(vib=0.0)) == 0.0
    _, frames = play(one_word(("ca", 1000, 1500), ("sa", 1500, 2000)), Params(vib=0.5))  # syllables of one word never come apart
    assert all(len({(round(y, 12), round(x, 12)) for _, _, y, x, _ in parts}) == 1 for _, parts, _ in frames if parts[0][1] == parts[1][1])
