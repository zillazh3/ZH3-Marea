"""Album render: fixed chunk grid, determinism (serial = parallel = resumed), frame count, one audio mux, lossless audio as-is, cancel."""
import dataclasses
import hashlib
import threading
from pathlib import Path

import numpy as np
import pytest

from marea.album import audio as A
from marea.album import render as R
from marea.album.model import AlbumProject, AlbumTrack, album_from_dict, album_to_dict
from marea.album.timing import AlbumTiming
from marea.demo_cover import demo_cover
from marea.demo_song import exact_lyrics
from marea.project import ClipProject
from marea.render.gpu import make_context
from marea.sysutil import run_ffmpeg
from tests.test_album_audio import decode, noise, write_source

RATE, FPS, SIZE = 44100, 30, (144, 256)


def make_job(tmp, n_tracks=2, seconds=2.2, **kw) -> tuple[R.AlbumJob, list[np.ndarray]]:
    """A tiny real album: `n_tracks` flac files of `seconds` each, rendered at 144x256 / 30 fps in 1 s chunks (raster, x264)."""
    tracks, pcms = [], []
    folder = tmp / "Álbum [Tést]"
    folder.mkdir(exist_ok=True)
    for i in range(n_tracks):
        pcm = noise(round(seconds * RATE))
        pcms.append(pcm)
        info = A.probe_track(write_source(folder / f"{i + 1} Ñandú.flac", pcm))
        clip = ClipProject(exact_lyrics(), f"Song {i + 1}", "Artist", demo_cover(), audio_file=info.path)
        tracks.append(AlbumTrack(info, f"Song {i + 1}", "Artist", clip=clip))
    album = AlbumProject("Album", "Artist", tracks)
    defaults = dict(out_path=tmp / "out.mkv", size=SIZE, fps=FPS, encoder="cpu", container="mkv", transition_ms=1000.0, workers=1, chunk_s=1, prefer_gpu=False,
                    cache_root=tmp / "cache")
    return R.AlbumJob(album_to_dict(album), **{**defaults, **kw}), pcms


def video_frames(path: Path) -> list[str]:
    """md5 of every decoded frame (RGB24)."""
    w, h = SIZE
    r = run_ffmpeg(["-v", "error", "-i", str(path), "-map", "0:v:0", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], timeout=300)
    assert r.returncode == 0, r.stderr.decode()
    n = w * h * 3
    assert len(r.stdout) % n == 0
    return [hashlib.md5(r.stdout[i:i + n]).hexdigest() for i in range(0, len(r.stdout), n)]


# ---- the grid ----
def test_the_chunk_grid_covers_every_audio_sample_and_depends_only_on_the_job():
    assert R.frame_count(44100, 44100, 60) == 60 and R.frame_count(44101, 44100, 60) == 61  # never shorter than the audio
    job = R.AlbumJob({}, Path("x.mp4"), fps=60)  # 30 s chunks = 1800 frames
    assert R.chunk_count(1800, job) == 1 and R.chunk_count(1801, job) == 2
    assert R.chunk_range(1, 4000, job) == (1800, 3600) and R.chunk_range(2, 4000, job) == (3600, 4000)
    assert R.AlbumJob({}, Path("x.mp4"), fps=30).chunk_s == R.CHUNK_S  # the grid is in seconds: 900 frames at 30 fps
    with pytest.raises(ValueError):
        R.AlbumJob({}, Path("x.mp4"), container="avi")


def test_the_work_folder_changes_with_anything_that_changes_a_pixel_but_not_with_the_worker_count_or_container(tmp_path):
    job, _ = make_job(tmp_path)
    project = album_from_dict(job.album)
    key = R.job_key(job, project)
    assert R.job_key(dataclasses.replace(job, workers=3, container="mp4", out_path=tmp_path / "other.mp4"), project) == key
    for change in ({"size": (288, 512)}, {"fps": 60}, {"transition_ms": 500.0}, {"codec": "hevc"}, {"chunk_s": 2}):
        assert R.job_key(dataclasses.replace(job, **change), project) != key, change
    other = {**job.album, "title": "Another"}
    assert R.job_key(dataclasses.replace(job, album=other), project) != key


# ---- one chunk ----
def test_a_chunk_is_a_pure_function_of_the_album_and_its_index(tmp_path):
    job, _ = make_job(tmp_path)
    project = album_from_dict(job.album)
    project.timing = AlbumTiming(RATE, tuple(round(2.2 * RATE) for _ in project.tracks))
    ctx = make_context(False)
    h = lambda c: [hashlib.md5(f.tobytes()).hexdigest() for f in R.render_chunk_frames(project, job, c, ctx)]
    a1 = h(1)
    h(2)  # rendering another chunk in between changes nothing
    assert a1 == h(1) and len(a1) == FPS


def test_cancelling_a_chunk_leaves_no_file_behind(tmp_path):
    job, _ = make_job(tmp_path)
    project = album_from_dict(job.album)
    project.timing = AlbumTiming(RATE, tuple(round(2.2 * RATE) for _ in project.tracks))
    folder = tmp_path / "w"
    folder.mkdir()
    n = {"frames": 0}

    def cancel():
        n["frames"] += 1
        return n["frames"] > 5

    with pytest.raises(R.AlbumRenderCancelled):
        R.encode_chunk(project, job, 0, folder, make_context(False), cancel=cancel)
    assert list(folder.iterdir()) == []


# ---- the whole render ----
def test_an_encoder_failure_in_the_writer_thread_fails_the_chunk_and_leaves_no_file(tmp_path, monkeypatch):
    job, _ = make_job(tmp_path)
    folder = tmp_path / "work"
    folder.mkdir()

    def broken(self, frame):
        raise RuntimeError("encoder died")

    monkeypatch.setattr(R.FfmpegWriter, "write", broken)
    project = album_from_dict(job.album)
    project.timing = AlbumTiming(RATE, tuple(round(2.2 * RATE) for _ in project.tracks))
    with pytest.raises(RuntimeError, match="encoder died"):
        R.encode_chunk(project, job, 0, folder, make_context(False))
    assert not list(folder.glob("chunk_*"))


def test_serial_parallel_and_resumed_renders_give_the_same_frames_and_the_audio_is_the_albums_own(tmp_path):
    job, pcms = make_job(tmp_path)
    serial = R.render_album(job)
    frames = video_frames(serial)
    total_samples = sum(len(p) for p in pcms)
    assert len(frames) == R.frame_count(total_samples, RATE, FPS)  # 4.4 s -> 132 frames: the concat lost and doubled nothing
    # the mkv carries the album audio as FLAC: bit-identical to the sources, back to back
    assert np.array_equal(decode(serial), np.concatenate(pcms))
    assert not (tmp_path / "cache" / R.job_key(job, album_from_dict(job.album))).exists()  # a success cleans its work folder

    parallel = R.render_album(dataclasses.replace(job, workers=2, out_path=tmp_path / "parallel.mkv"))
    assert video_frames(parallel) == frames

    # cancel after the first finished chunks, then resume: the finished chunks are reused, the result is the same
    project = album_from_dict(job.album)
    folder = R.work_dir(job, project)
    done = threading.Event()
    first = {}

    def progress(p):
        if p.stage == "render" and p.done >= 2 * FPS and not first:
            first["chunks"] = {f.name: f.stat().st_mtime_ns for f in folder.glob("chunk_?????.mkv")}
            done.set()

    with pytest.raises(R.AlbumRenderCancelled):
        R.render_album(dataclasses.replace(job, out_path=tmp_path / "cut.mkv"), progress, cancelled=done.is_set)
    kept = {f.name: f.stat().st_mtime_ns for f in folder.glob("chunk_?????.mkv")}
    assert kept and not list(folder.glob("*.part*")) and not (tmp_path / "cut.mkv").exists()  # finished chunks stay, partial ones go
    resumed = R.render_album(dataclasses.replace(job, out_path=tmp_path / "resumed.mkv"))
    assert video_frames(resumed) == frames


def test_mp4_gets_one_aac_track_with_the_albums_duration_and_a_finished_file_is_never_overwritten(tmp_path):
    job, pcms = make_job(tmp_path, container="mp4", out_path=tmp_path / "album.mp4")
    out = R.render_album(job)
    r = run_ffmpeg(["-v", "error", "-i", str(out), "-map", "0:a", "-f", "s16le", "-ac", "2", "-ar", str(RATE), "-"], timeout=120)
    assert abs(len(r.stdout) // 4 - sum(len(p) for p in pcms)) <= 2048  # AAC pads to whole frames
    probe = run_ffmpeg(["-hide_banner", "-i", str(out)], timeout=30).stderr.decode()
    assert probe.count("Audio:") == 1 and probe.count("Video:") == 1 and "aac" in probe
    with pytest.raises(RuntimeError):
        R.render_album(job)  # the destination exists now


def test_a_broken_track_fails_the_job_without_a_partial_output(tmp_path):
    job, _ = make_job(tmp_path)
    Path(album_from_dict(job.album).tracks[0].info.path).write_bytes(b"not audio")
    with pytest.raises(Exception):
        R.render_album(job)
    assert not (tmp_path / "out.mkv").exists()


def test_a_chunk_seam_matches_a_continuous_run_to_within_a_hair(tmp_path):
    from marea.album.scene import AlbumScene
    job, _ = make_job(tmp_path)
    project = album_from_dict(job.album)
    project.timing = AlbumTiming(RATE, tuple(round(2.2 * RATE) for _ in project.tracks))
    ctx = make_context(False)
    chunk1 = list(R.render_chunk_frames(project, job, 1, ctx))  # frames 30..59, warmed up from scratch at frame 30
    scene = AlbumScene(project, SIZE, ctx=ctx, transition_ms=job.transition_ms)
    surface = ctx.make_surface(*SIZE)
    scene.engine.warmup(0.0, 1 / FPS, R.PREROLL_MS)
    try:
        for i in range(60):
            if i:
                scene.engine.advance(1 / FPS)
            scene.render(surface.getCanvas())
            if i >= 30:
                continuous = ctx.read_rgba(surface).astype(np.int16)
                diff = np.abs(continuous - chunk1[i - 30].astype(np.int16))
                assert diff.mean() < 0.5 and (diff > 24).mean() < 0.002, (i, diff.mean())  # Phase 0: <= 0.04 % of pixels differ
    finally:
        scene.close()


def test_old_work_folders_are_pruned_but_recent_ones_and_the_current_one_stay(tmp_path):
    import os
    import time
    root = tmp_path / "cache"
    old, recent, keep = (root / n for n in ("old", "recent", "keep"))
    for d in (old, recent, keep):
        d.mkdir(parents=True)
    ancient = time.time() - 30 * 86400
    for d in (old, keep):
        os.utime(d, (ancient, ancient))
    R._prune(root, keep=keep)
    assert not old.exists() and recent.exists() and keep.exists()


def test_a_cinematic_song_renders_the_same_serial_and_parallel(tmp_path):
    from marea.model.cinematic import CinematicConfig
    from marea.render.cinematic import probe_video
    clip = tmp_path / "memory.mp4"
    r = run_ffmpeg(["-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=30:duration=6", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(clip)], timeout=120)
    assert r.returncode == 0, r.stderr.decode()
    job, _ = make_job(tmp_path)
    project = album_from_dict(job.album)
    cfg = CinematicConfig(enabled=True)
    cfg.set_primary_video(probe_video(clip))
    cfg.add_interval(500.0, 3500.0, video_start_ms=0.0, video_end_ms=3000.0, fade_in_ms=400.0, fade_out_ms=400.0)  # inside song 1, across a chunk seam
    project.tracks[0].clip.cinematic = cfg
    job = dataclasses.replace(job, album=album_to_dict(project))
    serial = R.render_album(job)
    parallel = R.render_album(dataclasses.replace(job, workers=2, out_path=tmp_path / "parallel.mkv"))
    frames = video_frames(serial)
    assert video_frames(parallel) == frames
    (tmp_path / "plain").mkdir()
    plain, _ = make_job(tmp_path / "plain")
    assert frames != video_frames(R.render_album(plain)), "the memory never showed up"


def test_the_jobs_moment_plans_reach_the_chunks_scene(tmp_path):
    from marea.model.moments import Moment, MomentPlan
    job, _ = make_job(tmp_path)
    project = album_from_dict(job.album)
    project.timing = AlbumTiming(RATE, tuple(round(2.2 * RATE) for _ in project.tracks))
    peak = Moment(start_ms=0.0, end_ms=1500.0, pre_ms=300.0, attack_ms=300.0, release_ms=500.0, tier="peak", depth=1.0, rgb=(150, 160, 210), saturation=0.9)
    ctx = make_context(False)
    h = lambda j: [hashlib.md5(f.tobytes()).hexdigest() for f in R.render_chunk_frames(project, j, 0, ctx)]
    plain = h(job)
    shaped = h(dataclasses.replace(job, moments={0: MomentPlan([peak])}))
    assert plain != shaped and shaped == h(dataclasses.replace(job, moments={0: MomentPlan([peak])}))


def test_a_different_set_of_moment_plans_starts_the_chunks_afresh(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    chunk = folder / R.chunk_name(0)
    chunk.write_bytes(b"x")
    R._sync_moments_stamp(folder, "aaa")  # no stamp yet: chunks of unknown origin are not trusted
    assert not chunk.exists()
    chunk.write_bytes(b"x")
    R._sync_moments_stamp(folder, "aaa")  # the same plans: the finished chunks resume
    assert chunk.exists()
    R._sync_moments_stamp(folder, "bbb")  # other plans (a track decoded this time, new library rules): afresh
    assert not chunk.exists()
    from marea.model.moments import Moment, MomentPlan
    m = Moment(start_ms=0.0, end_ms=1000.0, pre_ms=100.0, attack_ms=100.0, release_ms=100.0, tier="peak", depth=1.0)
    assert R.moments_digest({0: MomentPlan([m]), 1: None}) == R.moments_digest({0: MomentPlan([m])}) != R.moments_digest({})
    assert R.moments_digest({0: MomentPlan([m])}) != R.moments_digest({0: MomentPlan([m], time_dilation=False)})  # the background timing is part of what a chunk was drawn with


def test_the_bridge_option_decides_the_plans_the_export_builds(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(R, "album_moment_plans", lambda album, transition_ms, progress=None, *, bridge=False: seen.append(bridge) or {})
    job, _ = make_job(tmp_path)
    R.render_album(job)
    R.render_album(dataclasses.replace(job, bridge_moments=True, out_path=tmp_path / "bridged.mkv"))
    assert seen == [False, True]


def test_a_moment_that_crosses_the_boundary_renders_the_same_in_every_chunk(tmp_path):
    from marea.model.moments import Moment, MomentPlan
    job, _ = make_job(tmp_path)
    project = album_from_dict(job.album)
    project.timing = AlbumTiming(RATE, tuple(round(2.2 * RATE) for _ in project.tracks))
    m = Moment(start_ms=1000.0, end_ms=2000.0, pre_ms=300.0, attack_ms=300.0, release_ms=600.0, tier="peak", depth=1.0, rgb=(150, 160, 210), saturation=0.9)
    plan = {0: MomentPlan([m])}  # fade_end 2600 ms: song 1 ends at 2200, its window (1000 ms) at 2700
    ctx = make_context(False)
    h = lambda j, c: [hashlib.md5(f.tobytes()).hexdigest() for f in R.render_chunk_frames(project, j, c, ctx)]
    with_moment, without = dataclasses.replace(job, moments=plan), job
    for c in (1, 2):  # chunk 1 holds the moment's attack, chunk 2 the crossfade it dissolves in
        assert h(with_moment, c) == h(with_moment, c)
        assert h(with_moment, c) != h(without, c), c
