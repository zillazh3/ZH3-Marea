"""Album render benchmark: fps and x real time of the chunked renderer for normal and cinematic songs and several worker counts.

    .venv/Scripts/python tools/bench_album.py --size 1080x1920 --workers 1 2 3 --encoder nvenc [--seconds 30]

A synthetic album of three songs (--seconds each, so at least three 30 s chunks fit a 90 s album) with different covers; cinematic mode
gives every song a full-length synthetic memory video. Run it without QT_QPA_PLATFORM=offscreen to use the GPU. Compare the 1-worker rows with
`tools/bench_render.py` (single-song serial render) to see the cost of the compositor itself."""
from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from marea.album import audio as A  # noqa: E402
from marea.album import render as R  # noqa: E402
from marea.album.model import AlbumProject, AlbumTrack, album_to_dict  # noqa: E402
from marea.demo_cover import demo_cover  # noqa: E402
from marea.demo_song import exact_lyrics  # noqa: E402
from marea.export.ffmpeg import resolve_encoder  # noqa: E402
from marea.model.cinematic import CinematicConfig  # noqa: E402
from marea.project import ClipProject  # noqa: E402
from marea.render.cinematic import probe_video  # noqa: E402
from marea.sysutil import run_ffmpeg  # noqa: E402


def solid(rgb):
    import skia
    s = skia.Surface(256, 256)
    s.getCanvas().clear(skia.ColorSetRGB(*rgb))
    return s.makeImageSnapshot()


def build_album(folder: Path, size, seconds: float, cinematic: bool) -> AlbumProject:
    from tests.test_album_audio import write_source  # the same lossless writer the tests use
    memory = None
    if cinematic:
        memory = folder / "memory.mp4"
        if not memory.exists():
            run_ffmpeg(["-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={size[0]}x{size[1]}:rate=30:duration={seconds}", "-c:v", "libx264",
                        "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(memory)], timeout=600)
    covers = [demo_cover(), solid((30, 90, 160)), solid((160, 60, 40))]
    tracks = []
    for i in range(3):
        n = int(seconds * 44100)
        tone = (np.sin(2 * np.pi * 220 * (i + 1) * np.arange(n) / 44100) * 8000).astype(np.int32)[:, None].repeat(2, 1)
        info = A.probe_track(write_source(folder / f"t{i}.flac", tone))
        clip = ClipProject(exact_lyrics(), f"Song {i + 1}", "Artist", covers[i], audio_file=info.path)
        if memory is not None:
            cfg = CinematicConfig(enabled=True)
            cfg.set_primary_video(probe_video(memory))
            cfg.add_interval(0.0, seconds * 1000, video_start_ms=0.0, video_end_ms=seconds * 1000, fade_in_ms=300.0, fade_out_ms=300.0)
            clip.cinematic = cfg
        tracks.append(AlbumTrack(info, clip.title, clip.artist, clip=clip))
    return AlbumProject("Bench", "Marea", tracks)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", default="1080x1920")
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--workers", type=int, nargs="+", default=[1, 2, 3])
    ap.add_argument("--encoder", default="nvenc")
    ap.add_argument("--modes", nargs="+", default=["normal", "cinematic"])
    ap.add_argument("--fps", type=int, default=60)
    a = ap.parse_args()
    size = tuple(int(x) for x in a.size.split("x"))
    backend, codec = resolve_encoder(a.encoder, "h264")
    print(f"{a.size} @ {a.fps}, 3 songs x {a.seconds:.0f} s, encoder {backend}/{codec}")
    for mode in a.modes:
        root = Path(tempfile.mkdtemp(prefix="marea_bench_album_"))
        try:
            album = build_album(root, size, a.seconds, mode == "cinematic")
            for w in a.workers:
                job = R.AlbumJob(album_to_dict(album), root / f"out_{w}.mp4", size=size, fps=a.fps, encoder=backend, codec=codec, container="mp4",
                                 workers=w, cache_root=root / f"cache_{w}")
                t0 = time.perf_counter()
                R.render_album(job)
                took = time.perf_counter() - t0
                frames = R.frame_count(3 * int(a.seconds * 44100), 44100, a.fps)
                print(f"  {mode:9s} {w} worker(s): {frames / took:6.1f} fps  {frames / took / a.fps:5.2f}x real time  ({took:.0f} s for {frames} frames)", flush=True)
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
