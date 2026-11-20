"""Lyric events -> a sorted list of simulation ticks. The engine never invents a tempo: events come from the sung timing."""
import math
from collections.abc import Sequence

DT = 1.0 / 120.0  # fixed simulation step; every output is a pure function of (inputs, t)

LINE_ENTER, WORD_ENTER, WORD_ACTIVE, WORD_EXIT, LINE_EXIT, BEAT, MORPH_IDLE = range(7)


def tick_of(t_s: float, origin_s: float) -> int:
    return max(0, math.ceil((t_s - origin_s) / DT - 1e-9))


def compile_events(origin_s: float, words: Sequence[tuple[float, float]], line_end_s: float, lead_s: float,
                   bpm: float = 0.0, beat_offset_s: float = 0.0, morph_idle_s: float = 0.0) -> list[tuple[int, int, int, float]]:
    """`words`: (begin_s, end_s) per local word index. Returns (tick, kind, word, arg) sorted by (tick, kind, word).

    arg: WORD_ENTER -> seconds until wordActive; BEAT -> accent 0..1; others 0."""
    ev: list[tuple[int, int, int, float]] = [(0, LINE_ENTER, -1, 0.0)]
    for w, (b, e) in enumerate(words):
        t_in = max(origin_s, b - lead_s)
        ev.append((tick_of(t_in, origin_s), WORD_ENTER, w, max(0.0, b - t_in)))
        ev.append((tick_of(b, origin_s), WORD_ACTIVE, w, 0.0))
        ev.append((tick_of(max(e, b), origin_s), WORD_EXIT, w, 0.0))
        if morph_idle_s > 0.2:  # morph keeps changing shape while the word waits to be sung
            t = origin_s + morph_idle_s
            while t < t_in - 0.3:
                ev.append((tick_of(t, origin_s), MORPH_IDLE, w, 0.0))
                t += morph_idle_s
    ev.append((tick_of(line_end_s, origin_s), LINE_EXIT, -1, 0.0))
    if bpm > 0.0:
        step = 60.0 / bpm
        n0 = math.ceil((origin_s - beat_offset_s) / step - 1e-9)
        n = n0
        while beat_offset_s + n * step <= line_end_s:
            ev.append((tick_of(beat_offset_s + n * step, origin_s), BEAT, -1, 1.0 if n % 4 == 0 else 0.6))
            n += 1
    ev.sort(key=lambda e: (e[0], e[1], e[2]))
    return ev
