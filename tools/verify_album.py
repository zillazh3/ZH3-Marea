"""Verify an album end to end with real audio files: bit-identical audio, no lyric drift, no background jumps, frame-exact video.

    .venv/Scripts/python tools/verify_album.py song1.mp3 song2.flac ... --out C:/tmp/album_check [--size 1080x1920] [--workers 2] [--cinematic]

Songs get the demo lyrics (30 s) so the lyric hand-over is exercised at every boundary; --cinematic gives the second song a
synthetic "memory" video. Needs a GPU for the frame comparison (run without QT_QPA_PLATFORM=offscreen). The video is an MKV with FLAC audio so the
audio can be compared sample by sample. Writes contact sheets (boundary -1 s .. +1 s) next to the video."""
from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from marea.album import audio as A  # noqa: E402
from marea.album import render as R  # noqa: E402
from marea.album.model import AlbumProject, AlbumTrack, album_to_dict  # noqa: E402
from marea.album.scene import AlbumScene  # noqa: E402
from marea.album.timing import local_ms_at_frame  # noqa: E402
from marea.audio import local  # noqa: E402
from marea.demo_cover import demo_cover  # noqa: E402
from marea.demo_song import exact_lyrics  # noqa: E402
from marea.export.ffmpeg import resolve_encoder  # noqa: E402
from marea.model.cinematic import CinematicConfig  # noqa: E402
from marea.project import ClipProject  # noqa: E402
from marea.render.cinematic import probe_video  # noqa: E402
from marea.render.gpu import make_context  # noqa: E402
from marea.render.scene import Scene, Style  # noqa: E402
from marea.sysutil import find_ffmpeg, run_ffmpeg  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, text: str):
    print(("  ok    " if ok else "  FAIL  ") + text, flush=True)
    if not ok:
        FAILS.append(text)


def native_pcm(info: A.TrackInfo, fmt: A.AlbumFormat) -> bytes:
    """The track decoded by itself, in the album's raw format: what the joined audio must contain, back to back."""
    r = subprocess.run([find_ffmpeg(), "-v", "error", "-i", str(info.path), "-vn", "-f", fmt.raw, "-ac", str(fmt.channels), "-ar", str(fmt.rate), "-"],
                       capture_output=True)
    return r.stdout


def fingerprint(path: str) -> tuple[str, int]:
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest(), Path(path).stat().st_mtime_ns


def cover_of(info: A.TrackInfo):
    import skia
    png = A.extract_cover(info.path) if info.has_cover else None
    return skia.Image.MakeFromEncoded(skia.Data.MakeWithCopy(png)) if png else demo_cover()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--out", required=True)
    ap.add_argument("--size", default="1080x1920")
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--encoder", default="auto")
    ap.add_argument("--transition", type=float, default=2.0)
    ap.add_argument("--cinematic", action="store_true")
    ap.add_argument("--skip-render", action="store_true", help="reuse OUT/album.mkv from a previous run and only verify it")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    size = tuple(int(x) for x in a.size.split("x"))

    print("1. audio")
    before = {f: fingerprint(f) for f in a.files}
    infos = [A.probe_track(f) for f in a.files]
    fmt = A.plan_format(infos)
    print("  warnings:", sorted({w.code for w in A.plan_warnings(infos, fmt)}))
    res = A.build_album_audio(infos, out / "album.wav", "wav")
    pcm = (out / "album.wav").read_bytes()
    reference = b"".join(native_pcm(i, fmt) for i in infos)
    got = np.frombuffer(pcm[-len(reference):], np.uint8)  # the wav header is in front
    check(got.tobytes() == reference, f"album.wav is bit-identical to the {len(infos)} songs decoded on their own ({len(reference) / fmt.frame_bytes} samples)")
    check(sum(res.timing.lengths) * fmt.frame_bytes == len(reference), "timing table lengths add up to the decoded samples")
    check(all(fingerprint(f) == before[f] for f in a.files), f"the {len(a.files)} source files are untouched (SHA-256 and modification time)")

    tracks = []
    for i, info in enumerate(infos):
        clip = ClipProject(exact_lyrics(), info.title or f"Song {i + 1}", info.artist, cover_of(info), audio_file=info.path)
        tracks.append(AlbumTrack(info, clip.title, clip.artist, clip=clip))
    if a.cinematic and len(tracks) > 1:
        memory = out / "memory.mp4"
        run_ffmpeg(["-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={size[0]}x{size[1]}:rate=30:duration=30", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(memory)], timeout=300)
        cfg = CinematicConfig(enabled=True)
        cfg.set_primary_video(probe_video(memory))
        end = res.timing.duration_ms(1)
        cfg.add_interval(0.0, end, video_start_ms=0.0, video_end_ms=30000.0, fade_in_ms=500.0, fade_out_ms=500.0)
        tracks[1].clip.cinematic = cfg
    album = AlbumProject("Verification", "Marea", tracks, res.timing)
    timing, fps = res.timing, a.fps
    frames = R.frame_count(timing.total_samples, timing.rate, fps)

    print("2. lyric drift (the clock of every song against the timing table)")
    probe_sc = AlbumScene(album, (270, 480), transition_ms=a.transition * 1000)
    worst = 0.0
    for k in range(len(tracks)):
        f0 = math.ceil(timing.start_ms(k) * fps / 1000) + 1
        f1 = min(frames - 1, math.ceil((timing.start_ms(k) + timing.duration_ms(k)) * fps / 1000) - 1)
        probe_sc.engine.warmup(f0 * 1000 / fps, 1 / fps, 3000)
        for f in range(f0, f1 + 1):
            if f > f0:
                probe_sc.engine.advance(1 / fps)
            if (f - f0) % 997 == 0 or f == f1:
                expected = local_ms_at_frame(f, fps, timing.rate, timing.start_sample(k)) - probe_sc.offset_ms(k)
                worst = max(worst, abs(probe_sc._scenes[k].engine.t * 1000 - expected))
        # and the visible state: the active line equals a stand-alone song warmed straight at that moment
        alone = Scene(tracks[k].clip.lyrics, tracks[k].clip.cover, (270, 480))
        alone.engine.warmup(expected)
        check(probe_sc._scenes[k].engine.active == alone.engine.active, f"song {k + 1}: active line at its last frame matches a stand-alone song")
        alone.close()
    probe_sc.close()
    check(worst < 1e-3, f"song clocks never drift from the table (worst {worst:.6f} ms over {frames} frames)")

    print("3. render")
    backend, codec = resolve_encoder(a.encoder, "h264")
    job = R.AlbumJob(album_to_dict(album), out / "album.mkv", size=size, fps=fps, encoder=backend, codec=codec, container="mkv",
                     transition_ms=a.transition * 1000, workers=a.workers, cache_root=out / "cache")
    t0, last = time.perf_counter(), [0.0]

    def progress(p: R.AlbumProgress):
        if time.perf_counter() - last[0] > 15:
            last[0] = time.perf_counter()
            print(f"  {p.stage} {p.done}/{p.total} {p.fps:.0f} fps {p.speed:.2f}x song {p.track + 1}/{p.tracks}", flush=True)

    if a.skip_render:
        video = out / "album.mkv"
    else:
        (out / "album.mkv").unlink(missing_ok=True)
        video = R.render_album(job, progress)
        took = time.perf_counter() - t0
        print(f"  rendered {frames} frames in {took:.0f} s = {frames / took:.1f} fps ({frames / took / fps:.2f}x real time, {a.workers} workers, {backend})")

    print("4. output")
    r = run_ffmpeg(["-hide_banner", "-i", str(video), "-map", "0:v:0", "-c", "copy", "-f", "null", "-"], timeout=300)
    n = int(re.findall(r"frame=\s*(\d+)", r.stderr.decode())[-1])
    check(n == frames, f"video has {n} frames, expected {frames}")
    dec = run_ffmpeg(["-v", "error", "-i", str(video), "-map", "0:a:0", "-f", fmt.raw, "-ac", str(fmt.channels), "-"], timeout=600).stdout
    check(dec == reference, "audio inside the video (FLAC) is bit-identical to the joined songs")

    print("5. frames vs the render pipeline, background steps, contact sheets")
    ctx = make_context(True)
    check(ctx.gpu, "GPU context")
    scene = AlbumScene(album, size, ctx=ctx, transition_ms=a.transition * 1000)
    surface = ctx.make_surface(*size)
    w, h = size

    def encoded(t_s: float) -> np.ndarray:
        r = run_ffmpeg(["-v", "error", "-ss", f"{t_s:.4f}", "-i", str(video), "-map", "0:v:0", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "-"], timeout=120)
        return np.frombuffer(r.stdout, np.uint8).reshape(h, w, 4)

    probes = [timing.start_ms(k) / 1000 + d for k in range(len(tracks)) for d in (-1.0, 0.0, 1.0, 5.0) if 0 < timing.start_ms(k) / 1000 + d < frames / fps - 1]
    probes += [frames / fps - 1.0]
    for t_s in probes:
        f = round(t_s * fps)
        scene.engine.warmup(f * 1000 / fps, 1 / fps, 3000)
        scene.render(surface.getCanvas())
        ref = ctx.read_rgba(surface).astype(np.float64)
        mse = ((ref[..., :3] - encoded(f / fps)[..., :3]) ** 2).mean()
        psnr = 99.0 if mse == 0 else 10 * math.log10(255 ** 2 / mse)
        check(psnr > 28, f"frame {f} ({t_s:.2f} s): {psnr:.1f} dB against the pipeline")
    # the picture itself (no encode): background steps over every transition window
    small = (270, 480) if h >= w else (480, 270)
    bg = AlbumScene(album, small, transition_ms=a.transition * 1000)
    for k in range(1, len(tracks)):
        win = bg.window_ms(k)
        t0f, t1f = math.floor((timing.start_ms(k) - win / 2) * fps / 1000), math.ceil((timing.start_ms(k) + win / 2) * fps / 1000)
        import skia
        s = skia.Surface(*small)
        series = []
        for f in range(t0f, t1f + 1):
            bg.engine.warmup(f * 1000 / fps, 1 / fps, 3000)
            bg.render_background(s.getCanvas())
            series.append(s.makeImageSnapshot().toarray().astype(np.int16))
        steps = [float(np.abs(b - x).mean()) for x, b in zip(series, series[1:])]
        total = float(np.abs(series[-1] - series[0]).mean())
        check(max(steps) <= total * 1.5 / max(1, len(steps)) * 2.2 + 1.0, f"boundary {k}: background changes smoothly (max step {max(steps):.2f}, total {total:.2f})")
        cells = []
        for d in (-1.0, -0.5, 0.0, 0.5, 1.0):
            png = out / f"sheet_{k}_{d:+.1f}.png"
            run_ffmpeg(["-y", "-v", "error", "-ss", f"{timing.start_ms(k) / 1000 + d:.4f}", "-i", str(video), "-frames:v", "1", "-vf", "scale=270:-2", str(png)], timeout=60)
            cells.append(png)
        run_ffmpeg(["-y", "-v", "error", *[x for c in cells for x in ("-i", str(c))], "-filter_complex", f"hstack=inputs={len(cells)}", str(out / f"boundary_{k}.png")], timeout=60)
        for c in cells:
            c.unlink(missing_ok=True)
    bg.close()
    scene.close()
    ctx.close()
    print("\nRESULT:", "all checks passed" if not FAILS else f"{len(FAILS)} FAILED")
    for f in FAILS:
        print("  -", f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
