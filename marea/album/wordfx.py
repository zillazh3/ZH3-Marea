"""WordFX / Oleaje plans of an album: one per song, built once in the parent process (like the moment plans) and carried to the
chunk workers inside the job, so every chunk and the preview draw the very same effects."""
from __future__ import annotations

import dataclasses
import enum
import hashlib
import json
from typing import Callable

import numpy as np

from marea.album.moments import track_audio


def wordfx_flags(settings) -> dict:
    """The Editor's global effect switches that apply to Standard songs (the full-frame styles always use their plan)."""
    on = settings.value("experimental/wordfx", False, type=bool)
    return {"standard": on, "kinetic": on and settings.value("experimental/kinetic", False, type=bool),
            "on_start": settings.value("wordfx/kinetic_on_start", False, type=bool)}


def album_wordfx_plans(album, flags: dict | None = None, indices=None,
                       progress: Callable[[int, int, str], None] | None = None) -> dict:
    """{song index: FxPlan} for every song (of `indices`) whose style draws one. `progress(done, total, title)` before each."""
    flags = flags or {}
    todo = [i for i in (range(len(album.tracks)) if indices is None else indices)
            if (clip := album.tracks[i].clip) is not None and clip.lyrics.lines
            and (album.look_for(i).mode != "standard" or flags.get("standard"))]
    out = {}
    for done, i in enumerate(todo):
        if progress is not None:
            progress(done, len(todo), album.tracks[i].title)
        out[i] = _plan(album, i, flags)
    return out


def _plan(album, i: int, flags: dict):
    from marea.kinetic.presets import load_store
    from marea.wordfx import build
    from marea.wordfx.palette import dominant_colors

    track, look = album.tracks[i], album.look_for(i)
    clip, full = track.clip, look.mode != "standard"
    track_id = clip.track.id if clip.track else ""
    analysis, stats = track_audio(track.info, stats=True)
    return build.make_plan(
        clip.lyrics, build.load_base(clip.lyrics, track_id, stats), for_chroma=full,
        intensity=look.fx.fx_intensity, adapt_bg=look.fx.adapt_bg,
        kinetic_store=load_store() if full or flags.get("kinetic") else None, on_start=bool(flags.get("on_start")),
        track_id=track_id, palette=dominant_colors(clip.cover) if clip.cover is not None else (),
        analysis=analysis, audio_stats=stats, audio_offset_ms=float(clip.audio_offset_ms))


def _canonical(v):
    if dataclasses.is_dataclass(v):
        return [type(v).__name__] + [[f.name, _canonical(getattr(v, f.name))] for f in dataclasses.fields(v)]
    if isinstance(v, dict):
        return sorted(([_canonical(k), _canonical(x)] for k, x in v.items()), key=repr)
    if isinstance(v, np.ndarray):
        return [str(v.dtype), list(v.shape), hashlib.sha1(np.ascontiguousarray(v).tobytes()).hexdigest()]
    if isinstance(v, (list, tuple)):
        return [_canonical(x) for x in v]
    if isinstance(v, (set, frozenset)):
        return sorted((_canonical(x) for x in v), key=repr)
    if isinstance(v, enum.Enum):
        return _canonical(v.value)
    if isinstance(v, np.generic):
        return v.item()
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return [type(v).__name__, _canonical(vars(v))]  # a plain object; anything else raises rather than hash a memory address


def plans_digest(plans: dict) -> str:
    """Stable across processes and runs: an unchanged plan resumes its chunks, a changed one (library, presets, audio) does not."""
    return hashlib.sha1(json.dumps(_canonical(plans), ensure_ascii=False).encode("utf-8")).hexdigest()
