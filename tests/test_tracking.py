"""Letter tracking of the sung line during a moment: the pure row layout, the text blob and the wordfx gap."""
from types import SimpleNamespace

import pytest
import skia

from marea.render.text import Fonts, track_row
from marea.wordfx.fxtypes import FxParams, FxWord
from marea.wordfx.matcher import Match
from marea.wordfx.render import draw_word_fx, letters_for


def w(text):
    return SimpleNamespace(parts=[SimpleNamespace(text=t) for t in text.split("|")])


def row(*texts, width=40.0, space=10.0):
    out, x = [], 0.0
    for t in texts:
        ww = width * len(t.replace("|", "")) / 4
        out.append((w(t), x, ww))
        x += ww + space
    return out


def test_no_gap_returns_the_row_untouched():
    r = row("abcd", "ef")
    assert track_row(r, 0.0) == [(wd, x, ww, 0.0) for wd, x, ww in r]


def test_words_grow_by_their_letters_and_never_overlap():
    r = row("abcd", "ef", "ghij")
    out = track_row(r, 2.0)
    for (_, _, ww), (_, _, ww2, g), n in zip(r, out, (4, 2, 4)):
        assert ww2 == pytest.approx(ww + n * 2.0) and g == 2.0
    for a, b in zip(out, out[1:]):
        assert b[1] >= a[1] + a[2] + 10.0 - 1e-9  # the space between the words never shrinks


def test_the_row_stays_centred():
    r = row("abcd", "ef", "ghij")
    old = r[-1][1] + r[-1][2]
    out = track_row(r, 3.0)
    assert (out[0][1] + out[-1][1] + out[-1][2]) / 2 == pytest.approx(old / 2, abs=1e-6)  # new span is centred where the old one was


def test_the_cap_limits_the_total_growth_and_scales_every_gap_alike():
    r = row("abcd", "ef", "ghij")
    free = track_row(r, 5.0, {1: 5.0})
    capped = track_row(r, 5.0, {1: 5.0}, cap=12.0)
    grown = (capped[-1][1] + capped[-1][2]) - (capped[0][1]) - (r[-1][1] + r[-1][2])
    assert grown == pytest.approx(12.0, abs=1e-6)
    k = capped[0][3] / free[0][3]
    assert 0.0 < k < 1.0 and capped[1][3] == pytest.approx(free[1][3] * k)
    assert track_row(r, 5.0, cap=0.0)[0][3] == 0.0


def test_a_held_word_opens_more_and_pushes_only_the_words_after_it():
    r = row("abcd", "ef", "ghij")
    plain, held = track_row(r, 2.0), track_row(r, 2.0, {1: 4.0})
    assert held[1][3] == 6.0 and held[0][3] == held[2][3] == 2.0
    # relative to the first word, nothing before the held word moves; the one after shifts right by its growth
    assert held[1][1] - held[0][1] == pytest.approx(plain[1][1] - plain[0][1])
    assert held[2][1] - held[1][1] == pytest.approx(plain[2][1] - plain[1][1] + 2 * 4.0)


def test_the_text_blob_adds_the_gap_after_every_glyph_and_the_plain_path_is_cached():
    f = Fonts()
    base = f.text("Luz", 60.0)
    assert f.text("Luz", 60.0) is base  # cached
    blob, width = f.text("Luz", 60.0, track=3.0)
    assert width == pytest.approx(base[1] + 3 * 3.0) and blob is not base[0]
    assert f.text("Luz", 60.0) is base and f.text("Luz", 60.0, track=0.0) is base


def _draw(track_px):
    f = Fonts()
    m = Match(line=0, word=0, text="Luz", lemma="luz", lang="es", categories=("x",), begin_ms=1000, end_ms=2000)
    surf = skia.Surface(540, 200)
    surf.getCanvas().clear(skia.ColorTRANSPARENT)
    draw_word_fx(surf.getCanvas(), f, FxWord(m, FxParams(seed=1, vector=(0.0,) * 6, primitives=(), color_from=(255, 200, 100), color_to=(100, 200, 255))), letters_for(f, "Luz", 60.0), 60, 120, 60.0, 1.9, track_px=track_px)
    return surf.makeImageSnapshot()


def _right_edge(img) -> int:
    a = img.toarray()[..., 3]
    cols = a.max(axis=0)
    return int(cols.nonzero()[0].max())


def test_the_wordfx_letters_spread_with_track_px_and_stay_put_without_it():
    assert _draw(0.0).tobytes() == _draw(0.0).tobytes()
    assert _right_edge(_draw(8.0)) >= _right_edge(_draw(0.0)) + 2 * 8.0 - 2  # three letters: two gaps between them
