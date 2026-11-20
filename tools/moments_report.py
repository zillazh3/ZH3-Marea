"""Why did (or didn't) a line get a cinematic moment? Prints the moments and a per-line score table; `--png` draws a timeline.

    python tools/moments_report.py demo
    python tools/moments_report.py song.ttml --audio song.flac --range 30-90 --frequency frequent --png out/moments.png
    python tools/moments_report.py project.marea.json --intensity 0.8 --min-duration 8

source: `demo`, a `.ttml` file, or a saved project. The audio is the project's own file unless `--audio` is given; without any audio the
energy signal and the bar snapping are missing (the report says so). `--range START-END` is in seconds, like the clip you would export.
Settings default to the project's own; the flags override them. The knobs themselves are in `marea/model/moments.py` (`MomentTuning`)
and are explained in docs/cinematic-moments.md.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from marea.album.moments import _wordfx_library, track_analysis  # noqa: E402
from marea.model.moments import (  # noqa: E402
    FREQUENCIES, LENGTHS, SIGNALS, TIERS, TUNING, MomentSettings, _combine, _line_signals, build_moments, score_lines)
from marea.project import demo_project, load_project_file, project_from_ttml  # noqa: E402

TIER_RGB = {"soft": (120, 170, 255), "medium": (255, 190, 90), "peak": (255, 90, 120)}
ABBR = {"emotion": "emo", "energy": "nrg", "chorus": "cho", "held": "hld", "climax": "clm", "break": "brk", "silence": "sil", "build": "bld"}


def ts(ms: float) -> str:
    m, s = divmod(ms / 1000.0, 60.0)
    return f"{int(m)}:{s:04.1f}"


def load(source: str):
    if source == "demo":
        return demo_project()
    path = Path(source)
    if path.suffix.lower() == ".ttml":
        return project_from_ttml(path)
    return load_project_file(path)[0]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("source", help="demo | song.ttml | project.marea.json")
    ap.add_argument("--audio", help="audio file for the energy and the beat grid (default: the project's own)")
    ap.add_argument("--range", help="clip START-END in seconds (default: the whole song)")
    ap.add_argument("--frequency", choices=FREQUENCIES)
    ap.add_argument("--length", choices=LENGTHS, help="phrase = the strong line and its tail; stanza = the whole emotional stanza")
    ap.add_argument("--intensity", type=float)
    ap.add_argument("--min-duration", type=float)
    ap.add_argument("--png", help="write a timeline image here")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # lyrics are not ASCII and the Windows console is not UTF-8

    project = load(a.source)
    lyrics = project.lyrics
    if not lyrics.lines:
        print("no lyric lines")
        return 1
    st = MomentSettings.from_dict(project.cinematic.moments.to_dict()).clamped()
    for field, v in (("frequency", a.frequency), ("intensity", a.intensity), ("min_duration_s", a.min_duration), ("length", a.length)):
        if v is not None:
            setattr(st, field, v)
    was_off = not st.enabled
    st.enabled = True  # a diagnostic: show what the moments would be even when the project has them switched off
    st = st.clamped()
    rng = None
    if a.range:
        lo, _, hi = a.range.partition("-")
        rng = (float(lo) * 1000.0, float(hi) * 1000.0)

    audio = Path(a.audio) if a.audio else project.audio_file
    analysis = track_analysis(SimpleNamespace(path=audio)) if audio and Path(audio).is_file() else None
    offset = float(project.audio_offset_ms) if analysis is not None else 0.0
    lib = _wordfx_library()
    matches = None
    if lib is not None:
        from marea.wordfx.matcher import match_lyrics
        matches = match_lyrics(lyrics, lib)
    song_ms = float(max(l.end for l in lyrics.lines) + 1500.0)
    if analysis is not None:
        song_ms = max(1000.0, analysis.duration_ms - offset)  # the editor measures the song by its audio

    sigs = _line_signals(lyrics, TUNING, analysis, offset, lib, matches, song_ms)
    scores = score_lines(lyrics, analysis, offset, lib, matches, song_ms)
    report: list = []
    plan = build_moments(lyrics, st, analysis=analysis, audio_offset_ms=offset, lib=lib, matches=matches, song_ms=song_ms, range_ms=rng,
                         scores=scores, report=report)

    print(f"{project.title or a.source}: {len(lyrics.lines)} lines, {ts(song_ms)}"
          f"{'  range ' + ts(rng[0]) + '-' + ts(rng[1]) if rng else ''}")
    print(f"settings: length={st.length} frequency={st.frequency} intensity={st.intensity} min_duration={st.min_duration_s}s marks={len(st.marks)}"
          f"{'  (moments are switched off in this project; shown anyway)' if was_off else ''}")
    print(f"audio: {'analysed (energy + beat grid)' if analysis is not None else 'none (no energy signal, no bar snapping)'};"
          f" emotion: {'yes' if matches is not None else 'no (wordfx library unavailable)'}")
    missing = [ABBR[k] for k in SIGNALS if all(s[k] is None for s in sigs)]
    if missing:
        print("signals not available: " + ", ".join(missing) + " (the other weights are renormalised)")

    print(f"\nMOMENTS ({len(plan.moments)}), thresholds: min {TUNING.min_score} medium {TUNING.medium_score} peak {TUNING.peak_score}")
    print(f"{'#':>2} {'start':>7} {'end':>7} {'released':>8} {'tier':<6} {'score':>5} {'len':>5} {'key ms':>8} {'holds':>5} {'bg lost':>7}")
    for k, m in enumerate(plan.moments):
        lost = plan.lost_at(m.fade_end_ms / 1000.0) - plan.lost_at(m.start_ms / 1000.0)
        print(f"{k:>2} {ts(m.start_ms):>7} {ts(m.end_ms):>7} {ts(m.fade_end_ms):>8} {m.tier:<6} {m.score:>5.2f} {(m.end_ms - m.start_ms) / 1000:>4.1f}s"
              f" {('%d' % m.key_ms) if m.key_ms is not None else '-':>8} {len(m.holds):>5} {lost:>6.1f}s")
    if not plan.moments:
        print("   (none)")

    why = dict(report)
    print("\nLINES   score = weighted mean of the signals present; '-' = signal not available")
    print(f"{'#':>3} {'time':>7} {'score':>5}  " + " ".join(f"{ABBR[k]:>4}" for k in SIGNALS) + "  result            text")
    for i, line in enumerate(lyrics.lines):
        if rng and not (rng[0] <= line.start <= rng[1]):
            continue
        cols = " ".join(f"{sigs[i][k]:>4.2f}" if sigs[i][k] is not None else "   -" for k in SIGNALS)
        text = line.text if len(line.text) <= 40 else line.text[:39] + "…"
        print(f"{i:>3} {ts(line.start):>7} {_combine(sigs[i], TUNING):>5.2f}  {cols}  {why.get(i, ''):<16}  {text}")

    if a.png:
        out = Path(a.png)
        out.parent.mkdir(parents=True, exist_ok=True)
        png(out, lyrics, scores, plan, rng, song_ms)
        print(f"\nwrote {out}")
    return 0


def png(dest: Path, lyrics, scores, plan, rng, song_ms: float):
    """Line scores as bars (height = score), the three thresholds as lines, the envelope of every moment in its tier colour."""
    import numpy as np
    import skia
    w, h, pad = 1800, 420, 40
    lo, hi = (rng if rng else (0.0, song_ms))
    X = lambda ms: pad + (ms - lo) / (hi - lo) * (w - 2 * pad)
    Y = lambda v: h - pad - v * (h - 2 * pad)
    surf = skia.Surface(w, h)
    c = surf.getCanvas()
    c.clear(skia.ColorSetRGB(18, 18, 22))
    font = skia.Font(skia.Typeface("Arial"), 14)

    def paint(rgb, alpha=255, stroke=0.0):
        p = skia.Paint(AntiAlias=True, Color=skia.ColorSetARGB(alpha, *rgb))
        if stroke:
            p.setStyle(skia.Paint.kStroke_Style)
            p.setStrokeWidth(stroke)
        return p

    for name, v in (("min", TUNING.min_score), ("medium", TUNING.medium_score), ("peak", TUNING.peak_score)):
        c.drawLine(pad, Y(v), w - pad, Y(v), paint((90, 90, 100), 255, 1.0))
        c.drawString(f"{name} {v:.2f}", w - pad - 90, Y(v) - 4, font, paint((150, 150, 160)))
    for line, sc in zip(lyrics.lines, scores):
        if line.end < lo or line.start > hi:
            continue
        c.drawRect(skia.Rect.MakeLTRB(X(line.start), Y(sc), max(X(line.end), X(line.start) + 2), Y(0)), paint((110, 120, 140), 200))
    for m in plan.moments:
        rgb = TIER_RGB[m.tier]
        c.drawRect(skia.Rect.MakeLTRB(X(m.start_ms), pad - 12, X(m.fade_end_ms), pad - 4), paint(rgb, 255))
        pts = [(X(t), Y(0) - m.envelope_at(t) * (h - 2 * pad)) for t in np.linspace(m.start_ms, m.fade_end_ms, 160)]
        path = skia.Path()
        path.moveTo(*pts[0])
        for p in pts[1:]:
            path.lineTo(*p)
        c.drawPath(path, paint(rgb, 255, 2.5))
        if m.key_ms is not None:
            c.drawLine(X(m.key_ms), pad, X(m.key_ms), Y(0), paint((255, 255, 255), 200, 1.5))
    for t in np.arange(np.ceil(lo / 10000) * 10000, hi, 10000):
        c.drawString(ts(t), X(t) - 14, h - 14, font, paint((150, 150, 160)))
    surf.makeImageSnapshot().save(str(dest.resolve()), skia.kPNG)  # skia needs an absolute path and reports nothing


if __name__ == "__main__":
    sys.exit(main())
