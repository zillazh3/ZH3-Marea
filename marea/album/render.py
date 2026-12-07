"""Offline album video render: the album is cut into a fixed grid of 30 s chunks, each rendered and encoded on its own (in parallel
worker processes), then concatenated with stream copy and muxed once with the joined album audio.

The grid never depends on the number of workers: a chunk is a pure function of (album, settings, chunk index), because every chunk
starts by re-warming its scenes (`warmup`, 3 s of pre-roll). So serial, parallel and resumed renders give the same frames.
A chunk file only exists under its final name once ffmpeg finished it: that rename is the resume marker."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import multiprocessing as mp
import os
import queue as queue_mod
import shutil
import subprocess
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

import numpy as np

from marea import paths
from marea.album import audio as album_audio
from marea.album.model import AlbumProject, album_from_dict
from marea.album.moments import album_moment_plans
from marea.album.scene import AlbumScene
from marea.album.timing import AlbumTiming
from marea.album.wordfx import album_wordfx_plans, plans_digest
from marea.engine.engine import Params
from marea.export.ffmpeg import FfmpegWriter
from marea.i18n import t
from marea.render.gpu import make_context
from marea.sysutil import NO_WINDOW, find_ffmpeg
from marea.version import VERSION

CHUNK_S = 30  # seconds of video per chunk: the grid that makes the output independent of the worker count
PREROLL_MS = 3000  # every chunk re-warms its scenes this long before its first frame
CONTAINERS = {"mp4": ".mp4", "mkv": ".mkv", "mov": ".mov"}  # mp4: AAC 320k, mkv: FLAC (lossless), mov: PCM (lossless)


class AlbumRenderCancelled(Exception):
    pass


@dataclass
class AlbumJob:
    album: dict  # `album_to_dict(...)`: plain data, so the job crosses into the worker processes
    out_path: Path
    size: tuple[int, int] = (1080, 1920)
    fps: int = 60
    encoder: str = "cpu"  # concrete backend (`ffmpeg.resolve_encoder`)
    codec: str = "h264"
    container: str = "mp4"
    transition_ms: float = 2000.0
    workers: int = 2
    chunk_s: int = CHUNK_S  # tests shrink it; it is part of the work folder's identity
    params: Params = field(default_factory=Params)  # only `reduce` is read: the album's reduced motion, on top of each look
    prefer_gpu: bool = True
    require_gpu: bool = False  # Settings «GPU»: no silent fallback to the CPU raster
    cache_root: Path | None = None  # default: app data / album_cache
    bridge_moments: bool = False  # a song's last moment may run through the track change (see `album.moments.plan_for_track`); decides the plans only
    moments: dict = field(default_factory=dict)  # song index -> MomentPlan, built once in the parent (`render_album`); not part of the chunk identity
    wordfx_flags: dict = field(default_factory=dict)  # `album.wordfx.wordfx_flags`: what the plans below are built with
    wordfx: dict = field(default_factory=dict)  # song index -> FxPlan, built once in the parent (`render_album`); its digest is in `job_key`
    # what the export queue expects of any job
    loop = None
    audio_path = None
    start_ms = 0.0
    end_ms = 0.0

    def __post_init__(self):
        if self.container not in CONTAINERS:
            raise ValueError(self.container)

    @property
    def frames(self) -> int:
        timing = self.album.get("timing")
        return frame_count(sum(timing["lengths"]), timing["rate"], self.fps) if timing else 0


@dataclass
class AlbumProgress:
    stage: str  # "audio" | "render" | "mux"
    done: int = 0  # frames
    total: int = 0
    fps: float = 0.0  # rendered frames per second so far (this session)
    speed: float = 0.0  # fps / the video's fps: x realtime
    eta: float | None = None  # seconds
    track: int = 0  # index of the song being rendered (the furthest chunk)
    tracks: int = 0
    title: str = ""


def frame_count(samples: int, rate: int, fps: int) -> int:
    """Whole frames that cover every audio sample (the video is never shorter than the audio, and at most one frame longer)."""
    return max(1, -(-samples * fps // rate))


def chunk_count(frames: int, job: AlbumJob) -> int:
    return -(-frames // (job.chunk_s * job.fps))


def chunk_range(c: int, frames: int, job: AlbumJob) -> tuple[int, int]:
    """(first frame, end frame) of chunk `c`."""
    n = job.chunk_s * job.fps
    return c * n, min(frames, (c + 1) * n)


def chunk_name(c: int) -> str:
    return f"chunk_{c:05d}.mkv"


# ---- identity of a render ----
def job_key(job: AlbumJob, project: AlbumProject) -> str:
    """Names the work folder: the same album, files and settings resume the same chunks; anything that changes a pixel starts afresh."""
    raw = {k: v for k, v in job.album.items() if k != "timing"}
    files = []
    for tr in project.tracks:
        try:
            st = Path(tr.info.path).stat()
            files.append((str(tr.info.path), st.st_size, st.st_mtime_ns))
        except OSError:
            files.append((str(tr.info.path), None, None))
    settings = {"size": list(job.size), "fps": job.fps, "encoder": job.encoder, "codec": job.codec, "transition": job.transition_ms,
                "gpu": job.prefer_gpu, "params": dataclasses.asdict(job.params), "wordfx": plans_digest(job.wordfx),
                "chunk": job.chunk_s, "preroll": PREROLL_MS, "app": VERSION}
    blob = json.dumps({"album": raw, "files": files, "settings": settings}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def moments_digest(plans: dict) -> str:
    """What the moments of every song look like (they depend on the audio analysis and the word library, which `job_key` cannot see)."""
    body = [[i, [(m.start_ms, m.end_ms, m.pre_ms, m.release_ms, m.tier, m.depth, m.rgb, m.settle_ms) for m in p.moments], round(p.total_lost_s, 3)] for i, p in sorted(plans.items()) if p]
    return hashlib.sha1(json.dumps(body, default=str).encode()).hexdigest()


def _sync_moments_stamp(folder: Path, digest: str):
    """Finished chunks stay valid only for the plans they were rendered with: another plan (a track that now decodes, new library rules)
    starts the chunks afresh instead of cutting a moment at a chunk seam."""
    stamp = folder / "moments.sha"
    try:
        same = stamp.read_text(encoding="utf-8") == digest
    except OSError:
        same = False
    if not same:
        for old in folder.glob("chunk_*.mkv"):
            old.unlink(missing_ok=True)
        stamp.write_text(digest, encoding="utf-8")


def work_dir(job: AlbumJob, project: AlbumProject) -> Path:
    return (job.cache_root or paths.app_data() / "album_cache") / job_key(job, project)


# ---- one chunk ----
def render_chunk_frames(project: AlbumProject, job: AlbumJob, c: int, ctx, cancel: Callable[[], bool] | None = None,
                        *, yuv: bool = False) -> Iterator[np.ndarray]:
    """Raw RGBA frames of chunk `c` (planar yuv420p from the GPU with `yuv`). A fresh `AlbumScene` per chunk: nothing a previous chunk did can leak into this one."""
    read = ctx.read_yuv420 if yuv else ctx.read_rgba
    frames = frame_count(project.timing.total_samples, project.timing.rate, job.fps)
    first, end = chunk_range(c, frames, job)
    dt = 1 / job.fps
    scene = AlbumScene(project, job.size, ctx=ctx, params=Params(**vars(job.params)), transition_ms=job.transition_ms,
                       moment_plans=job.moments, bridge_moments=job.bridge_moments, wordfx_plans=job.wordfx)
    try:
        surface = ctx.make_surface(*job.size)
        canvas = surface.getCanvas()
        scene.engine.warmup(first * 1000 / job.fps, dt, PREROLL_MS)
        for i in range(first, end):
            if cancel is not None and cancel():
                raise AlbumRenderCancelled()
            if i > first:
                scene.engine.advance(dt)
            scene.render(canvas)
            yield read(surface)
    finally:
        scene.close()


def encode_chunk(project: AlbumProject, job: AlbumJob, c: int, folder: Path, ctx, *, on_frames: Callable[[int], None] | None = None,
                 cancel: Callable[[], bool] | None = None) -> Path:
    """Render chunk `c` into `chunk_xxxxx.mkv` (video only). The file appears under its final name only when ffmpeg finished it."""
    final = folder / chunk_name(c)
    part = folder / f"chunk_{c:05d}.part.mkv"
    part.unlink(missing_ok=True)  # a crashed worker's leftover
    done = 0
    yuv = ctx.yuv and ctx.yuv_fits(*job.size)
    pending: queue_mod.Queue = queue_mod.Queue(maxsize=3)  # as in export/job.py: the render does not wait for the encoder pipe
    errors: list[BaseException] = []

    def write_loop():
        while (frame := pending.get()) is not None:
            if not errors:  # after a failure keep draining, so the render never blocks on a full queue
                try:
                    out.write(frame)
                except BaseException as e:
                    errors.append(e)

    with FfmpegWriter(part, *job.size, job.fps, job.encoder, codec=job.codec, pix_in="yuv420p" if yuv else "rgba") as out:
        writer = threading.Thread(target=write_loop, daemon=True)
        writer.start()
        try:
            try:
                for frame in render_chunk_frames(project, job, c, ctx, cancel, yuv=yuv):
                    if errors:
                        break
                    pending.put(frame)
                    done += 1
                    if on_frames is not None and done % 30 == 0:
                        on_frames(30)
            finally:
                pending.put(None)
                writer.join()
            if errors:
                raise errors[0]
        except BaseException:
            out.abort()
            raise
    if on_frames is not None and done % 30:
        on_frames(done % 30)
    os.replace(part, final)
    return final


# ---- workers ----
def worker_main(job: AlbumJob, folder: Path, todo, results, cancel):
    """Process entry (spawn): takes chunk indices until the sentinel; every message to `results` is a tuple."""
    ctx = None
    try:
        project = album_from_dict(job.album)
        ctx = make_context(job.prefer_gpu, job.require_gpu)
        while (c := todo.get()) is not None:
            if cancel.is_set():
                break
            encode_chunk(project, job, c, folder, ctx, on_frames=lambda n, c=c: results.put(("frames", c, n)), cancel=cancel.is_set)
            results.put(("chunk", c))
        results.put(("idle",))
    except AlbumRenderCancelled:
        results.put(("cancelled",))
    except BaseException as e:
        results.put(("error", str(e), traceback.format_exc()))
    finally:
        if ctx is not None:
            ctx.close()


# ---- the whole job ----
def _prune(root: Path, keep: Path, days: int = 14):
    """Work folders of cancelled or failed renders stay for a resume; the ones nobody came back to in two weeks go."""
    limit = time.time() - days * 86400
    for d in root.iterdir():
        try:
            if d != keep and d.is_dir() and d.stat().st_mtime < limit:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def _concat_list(folder: Path, chunks: list[str]) -> Path:
    lst = folder / "chunks.txt"
    lst.write_text("".join(f"file '{n}'\n" for n in chunks), encoding="utf-8")  # plain ASCII names, relative to this folder
    return lst


def _mux_command(job: AlbumJob, lst: Path, audio: Path, bits: int, out: Path) -> list[str]:
    acodec = {"mp4": ["-c:a", "aac", "-b:a", "320k"], "mkv": ["-c:a", "flac"],
              "mov": ["-c:a", "pcm_s16le" if bits <= 16 else "pcm_s24le"]}[job.container]
    cmd = [find_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-i", str(lst), "-i", str(audio),
           "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", *acodec]
    if job.container in ("mp4", "mov"):
        cmd += ["-movflags", "+faststart"]
    return cmd + [str(out)]


def render_album(job: AlbumJob, progress: Callable[[AlbumProgress], None] | None = None,
                 cancelled: Callable[[], bool] | None = None) -> Path:
    """Join the audio, render every missing chunk (`job.workers` processes), concatenate and mux. Blocking; run it off the UI thread.
    Finished chunks stay in the work folder if the job is cancelled or fails, so the next run resumes; a success removes the folder."""
    cancelled = cancelled or (lambda: False)
    report = progress or (lambda p: None)
    project = album_from_dict(job.album)
    if not project.tracks:
        raise album_audio.AlbumError(t("errors.album.noTracks"))
    if job.out_path.exists():
        raise RuntimeError(t("export.writeFailed", name=job.out_path.name))
    # the effect plans first: what they draw is part of the work folder's identity
    job = dataclasses.replace(job, wordfx=album_wordfx_plans(
        project, job.wordfx_flags, progress=lambda i, n, title: report(AlbumProgress("audio", track=i, tracks=n, title=title))))
    if cancelled():
        raise AlbumRenderCancelled()
    folder = work_dir(job, project)
    folder.mkdir(parents=True, exist_ok=True)
    _prune(folder.parent, keep=folder)
    n_tracks = len(project.tracks)

    # 1. the gapless audio (also the source of the timing table every frame is computed from)
    wav, meta = folder / "audio.wav", folder / "audio.json"
    try:
        stored = json.loads(meta.read_text(encoding="utf-8")) if wav.is_file() else None
        timing, bits = AlbumTiming.from_dict(stored["timing"]), int(stored["bits"])
    except (OSError, ValueError, KeyError, TypeError):
        report(AlbumProgress("audio", tracks=n_tracks))
        res = album_audio.build_album_audio([tr.info for tr in project.tracks], wav, "wav", cancel=cancelled,
                                            progress=lambda i, n, f: report(AlbumProgress("audio", track=i, tracks=n, title=project.tracks[min(i, n - 1)].title)))
        timing, bits = res.timing, res.format.bits
        meta.write_text(json.dumps({"timing": timing.to_dict(), "bits": bits}), encoding="utf-8")
    project.timing = timing
    job = dataclasses.replace(job, album={**job.album, "timing": timing.to_dict()})
    if cancelled():
        raise AlbumRenderCancelled()

    # 1b. the emotional moments of every song (the audio of each is analysed here, once, not in every chunk's worker)
    job = dataclasses.replace(job, moments=album_moment_plans(
        project, job.transition_ms, lambda i, n, title: report(AlbumProgress("audio", track=i, tracks=n, title=title)), bridge=job.bridge_moments))
    _sync_moments_stamp(folder, moments_digest(job.moments))
    if cancelled():
        raise AlbumRenderCancelled()

    # 2. the chunks
    frames = frame_count(timing.total_samples, timing.rate, job.fps)
    n_chunks = chunk_count(frames, job)
    for stale in folder.glob("chunk_*.part.mkv"):
        stale.unlink(missing_ok=True)
    pending = [c for c in range(n_chunks) if not (folder / chunk_name(c)).is_file()]
    already = sum(chunk_range(c, frames, job)[1] - chunk_range(c, frames, job)[0] for c in range(n_chunks) if c not in pending)
    if pending:
        _render_chunks(job, project, folder, pending, frames, already, n_tracks, report, cancelled)

    # 3. concat (stream copy) + the one and only audio mux
    report(AlbumProgress("mux", frames, frames, tracks=n_tracks))
    lst = _concat_list(folder, [chunk_name(c) for c in range(n_chunks)])
    final = folder / f"album_part{CONTAINERS[job.container]}"
    final.unlink(missing_ok=True)
    r = subprocess.run(_mux_command(job, lst, wav, bits, final), capture_output=True, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(t("export.encodeFailed", error=r.stderr.decode(errors="replace").strip()))
    if cancelled():
        raise AlbumRenderCancelled()
    job.out_path.parent.mkdir(parents=True, exist_ok=True)
    if job.out_path.exists():  # never overwrite somebody else's file
        raise RuntimeError(t("export.writeFailed", name=job.out_path.name))
    shutil.move(str(final), str(job.out_path))
    shutil.rmtree(folder, ignore_errors=True)
    return job.out_path


def _render_chunks(job: AlbumJob, project: AlbumProject, folder: Path, pending: list[int], frames: int, already: int, n_tracks: int,
                   report: Callable[[AlbumProgress], None], cancelled: Callable[[], bool]):
    mpc = mp.get_context("spawn")
    todo, results, cancel = mpc.Queue(), mpc.Queue(), mpc.Event()
    for c in pending:
        todo.put(c)
    workers = max(1, min(job.workers, len(pending)))
    for _ in range(workers):
        todo.put(None)
    procs = [mpc.Process(target=worker_main, args=(job, folder, todo, results, cancel), daemon=True) for _ in range(workers)]
    progress_of: dict[int, int] = {}  # chunk -> frames rendered this session
    idle = 0
    t0 = time.perf_counter()
    last = 0.0
    timing = project.timing

    def state() -> AlbumProgress:
        got = sum(progress_of.values())
        elapsed = max(1e-6, time.perf_counter() - t0)
        fps = got / elapsed
        total_done = already + got
        furthest = max((chunk_range(c, frames, job)[0] + n for c, n in progress_of.items()), default=0)
        track = timing.track_at(min(furthest, frames - 1) * timing.rate // job.fps)
        return AlbumProgress("render", total_done, frames, fps, fps / job.fps, (frames - total_done) / fps if fps > 0 and got else None,
                             track, n_tracks, project.tracks[track].title)

    try:
        for p in procs:
            p.start()
        while idle < workers:
            if cancelled():
                raise AlbumRenderCancelled()
            try:
                msg = results.get(timeout=0.2)
            except queue_mod.Empty:
                if not any(p.is_alive() for p in procs):
                    try:  # a worker that died without a word: drain what it left
                        msg = results.get_nowait()
                    except queue_mod.Empty:
                        raise RuntimeError(t("export.renderDied")) from None
                else:
                    continue
            kind = msg[0]
            if kind == "frames":
                progress_of[msg[1]] = progress_of.get(msg[1], 0) + msg[2]
                now = time.perf_counter()
                if now - last > 0.25:
                    last = now
                    report(state())
            elif kind == "chunk":
                _, c = msg
                a, b = chunk_range(c, frames, job)
                progress_of[c] = b - a
            elif kind == "idle":
                idle += 1
            elif kind == "cancelled":
                raise AlbumRenderCancelled()
            elif kind == "error":
                print(msg[2])
                raise RuntimeError(t("export.renderFailed", message=msg[1]))
        report(state())
    except BaseException:
        cancel.set()
        raise
    finally:
        for p in procs:
            p.join(timeout=5 if cancel.is_set() else 30)
            if p.is_alive():
                p.terminate()
                p.join(timeout=5)
        for stale in folder.glob("chunk_*.part.mkv"):
            stale.unlink(missing_ok=True)  # finished chunks stay for the next run
