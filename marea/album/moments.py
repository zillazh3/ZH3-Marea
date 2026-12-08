"""Emotional moments of an album: one `MomentPlan` per song, built ONCE in the parent process.

An album export renders 30 s chunks in spawned workers, each with a fresh `AlbumScene`; rebuilding the plans there would decode every
track again per chunk. So the plans (small, picklable) are built here, before the workers start, and travel inside the job. The
preview does the same, which is what keeps preview and export identical.

A song's plan depends on its lyrics, its cinematic settings, its audio (beat grid and energy, when it can be decoded) and on the
transition length, because a moment is kept strictly inside the song's own picture: anticipation starts after the transition into the
song has finished and the release ends before the transition out of it opens.
"""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from functools import cache, partial
from pathlib import Path
from typing import Callable

from marea import diskcache
from marea.model.moments import MomentPlan, build_moments

log = logging.getLogger("marea.album")

_ANALYSES: OrderedDict[tuple[str, int, int], tuple] = OrderedDict()  # (path, mtime_ns, size) -> (AudioAnalysis, AudioStats | None)
_ANALYSES_MAX = 32  # an analysis is ~100 KB; the decoded samples are never kept
_LOCK = threading.Lock()
_LIB: list = []  # [wordfx library or None], loaded once


def _wordfx_library():
    if not _LIB:
        from marea.wordfx import library
        from marea.wordfx.rules import RulesError
        try:
            _LIB.append(library.load())
        except (library.LibraryError, RulesError) as e:
            log.warning("moments: the wordfx library could not be loaded (%s); emotion is left out of the score", e)
            _LIB.append(None)
    return _LIB[0]


def track_analysis(info):
    """`AudioAnalysis` of one track's audio file (decoded once, cached by path + mtime + size), or None when it cannot be decoded."""
    return track_audio(info)[0]


def track_audio(info, stats: bool = False) -> tuple:
    """(AudioAnalysis, AudioStats) of one track. The stats (mood, vocal strain) are only measured with `stats`, for the effect plans;
    both are None when the file cannot be decoded."""
    try:
        st = Path(info.path).stat()
    except OSError:
        return None, None
    key = (str(info.path), st.st_mtime_ns, st.st_size)
    with _LOCK:
        if key in _ANALYSES and (not stats or _ANALYSES[key][1] is not None):
            _ANALYSES.move_to_end(key)
            return _ANALYSES[key]
    try:
        from marea.audio import analysis as audio_analysis, local
        decoded = cache(partial(local.decode, info.path))  # only if something is not on disk yet; ~90 MB, dropped on return
        analysis = diskcache.remembered(
            "audio", f"ta{audio_analysis.DISK_REV}-{diskcache.digest(key)}.npz",
            lambda: audio_analysis.analyze_audio(decoded(), local.RATE), audio_analysis.read_analysis, diskcache.write_fields,
            audio_analysis.DISK_MAX_BYTES)
        measured = None
        if stats:
            from marea.wordfx import audiofeat
            stem = audiofeat.find_cached_stem(info.path)
            measured = diskcache.remembered(
                "audio", f"ts{audio_analysis.DISK_REV}.{audiofeat.DISK_REV}-{diskcache.digest(key, stem)}.npz",
                lambda: audiofeat.analyze(decoded(), local.RATE, stem=stem, analysis=analysis), audiofeat.read_stats,
                diskcache.write_fields, audio_analysis.DISK_MAX_BYTES)
    except Exception as e:  # noqa: BLE001 - a track that cannot be analysed must never fail the album: its plan falls back to lyrics only
        log.warning("moments: no audio analysis for %s (%s); using lyrics and emotion only", info.path, e)
        return None, None
    with _LOCK:
        _ANALYSES[key] = analysis, measured
        while len(_ANALYSES) > _ANALYSES_MAX:
            _ANALYSES.popitem(last=False)
    return analysis, measured


def plan_for_track(album, i: int, transition_ms: float, analysis=None, lib=None, bridge: bool = False) -> MomentPlan | None:
    """The moments of song `i`, or None when its clip has cinematic or its moments off (or no lyrics).

    Local song time is `album time - start - offset`, so the song's own picture spans `[-offset, duration - offset]` in it; the limits
    carve the transition windows (never longer than either neighbouring song) out of that span. With `bridge` the song's last moment may
    run through the window into the next song (it dissolves with the song's picture) instead of being released before it opens; the
    start limit stays: a moment never begins before the transition into its song has finished."""
    clip = album.tracks[i].clip
    if clip is None or album.look_for(i).mode != "standard" or not (clip.cinematic.moments.enabled and clip.lyrics.lines):
        return None
    timing, n = album.timing, len(album.tracks)

    def window(k: int) -> float:  # length of the transition into song k (>= 1)
        return min(float(transition_ms), timing.duration_ms(k - 1), timing.duration_ms(k))

    off, dur = album.tracks[i].offset_ms, timing.duration_ms(i)
    half_in = window(i) / 2 if i >= 1 else 0.0
    half_out = window(i + 1) / 2 if i + 1 < n else 0.0
    end_limit = dur - off + half_out if bridge else dur - off - half_out
    return build_moments(clip.lyrics, clip.cinematic.moments, analysis=analysis, audio_offset_ms=off, lib=lib, song_ms=dur - off,
                         start_limit_ms=half_in - off, end_limit_ms=end_limit) or None


def album_moment_plans(album, transition_ms: float, progress: Callable[[int, int, str], None] | None = None, *,
                       bridge: bool = False, near: list[int] | None = None) -> dict[int, MomentPlan | None]:
    """A plan (or None) for every song of the album. `progress(done, total, title)` is called before each song that gets analysed.
    `bridge`: let a song's last moment flow through the track change (see `plan_for_track`).
    `near` (preview): the songs the window can show. Only they, and the earlier ones whose slow motion shifts their background
    (`AlbumScene._lost_before`), are analysed; the rest get None."""
    lib = _wordfx_library()
    todo = [i for i, at in enumerate(album.tracks)
            if at.clip is not None and album.look_for(i).mode == "standard" and at.clip.cinematic.moments.enabled]
    if near is not None:
        last = max(near, default=-1)
        todo = [i for i in todo if i in near or (
            i < last and album.tracks[i].clip.cinematic.moments.time_dilation and not album.look_for(i).params.reduce)]
    plans: dict[int, MomentPlan | None] = {i: None for i in range(len(album.tracks))}
    for done, i in enumerate(todo):
        if progress is not None:
            progress(done, len(todo), album.tracks[i].title)
        plans[i] = plan_for_track(album, i, transition_ms, track_analysis(album.tracks[i].info), lib, bridge)
    return plans
