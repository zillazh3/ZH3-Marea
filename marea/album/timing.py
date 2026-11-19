"""Album timing table: the single source of truth for where every track sits inside the joined audio.

All positions are integer samples at the album rate. Anything that needs a time (lyric shifts, chapters, markers, the video
frame -> track-local time mapping) derives it from here, so nothing can drift apart.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace

from marea.model.lyrics import BgVocal, Line, Lyrics, Syllable


@dataclass(frozen=True)
class AlbumTiming:
    rate: int
    lengths: tuple[int, ...]  # samples per track, as actually decoded (never the metadata duration)

    @property
    def starts(self) -> tuple[int, ...]:
        out, pos = [], 0
        for n in self.lengths:
            out.append(pos)
            pos += n
        return tuple(out)

    @property
    def total_samples(self) -> int:
        return sum(self.lengths)

    @property
    def total_ms(self) -> float:
        return self.total_samples * 1000 / self.rate

    def start_sample(self, i: int) -> int:
        return self.starts[i]

    def start_ms(self, i: int) -> float:
        return self.starts[i] * 1000 / self.rate

    def duration_ms(self, i: int) -> float:
        return self.lengths[i] * 1000 / self.rate

    def track_at(self, sample: int) -> int:
        """Index of the track that contains `sample` (clamped to the first/last track)."""
        return max(0, min(len(self.lengths) - 1, bisect_right(self.starts, sample) - 1))

    def to_dict(self) -> dict:
        return {"rate": self.rate, "lengths": list(self.lengths)}

    @classmethod
    def from_dict(cls, d: dict) -> "AlbumTiming":
        rate, lengths = d.get("rate"), d.get("lengths")
        ok = isinstance(rate, int) and rate > 0 and isinstance(lengths, list) and all(isinstance(n, int) and n > 0 for n in lengths)
        if not ok:
            raise ValueError("invalid album timing")
        return cls(rate, tuple(lengths))


def local_ms_at_frame(frame: int, fps: int, rate: int, start_sample: int) -> float:
    """Track-local time in ms of output video frame `frame`, exact: one integer division, no accumulated float error.

    Frame `frame` shows album time frame/fps seconds, i.e. sample frame*rate/fps; the track begins at `start_sample`."""
    return (frame * rate - start_sample * fps) * 1000 / (fps * rate)


def shift_lyrics(lyrics: Lyrics, delta_ms: float) -> Lyrics:
    """Copy of `lyrics` with every time moved by `delta_ms` (rounded to the model's integer ms: <= 0.5 ms per track, never cumulative)."""
    d = round(delta_ms)

    def syl(s: Syllable) -> Syllable:
        return replace(s, begin=s.begin + d, end=s.end + d)

    def bg(b: BgVocal) -> BgVocal:
        return replace(b, start=b.start + d, end=b.end + d, syllables=[syl(s) for s in b.syllables])

    def line(l: Line) -> Line:
        return replace(l, start=l.start + d, end=l.end + d, syllables=[syl(s) for s in l.syllables], bg=[bg(b) for b in l.bg])

    return replace(lyrics, lines=[line(l) for l in lyrics.lines], writers=list(lyrics.writers))
