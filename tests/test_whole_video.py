"""Cinematic "use the whole video as the background": one interval anchored at the clip start, normal speed, cut where the user says."""
import itertools
import json

import numpy as np
import pytest

from marea.engine.engine import Params
from marea.export.job import ExportJob, render_frames
from marea.model import cinematic as cine_model
from marea.model.cinematic import CinematicConfig, VideoResource, evaluate_at
from marea.project import demo_project
from marea.render.cinematic import probe_video
from marea.render.scene import Style
from tests.test_album_scene import SIZE as ALBUM_SIZE, make_album
from tests.test_cinematic import make_video, tri_segment_frames, until


def fake_res(duration_ms=20_000):
    return VideoResource("vid_1", "clip.mp4", duration_ms=duration_ms, width=320, height=180)


def whole_cfg(duration_ms=20_000, **kw) -> CinematicConfig:
    cfg = CinematicConfig(enabled=True, whole_video=True, **kw)
    cfg.set_primary_video(fake_res(duration_ms))
    return cfg


# ---- the pure resolution ----
def test_it_is_the_very_same_config_unless_the_option_is_on_and_a_video_is_loaded():
    cfg = whole_cfg()
    cfg.whole_video = False
    assert cfg.resolved(0.0, 30_000.0) is cfg
    assert CinematicConfig(enabled=True, whole_video=True).resolved(0.0, 30_000.0).intervals == []  # no video yet: nothing to play


def test_the_video_plays_from_the_clip_start_at_normal_speed_and_never_stretches():
    cfg = whole_cfg()
    end = cfg.usable_end_ms()
    out = cfg.resolved(60_000.0, 72_000.0)  # a 12 s clip from the middle of the song
    (iv,) = out.intervals
    assert (iv.start_ms, iv.end_ms, iv.video_start_ms, iv.video_end_ms) == (60_000.0, 72_000.0, 0.0, 12_000.0)
    assert iv.video_duration_ms == iv.duration_ms  # 1:1
    cfg.opening_trim_ms = 2_000.0
    (iv,) = cfg.resolved(0.0, 30_000.0).intervals  # a clip longer than the video: it plays to its usable end, no slower
    assert iv.video_start_ms == 2_000.0 and iv.video_end_ms == pytest.approx(end, abs=0.1) and iv.duration_ms == iv.video_duration_ms == pytest.approx(end - 2_000.0, abs=0.1)
    act = evaluate_at(cfg.resolved(60_000.0, 90_000.0), 65_000.0)
    assert len(act) == 1 and act[0].src_ms == pytest.approx(2_000.0 + 5_000.0)  # 5 s into the clip = 5 s into the video, after the trim


def test_the_end_cut_stops_the_video_and_the_cover_takes_over_after_it():
    cfg = whole_cfg(video_end_ms=15_000.0)
    (iv,) = cfg.resolved(0.0, 40_000.0).intervals
    assert iv.end_ms == 15_000.0 and iv.video_end_ms == 15_000.0  # the credits after 15 s are never shown
    out = cfg.resolved(0.0, 40_000.0)
    assert evaluate_at(out, 8_000.0) and evaluate_at(out, 30_000.0) == []  # no video after the cut: the cover background shows
    cfg.video_end_ms = 10 ** 9  # beyond the video: kept at its usable end
    assert cfg.whole_video_bounds()[1] == cfg.usable_end_ms()
    cfg.video_end_ms, cfg.opening_trim_ms = 500.0, 4_000.0  # before the trim: kept at least `MIN_INTERVAL_MS` long
    v0, v1 = cfg.whole_video_bounds()
    assert v0 == 4_000.0 and v1 - v0 >= cine_model.MIN_INTERVAL_MS


def test_resolving_never_touches_the_projects_own_config():
    cfg = whole_cfg()
    own = cfg.add_interval(1_000.0, 5_000.0)
    out = cfg.resolved(0.0, 20_000.0)
    assert out is not cfg and cfg.intervals == [own] and out.intervals[0].id == "whole"
    assert cfg.whole_video and cfg.moments is out.moments and cfg.resources is out.resources


def test_the_option_round_trips_and_old_projects_open_with_it_off():
    cfg = whole_cfg(video_end_ms=12_345.6)
    back = cine_model.from_dict(json.loads(json.dumps(cine_model.to_dict(cfg))))
    assert back.whole_video is True and back.video_end_ms == 12_345.6
    old = {k: v for k, v in cine_model.to_dict(cfg).items() if k not in ("whole_video", "video_end_ms")}
    assert (cine_model.from_dict(old).whole_video, cine_model.from_dict(old).video_end_ms) == (False, 0.0)
    cfg.set_primary_video(VideoResource("vid_2", "other.mp4", duration_ms=5_000))  # another video: the old cut does not fit it
    assert cfg.video_end_ms == 0.0


# ---- the pipeline: preview, export and the Album use the resolved config ----
def test_the_export_shows_the_video_from_the_clip_start_and_the_cover_after_the_cut(tmp_path):
    video = make_video(tmp_path / "tri.mp4", tri_segment_frames())  # 3 s: red, green, yellow
    cfg = CinematicConfig(enabled=True, whole_video=True)
    cfg.set_primary_video(probe_video(video, "vid_1"))
    cfg.video_end_ms = 2_000.0  # cut before the yellow part
    demo = demo_project()
    job = lambda c: ExportJob(demo.lyrics, bytes(demo.cover.encodeToData()), tmp_path / "o.mp4", 0.0, 6_000.0, size=(90, 160), fps=30, prefer_gpu=False,
                              params=Params(), style=Style(), cinematic=c)
    plain = CinematicConfig()
    with_video = {i: f for i, f in enumerate(itertools.islice(render_frames(job(cfg)), 160)) if i in (24, 150)}
    without = {i: f for i, f in enumerate(itertools.islice(render_frames(job(plain)), 160)) if i in (24, 150)}
    red = with_video[24][..., :3].astype(float).mean(axis=(0, 1))
    assert red[0] > red[1] + 20 and red[0] > red[2] + 20  # 0.8 s: the red part of the video, from the very start of the clip
    assert np.abs(with_video[24].astype(int) - without[24].astype(int)).mean() > 10
    assert np.abs(with_video[150].astype(int) - without[150].astype(int)).mean() < 2.5  # 5 s: past the cut, only the cover is left


def test_the_preview_anchors_the_video_at_its_clip_range(qapp):
    from marea.ui.preview import PreviewWidget
    demo = demo_project()
    demo.cinematic = whole_cfg()
    pw = PreviewWidget(prefer_gpu=False, async_video=False)
    try:
        pw.set_project(demo, Style(), Params(), (30_000.0, 45_000.0))
        assert pw._cinematic_cfg().intervals[0].start_ms == 30_000.0
        pw.set_range((10_000.0, 18_000.0))
        assert pw.scene.cinematic_bg.config.intervals[0].start_ms == 10_000.0 and pw.scene.cinematic_bg.config.intervals[0].end_ms == 18_000.0
    finally:
        pw.shutdown()


def test_an_album_song_plays_its_whole_video_from_its_own_start(tmp_path):
    from marea.album.scene import AlbumScene
    video = make_video(tmp_path / "tri.mp4", tri_segment_frames())
    cfg = CinematicConfig(enabled=True, whole_video=True)
    cfg.set_primary_video(probe_video(video, "vid_1"))
    sc = AlbumScene(make_album([10_000, 10_000], cinematic={0: cfg}), ALBUM_SIZE, transition_ms=2000)
    (iv,) = sc._scene(0).cinematic_bg.config.intervals
    assert iv.id == "whole" and iv.start_ms == 0.0 and iv.end_ms <= 10_000.0 and iv.video_start_ms == 0.0


# ---- the editor ----
def test_the_checkbox_switches_the_mode_and_the_end_row_cuts_the_video(make_window, qapp, tmp_path):
    w = make_window()
    w.show()
    w.load_demo()
    qapp.processEvents()
    e = w.editor
    e.import_video(make_video(tmp_path / "tri.mp4", tri_segment_frames()))
    assert until(lambda: not e._video_busy and e.project.cinematic.primary_video is not None)
    cfg = e.project.cinematic
    assert e.cb_whole.isEnabled() and not cfg.whole_video and not e.sp_whole_end.isEnabled()
    e.cb_whole.setChecked(True)
    assert cfg.whole_video and not cfg.auto_opening_trim and cfg.opening_trim_ms == 0.0  # from the first frame, not aligned to end with the song
    assert e.sp_whole_end.isEnabled() and not e.iv_list.isEnabled() and not e.btn_add_iv.isEnabled() and e.lb_whole_info.text()
    e.sp_whole_end.setValue(2.0)
    assert cfg.video_end_ms == 2000.0 and cfg.whole_video_bounds()[1] == 2000.0
    e.btn_whole_end_auto.click()
    assert cfg.video_end_ms == 0.0 and e.sp_whole_end.value() == 0.0
    e.cb_whole.setChecked(False)
    assert not cfg.whole_video and cfg.auto_opening_trim and e.iv_list.isEnabled() and not e.sp_whole_end.isEnabled()
