"""The "scroll returns to the main voice" switch (Params.lead_scroll)."""
from marea.engine.engine import Engine, Params
from marea.model.lyrics import Line, Lyrics, Syllable


def test_the_switch_decides_whether_an_early_next_line_pulls_the_scroll():
    first = Line(0, 4000, syllables=[Syllable("uno", 0, 4000)])
    early = Line(2000, 6000, syllables=[Syllable("dos", 4500, 6000)])  # it opens while the first one is still sung
    for on, expected in ((True, 0), (False, 1)):
        eng = Engine(Lyrics([first, early]), lambda line, active: 50.0, 800.0, params=Params(lead_scroll=on))
        eng.warmup(3000)
        assert eng.items[eng.active].src is (first if expected == 0 else early)
