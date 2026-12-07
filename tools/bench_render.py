"""Render benchmark on the demo song:  python tools/bench_render.py [--size 1080x1920] [--seconds 10] [--encoder nvenc|cpu|none]

Prints fps and x-realtime for the normal and the cinematic background, render only (GPU readback included) and,
unless --encoder none, render + piped encode. Used to prove that new features do not slow the existing modes.

Extra options for the GPU-offload work:
  --wordfx           render with a word-FX plan on the demo lyrics
  --kinetic [PRESET] with --wordfx: kinetic motion. No value = each category's default preset; a preset id (e.g. falling-apart) = every line of the demo
  --normal-only      skip the cinematic background pass
  --style NAME       standard (default), chroma (atmosphere, aurora, VHS and a glitch span on) or pliegue; the cinematic pass is skipped
  --profile          cProfile the render+encode loop and print the top 25 by cumulative time
  --dump DIR         decode a few frames of the encoded mp4 into DIR/<name>/frame_N.npy (compare with tools/compare_frames.py)
  --name NAME        label for the dump folder (default: <size>_<encoder>)
  --repeat N         run each case N times and print the median (the GPU is shared with other apps: Parsec, Discord, overlays)
  --no-render-only   skip the render-only pass
  --raw rgba|yuv420p frame format piped to ffmpeg: rgba = the old path (CPU swscale), yuv420p = converted on the GPU (default)
CPU numbers (python process, ffmpeg child) are seconds of CPU time per second of video; GPU/NVENC use comes from nvidia-smi.
"""
import argparse
import cProfile
import ctypes
import pstats
import queue
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from marea.demo_cover import demo_cover  # noqa: E402
from marea.demo_song import exact_lyrics  # noqa: E402
from marea.export import ffmpeg  # noqa: E402
from marea.model.chroma import AtmosphereOptions, ChromaOptions  # noqa: E402
from marea.model.cinematic import CinematicConfig  # noqa: E402
from marea.model.pliegue import PliegueOptions  # noqa: E402
from marea.render.cinematic import probe_video  # noqa: E402
from marea.render.gpu import make_context  # noqa: E402
from marea.render.scene import Scene, Style  # noqa: E402
from marea.sysutil import NO_WINDOW  # noqa: E402
from marea.wordfx import library  # noqa: E402
from marea.wordfx.plan import build_plan  # noqa: E402

START_MS = 17000  # a dense stretch of the demo song
DUMP_FRAMES = (30, 300, 600, 900, 1200, 1500)  # indices decoded for the visual-parity check


def make_memory_clip(path: Path):
    """A small synthetic memory clip (gradient) so the cinematic path decodes real video."""
    w, h = 1280, 720
    subprocess.run([ffmpeg.find_ffmpeg("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc2=size={w}x{h}:rate=30:duration=20", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)],
                   check=True)


def child_cpu_seconds(proc: subprocess.Popen) -> float:
    """User+kernel CPU seconds of a finished child (Windows; the Popen handle stays valid after exit)."""
    ft = [wintypes.FILETIME() for _ in range(4)]
    ok = ctypes.windll.kernel32.GetProcessTimes(wintypes.HANDLE(int(proc._handle)), *(ctypes.byref(f) for f in ft))
    if not ok:
        return float("nan")
    to_s = lambda f: ((f.dwHighDateTime << 32) | f.dwLowDateTime) / 1e7  # noqa: E731
    return to_s(ft[2]) + to_s(ft[3])


class GpuSampler:
    """Samples `nvidia-smi` every 250 ms: mean GPU and NVENC utilisation (None when nvidia-smi is missing)."""

    def __init__(self):
        self.gpu, self.enc = [], []
        self._proc = None
        try:
            self._proc = subprocess.Popen(["nvidia-smi", "--query-gpu=utilization.gpu,utilization.encoder", "--format=csv,noheader,nounits",
                                           "-lms", "250"], stdout=subprocess.PIPE, text=True, creationflags=NO_WINDOW)
        except OSError:
            return
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self._proc.stdout:
            try:
                g, e = (float(v) for v in line.split(","))
            except ValueError:
                continue
            self.gpu.append(g)
            self.enc.append(e)

    def stop(self) -> tuple[float | None, float | None]:
        if self._proc:
            self._proc.kill()
        mean = lambda v: round(statistics.fmean(v), 1) if v else None  # noqa: E731
        return mean(self.gpu), mean(self.enc)


def decode_frames(video: Path, size, indices, dest: Path):
    """Decode frames `indices` of `video` as rgb24 into dest/frame_<n>.npy."""
    w, h = size
    sel = "+".join(f"eq(n\\,{i})" for i in indices)
    out = subprocess.run([ffmpeg.find_ffmpeg("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(video), "-vf", f"select='{sel}'",
                          "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True,
                         creationflags=NO_WINDOW).stdout
    dest.mkdir(parents=True, exist_ok=True)
    frame_bytes = w * h * 3
    for k, i in enumerate(indices[: len(out) // frame_bytes]):
        np.save(dest / f"frame_{i}.npy", np.frombuffer(out, np.uint8, frame_bytes, k * frame_bytes).reshape(h, w, 3))


def p(values, q):
    return statistics.quantiles(values, n=100)[q - 1] if len(values) > 1 else values[0]


def style_options(style: str):
    """Full-frame renderer options for a non-standard style, with the costly extras on."""
    if style == "chroma":
        s = START_MS / 1000
        return ChromaOptions(atmosphere=AtmosphereOptions(enabled=True, fx=("sparkles", "rain", "aurora", "dust"), vhs=True,
                                                          glitch="custom", glitch_spans=((s + 2, s + 5, 0.7),)))
    return PliegueOptions() if style == "pliegue" else None


def bench(ctx, size, seconds, fps, cinematic, encoder, tmp: Path, wordfx=False, profile=False, dump: Path | None = None,
          raw: str = "yuv420p", kinetic: str | None = None, style: str = "standard"):
    yuv = raw == "yuv420p" and ctx.yuv and ctx.yuv_fits(*size)
    cfg = None
    if cinematic:
        clip = tmp / "memory.mp4"
        if not clip.exists():
            make_memory_clip(clip)
        cfg = CinematicConfig(enabled=True)
        cfg.set_primary_video(probe_video(clip))
        cfg.add_interval(START_MS - 2000.0, START_MS + seconds * 1000 + 2000.0, video_start_ms=0.0, video_end_ms=15000.0,
                         fade_in_ms=400.0, fade_out_ms=400.0)
    lyrics = exact_lyrics()
    plan = None
    if wordfx:
        kin = {}
        if kinetic is not None:  # worst case: a preset on every line, so every word moves
            from marea.kinetic.presets import Store
            from marea.wordfx.songs import Override
            kin = dict(kinetic_store=Store(), overrides=[Override(line=i, kinetic=kinetic) for i in range(len(lyrics.lines))] if kinetic != "default" else [])
        plan = build_plan(lyrics, library.load(library.BUNDLED), track_id="bench", **kin)
    scene = Scene(lyrics, demo_cover(), size, style=Style(title="Marea de luz", artist="Demo"), gpu=ctx.gpu,
                  cinematic=cfg, async_video=False, wordfx=plan, chroma=style_options(style))
    frames = round(seconds * fps)
    dt = 1 / fps
    t_sim, t_draw, t_read, t_write = [], [], [], []
    out_path = tmp / f"bench_{encoder}_{int(cinematic)}.mp4"
    out_path.unlink(missing_ok=True)  # FfmpegWriter creates its file exclusively
    prof = cProfile.Profile() if profile else None
    gpu_sampler = GpuSampler()
    try:
        surface = ctx.make_surface(*size)
        scene.engine.warmup(START_MS, dt, 3000)
        writer = None
        if encoder != "none":
            writer = ffmpeg.FfmpegWriter(out_path, *size, fps, encoder, pix_in="yuv420p" if yuv else "rgba").__enter__()
        pending = queue.Queue(maxsize=3)  # same shape as export/job.py: the render thread feeds a writer thread

        def pump():
            while (f := pending.get()) is not None:
                writer.write(f)

        pump_thread = threading.Thread(target=pump, daemon=True)
        if writer is not None:
            pump_thread.start()
        cpu0, t0 = time.process_time(), time.perf_counter()
        if prof:
            prof.enable()
        for i in range(frames):
            a = time.perf_counter()
            if i:
                scene.engine.advance(dt)
            b = time.perf_counter()
            scene.render(surface.getCanvas())
            c = time.perf_counter()
            frame = (ctx.read_yuv420 if yuv else ctx.read_rgba)(surface)  # GPU work is submitted here, so this includes the GPU wait
            d = time.perf_counter()
            if dump is not None and writer is None and i in DUMP_FRAMES:  # lossless frames, for pixel-identical checks
                dump.mkdir(parents=True, exist_ok=True)
                np.save(dump / f"frame_{i}.npy", ctx.read_rgba(surface)[..., :3])
            if writer is not None:
                pending.put(frame)  # blocks only when the encoder is the bottleneck
            e = time.perf_counter()
            t_sim.append(b - a), t_draw.append(c - b), t_read.append(d - c), t_write.append(e - d)
        if prof:
            prof.disable()
        if writer is not None:
            pending.put(None)
            pump_thread.join()
        py_cpu = time.process_time() - cpu0
        if writer is not None:
            writer.__exit__(None, None, None)
        wall = time.perf_counter() - t0
        ff_cpu = child_cpu_seconds(writer.proc) if writer is not None else 0.0
    finally:
        scene.close()
        gpu_pct, enc_pct = gpu_sampler.stop()
    if dump is not None and encoder != "none":
        decode_frames(out_path, size, [i for i in DUMP_FRAMES if i < frames], dump)
    video_s = frames / fps
    ms = lambda v: f"{statistics.median(v) * 1e3:5.2f}/{p(v, 95) * 1e3:5.2f}"  # noqa: E731
    print(f"{'cinematic' if cinematic else 'normal   '}  {'render only ' if encoder == 'none' else 'render+' + encoder:<14} "
          f"{frames / wall:6.1f} fps  x{frames / wall / fps:.2f}  wall {wall:5.1f}s | ms p50/p95  sim {ms(t_sim)}  draw {ms(t_draw)}  "
          f"read {ms(t_read)}  write {ms(t_write)} | CPU s/s  python {py_cpu / video_s:.2f}  ffmpeg {ff_cpu / video_s:.2f} | "
          f"GPU {gpu_pct}%  NVENC {enc_pct}%")
    if prof:
        pstats.Stats(prof).strip_dirs().sort_stats("cumulative").print_stats(25)
    return dict(fps=frames / wall, wall=wall, py=py_cpu / video_s, ff=ff_cpu / video_s, gpu=gpu_pct, enc=enc_pct,
                draw=statistics.median(t_draw) * 1e3, read=statistics.median(t_read) * 1e3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", default="1080x1920")
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--encoder", default="nvenc", help="nvenc | cpu | none (render only)")
    ap.add_argument("--wordfx", action="store_true")
    ap.add_argument("--kinetic", nargs="?", const="default", help="with --wordfx: kinetic motion (see the module docstring)")
    ap.add_argument("--normal-only", action="store_true")
    ap.add_argument("--style", default="standard", choices=("standard", "chroma", "pliegue"))
    ap.add_argument("--profile", action="store_true")
    ap.add_argument("--dump", type=Path)
    ap.add_argument("--name")
    ap.add_argument("--repeat", type=int, default=1, help="run each case N times and print the median")
    ap.add_argument("--raw", default="yuv420p", choices=("rgba", "yuv420p"), help="frame format sent to the encoder (rgba = the old CPU-swscale path)")
    ap.add_argument("--no-render-only", action="store_true", help="skip the render-only pass")
    args = ap.parse_args()
    w, h = (int(v) for v in args.size.lower().split("x"))
    ctx = make_context(True)
    tmp = Path(tempfile.mkdtemp())
    print(f"context: {'GPU' if ctx.gpu else 'CPU'}  size {w}x{h}@{args.fps}  {args.seconds:g} s  wordfx={args.wordfx} kinetic={args.kinetic} style={args.style}")
    try:
        for cinematic in (False,) if args.normal_only or args.style != "standard" else (False, True):
            for enc in ("none", args.encoder) if args.encoder != "none" and not args.no_render_only else (args.encoder,):
                dump = args.dump / (args.name or f"{w}x{h}_{enc}") if args.dump and not cinematic else None
                runs = [bench(ctx, (w, h), args.seconds, args.fps, cinematic, enc, tmp, args.wordfx, args.profile, dump, args.raw, args.kinetic, args.style)
                        for _ in range(args.repeat)]
                if args.repeat > 1:  # other apps (Parsec, Discord...) share the GPU/NVENC: judge by the median, check enc% on non-NVENC runs
                    med = {k: statistics.median(r[k] or 0 for r in runs) for k in runs[0]}
                    print(f"  median of {args.repeat}: {med['fps']:.1f} fps  wall {med['wall']:.1f}s  CPU s/s python {med['py']:.2f} ffmpeg {med['ff']:.2f}  "
                          f"GPU {med['gpu']:.1f}%  NVENC {med['enc']:.1f}%  (fps range {min(r['fps'] for r in runs):.1f}-{max(r['fps'] for r in runs):.1f})")
    finally:
        ctx.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
