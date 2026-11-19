"""Render benchmark on the demo song:  python tools/bench_render.py [--size 1080x1920] [--seconds 10] [--encoder nvenc|cpu|none]

Prints fps and x-realtime for the normal and the cinematic background, render only (GPU readback included) and,
unless --encoder none, render + piped encode. Used to prove that new features do not slow the existing modes.
"""
import argparse
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from marea.demo_cover import demo_cover  # noqa: E402
from marea.demo_song import exact_lyrics  # noqa: E402
from marea.export import ffmpeg  # noqa: E402
from marea.model.cinematic import CinematicConfig  # noqa: E402
from marea.render.cinematic import probe_video  # noqa: E402
from marea.render.gpu import make_context  # noqa: E402
from marea.render.scene import Scene, Style  # noqa: E402

START_MS = 17000  # a dense stretch of the demo song


def make_memory_clip(path: Path):
    """A small synthetic memory clip (gradient) so the cinematic path decodes real video."""
    w, h = 1280, 720
    subprocess.run([ffmpeg.find_ffmpeg("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc2=size={w}x{h}:rate=30:duration=20", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)],
                   check=True)


def bench(ctx, size, seconds, fps, cinematic, encoder, tmp: Path):
    cfg = None
    if cinematic:
        clip = tmp / "memory.mp4"
        if not clip.exists():
            make_memory_clip(clip)
        cfg = CinematicConfig(enabled=True)
        cfg.set_primary_video(probe_video(clip))
        cfg.add_interval(START_MS - 2000.0, START_MS + seconds * 1000 + 2000.0, video_start_ms=0.0, video_end_ms=15000.0,
                         fade_in_ms=400.0, fade_out_ms=400.0)
    scene = Scene(exact_lyrics(), demo_cover(), size, style=Style(title="Marea de luz", artist="Demo"), gpu=ctx.gpu,
                  cinematic=cfg, async_video=False)
    frames = round(seconds * fps)
    dt = 1 / fps
    try:
        surface = ctx.make_surface(*size)
        scene.engine.warmup(START_MS, dt, 3000)
        writer = None
        if encoder != "none":
            writer = ffmpeg.FfmpegWriter(tmp / f"bench_{encoder}_{int(cinematic)}.mp4", *size, fps, encoder).__enter__()
        t0 = time.perf_counter()
        for i in range(frames):
            if i:
                scene.engine.advance(dt)
            scene.render(surface.getCanvas())
            frame = ctx.read_rgba(surface)
            if writer is not None:
                writer.write(frame)
        if writer is not None:
            writer.__exit__(None, None, None)
        wall = time.perf_counter() - t0
    finally:
        scene.close()
    return frames / wall


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", default="1080x1920")
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--encoder", default="nvenc", help="nvenc | cpu | none (render only)")
    args = ap.parse_args()
    w, h = (int(v) for v in args.size.lower().split("x"))
    ctx = make_context(True)
    tmp = Path(tempfile.mkdtemp())
    print(f"context: {'GPU' if ctx.gpu else 'CPU'}  size {w}x{h}@{args.fps}  {args.seconds:g} s")
    try:
        for cinematic in (False, True):
            for enc in ("none", args.encoder) if args.encoder != "none" else ("none",):
                fps = bench(ctx, (w, h), args.seconds, args.fps, cinematic, enc, tmp)
                print(f"{'cinematic' if cinematic else 'normal   '}  {'render only ' if enc == 'none' else 'render+' + enc:<14} {fps:7.1f} fps  x{fps / args.fps:.2f} realtime")
    finally:
        ctx.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
