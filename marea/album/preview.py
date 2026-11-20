"""What the Album preview plays: one song, or the seconds around a boundary, as a window of album time with its own light audio.
The video is the same `AlbumScene` the export renders; only the audio is a 48 kHz stand-in (the exact gapless audio is built on export)."""
from __future__ import annotations

import numpy as np

from marea.album.model import AlbumProject
from marea.audio import local

BOUNDARY_SPAN_MS = 10_000.0  # seconds of album shown on each side of a boundary


def song_window(album: AlbumProject, i: int) -> tuple[float, float]:
    t = album.timing
    return t.start_ms(i), t.start_ms(i) + t.duration_ms(i)


def boundary_window(album: AlbumProject, k: int, span_ms: float = BOUNDARY_SPAN_MS) -> tuple[float, float]:
    """The window around the start of song `k` (k >= 1), cut at the album's ends."""
    t, b = album.timing, album.timing.start_ms(k)
    return max(0.0, b - span_ms), min(t.total_ms, b + span_ms)


def window_audio(album: AlbumProject, lo_ms: float, hi_ms: float, decode=local.decode) -> np.ndarray:
    """(n, 2) float32 at 48 kHz covering album time [lo, hi): every song that overlaps it, decoded and placed at its table offset.
    `PreviewWidget.set_audio_samples(samples, -lo_ms)` plays it on the album clock."""
    n = max(0, round((hi_ms - lo_ms) * local.RATE / 1000))
    out = np.zeros((n, local.CHANNELS), np.float32)
    t = album.timing
    for i, track in enumerate(album.tracks):
        a, b = t.start_ms(i), t.start_ms(i) + t.duration_ms(i)
        if b <= lo_ms or a >= hi_ms:
            continue
        pcm = decode(track.info.path)
        dst = round((a - lo_ms) * local.RATE / 1000)
        src = max(0, -dst)
        dst = max(0, dst)
        piece = pcm[src:src + max(0, n - dst)]
        out[dst:dst + len(piece)] = piece
    return out
