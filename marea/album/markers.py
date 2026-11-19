"""Album markers: YouTube chapters (text) and DaVinci Resolve markers (CMX3600 EDL)."""
from __future__ import annotations

YT_MIN_CHAPTER_MS = 10_000  # YouTube ignores chapter lists with a chapter shorter than 10 s
YT_MIN_CHAPTERS = 3


def _clock(ms: float) -> str:
    s = int(ms // 1000)
    h, m, sec = s // 3600, s // 60 % 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def chapters_txt(titles: list[str], starts_ms: list[float]) -> str:
    """YouTube description chapters, one `m:ss Title` per line. The first must be 0:00, which a track list always satisfies."""
    return "\n".join(f"{_clock(ms)} {' '.join(title.split()) or f'Track {i + 1}'}" for i, (title, ms) in enumerate(zip(titles, starts_ms))) + "\n"


def chapters_problems(starts_ms: list[float], total_ms: float) -> list[tuple[str, int | None]]:
    """Why YouTube might ignore the list, as (code, track index): "tooFew" (< 3 chapters) and "tooShort" (a chapter under 10 s)."""
    out: list[tuple[str, int | None]] = [("tooFew", None)] if len(starts_ms) < YT_MIN_CHAPTERS else []
    ends = [*starts_ms[1:], total_ms]
    out += [("tooShort", i) for i, (a, b) in enumerate(zip(starts_ms, ends)) if b - a < YT_MIN_CHAPTER_MS]
    return out


def _timecode(frames: int, fps: int) -> str:
    s, f = divmod(frames, fps)
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{f:02d}"


def resolve_edl(album_title: str, names: list[str], starts_samples: list[int], rate: int, fps: int = 60, start_hour: int = 1) -> str:
    """CMX3600 EDL whose events are one-frame markers, as DaVinci Resolve imports them (Timeline > Import > Timeline Markers from EDL).

    Timecodes are non-drop at `fps`, offset by `start_hour` (Resolve timelines begin at 01:00:00:00 by default)."""
    base = start_hour * 3600 * fps
    lines = [f"TITLE: {' '.join(album_title.split()) or 'Album'}", "FCM: NON-DROP FRAME", ""]
    for i, (name, start) in enumerate(zip(names, starts_samples), 1):
        a = base + round(start * fps / rate)
        tc_in, tc_out = _timecode(a, fps), _timecode(a + 1, fps)
        label = ' '.join(name.replace("|", "/").split()) or f"Track {i}"
        lines.append(f"{i:03d}  001      V     C        {tc_in} {tc_out} {tc_in} {tc_out}  ")
        lines.append(f" |C:ResolveColorBlue |M:{label} |D:1")
        lines.append("")
    return "\n".join(lines)
