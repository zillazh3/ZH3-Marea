"""Kinetic cost on a long lyric line:  python tools/bench_kinetic_line.py [--size 540x960] [--words 14] [--preset all]

Renders three long lines (default 14 words, ~65 characters each) with glow and bloom on, every word moving on the same kinetic preset,
sampling the frames where the motion is strongest (the exits). Prints median / p95 draw ms per frame (simulation included) and the fps they
imply, next to the same scene with WordFX only. 60 fps needs about 16 ms in total with the readback.
"""
import argparse
import cProfile
import pstats
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from marea.demo_cover import demo_cover  # noqa: E402
from marea.kinetic.presets import BUILTIN, Store  # noqa: E402
from marea.model.lyrics import Line, Lyrics, Syllable  # noqa: E402
from marea.render.gpu import make_context  # noqa: E402
from marea.render.scene import Scene, Style  # noqa: E402
from marea.wordfx import library  # noqa: E402
from marea.wordfx.plan import build_plan  # noqa: E402
from marea.wordfx.songs import Override  # noqa: E402

TEXT = "la marea sube sin pedir permiso y se lleva todo lo que queda aquí"


def long_lines(words: int, n: int = 3) -> Lyrics:
    ws = (TEXT.split() * 3)[:words]
    lines = []
    for k in range(n):
        t0 = 4000 + k * (words * 420 + 1500)
        syl = [Syllable(w, t0 + i * 420, t0 + i * 420 + 380, word_end=i < len(ws) - 1) for i, w in enumerate(ws)]
        lines.append(Line(t0, syl[-1].end, "v1", syl))
    return Lyrics(lines)


def run(ctx, size, lyrics, plan, seconds=6.0, fps=60, profile=False):
    scene = Scene(lyrics, demo_cover(), size, style=Style(title="", artist=""), gpu=ctx.gpu, wordfx=plan)
    surface = ctx.make_surface(*size)
    start = lyrics.lines[1].start - 500
    scene.engine.warmup(start, 1 / fps, 3000)
    ms = []
    prof = cProfile.Profile() if profile else None
    if prof:
        prof.enable()
    for i in range(round(seconds * fps)):
        if i:
            scene.engine.advance(1 / fps)
        a = time.perf_counter()
        scene.render(surface.getCanvas())
        ctx.read_rgba(surface)  # GPU work is submitted here
        ms.append((time.perf_counter() - a) * 1e3)
    if prof:
        prof.disable()
        pstats.Stats(prof).strip_dirs().sort_stats("tottime").print_stats(18)
    scene.close()
    return statistics.median(ms), statistics.quantiles(ms, n=100)[94]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", default="540x960")
    ap.add_argument("--words", type=int, default=14)
    ap.add_argument("--preset", default="all", help="a built-in preset id or 'all'")
    ap.add_argument("--profile", action="store_true", help="cProfile each kinetic run (top 18 by self time)")
    a = ap.parse_args()
    size = tuple(int(v) for v in a.size.lower().split("x"))
    ctx = make_context(True)
    ly, lib = long_lines(a.words), library.load(library.BUNDLED)
    print(f"{'GPU' if ctx.gpu else 'CPU'} {size[0]}x{size[1]}, {a.words} words/line ({len(' '.join((TEXT.split() * 3)[:a.words]))} chars), render+readback ms p50/p95")
    base = run(ctx, size, ly, build_plan(ly, lib, track_id="b", overrides=[]))
    print(f"  {'WordFX only':<22} {base[0]:6.2f} / {base[1]:6.2f}   {1000 / base[1]:5.0f} fps at p95")
    for p in BUILTIN:
        if a.preset not in ("all", p.id) or p.params.behavior == "semantic":
            continue
        plan = build_plan(ly, lib, track_id="b", overrides=[Override(line=i, kinetic=p.id) for i in range(len(ly.lines))], kinetic_store=Store())
        m, q = run(ctx, size, ly, plan, profile=a.profile)
        print(f"  {p.name:<22} {m:6.2f} / {q:6.2f}   {1000 / q:5.0f} fps at p95")
    ctx.close()


if __name__ == "__main__":
    main()
