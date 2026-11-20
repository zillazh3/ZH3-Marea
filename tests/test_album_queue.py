"""Album video in the export queue: routed to its own runner, stage text, the Album page's export dialog, and a real run through AlbumRunner."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QDialog, QFileDialog

from marea.album.render import AlbumJob, AlbumProgress
from marea.album.runner import AlbumRunner
from marea.export import history
from marea.export.queue import CANCELLED, DONE, RENDER, ExportQueue, QueueItem
from marea.ui.album import AlbumPage
from marea.ui.album import page as page_mod
from marea.ui.album.video_dialog import AlbumVideoDialog
from tests.test_album_render import make_job
from tests.test_queue import COVER, FakeRunner, item, until


@pytest.fixture
def q(qapp, monkeypatch):
    monkeypatch.setattr(history, "make_thumbnail", lambda video: None)
    monkeypatch.setattr(history, "add", lambda entry, path=None: [entry])
    return ExportQueue(services=None, runner_factory=FakeRunner, album_runner_factory=FakeRunner)


def album_item(tmp_path):
    job, _ = make_job(tmp_path)
    return QueueItem("Album", "Artist", COVER, job)


def test_an_album_job_goes_to_the_album_runner_and_plain_clips_keep_the_old_one(q, tmp_path):
    clip, album = item(tmp_path), album_item(tmp_path)
    q.add(album)
    assert q._album_runner.started == [album.job] and q._runner.started == []
    q.cancel(album)
    assert q._album_runner.cancels == 1 and q._runner.cancels == 0
    q._album_runner.cancelled.emit()
    assert album.state == CANCELLED
    q.add(clip)
    assert q._runner.started == [clip.job] and q._album_runner.started == [album.job]


def test_the_stage_names_the_song_and_the_speed_and_an_unknown_eta_stays_unknown(q, tmp_path):
    it = album_item(tmp_path)
    q.add(it)
    q._album_runner.progress.emit(10, 100, -1.0)
    assert it.state == RENDER and it.progress == pytest.approx(0.1) and it.eta is None
    q._on_render_detail(AlbumProgress("render", 10, 100, 98.4, 1.64, 5.0, 2, 10, "Song 3"))
    assert "3/10" in it.stage and "98" in it.stage and "1.6" in it.stage
    q._on_render_detail(AlbumProgress("mux", 100, 100, tracks=10))
    q._album_runner.progress.emit(50, 100, 12.0)
    assert it.eta == 12.0
    q._album_runner.finished.emit(str(it.job.out_path))
    assert it.state == DONE


class FakeQueue:
    def __init__(self):
        self.items = []

    def add(self, it):
        self.items.append(it)


def test_the_page_queues_the_album_video_with_the_chosen_options(qapp, tmp_path, monkeypatch):
    from tests.test_album_ui import FakeServices, add, song, until as ui_until
    toasts, queue = [], FakeQueue()
    page = AlbumPage(FakeServices(), QSettings(str(tmp_path / "a.ini"), QSettings.IniFormat), lambda text, kind="info", action=None: toasts.append((kind, text)),
                     lambda t: None, queue=queue, prefer_gpu=False)
    env = SimpleNamespace(page=page, tmp=tmp_path, services=page.services)
    add(env, song(tmp_path, "1.flac", "Uno"), song(tmp_path, "2.flac", "Dos"))
    out = tmp_path / "Álbum [ZH3 Marea].mkv"
    monkeypatch.setattr(AlbumVideoDialog, "exec", lambda self: (self.container.setCurrentIndex(1), self.transition.setValue(3.5),
                                                                self.workers.setValue(3), self.accept(), QDialog.Accepted)[-1])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    monkeypatch.setattr(page_mod.ffmpeg, "resolve_encoder", lambda backend, codec: ("cpu", "h264"))
    page.settings.setValue("export/preset", "wide")
    page.export_video()
    assert ui_until(lambda: queue.items)
    job = queue.items[0].job
    assert isinstance(job, AlbumJob) and job.out_path == out and (job.container, job.transition_ms, job.workers) == ("mkv", 3500.0, 3)
    assert (job.size, job.encoder, job.codec) == ((1920, 1080), "cpu", "h264")
    assert [t["title"] for t in job.album["tracks"]] == ["Uno", "Dos"] and queue.items[0].title == page.album.title
    assert page.settings.value("album/container") == "mkv" and toasts[-1][0] == "ok"  # options are remembered


def test_the_runner_renders_a_real_album_through_qt_signals(qapp, tmp_path):
    job, _ = make_job(tmp_path, workers=2)
    runner, seen = AlbumRunner(), {"detail": [], "progress": [], "done": [], "failed": []}
    runner.detail.connect(seen["detail"].append)
    runner.progress.connect(lambda d, n, e: seen["progress"].append((d, n, e)))
    runner.finished.connect(seen["done"].append)
    runner.failed.connect(lambda m, d: seen["failed"].append(m))
    runner.start(job)
    assert runner.running
    assert until(lambda: seen["done"] or seen["failed"], 120000), seen
    assert seen["done"] == [str(job.out_path)] and job.out_path.is_file() and not runner.running
    assert {p.stage for p in seen["detail"]} >= {"audio", "render", "mux"} and seen["progress"][-1][0] == seen["progress"][-1][1]


def test_cancelling_the_runner_reports_cancelled_and_leaves_no_output(qapp, tmp_path):
    job, _ = make_job(tmp_path, workers=1)
    runner, seen = AlbumRunner(), []
    runner.cancelled.connect(lambda: seen.append("cancelled"))
    runner.finished.connect(lambda p: seen.append("done"))
    runner.detail.connect(lambda p: p.stage == "render" and runner.cancel())
    runner.start(job)
    assert until(lambda: seen, 120000) and seen == ["cancelled"] and not job.out_path.exists()


def test_the_albums_reduced_motion_option_reaches_the_job_and_is_remembered(qapp, tmp_path, monkeypatch):
    from tests.test_album_ui import FakeServices, add, song, until as ui_until
    from marea.ui.album.video_dialog import reduce_motion_setting
    queue = FakeQueue()
    page = AlbumPage(FakeServices(), QSettings(str(tmp_path / "a.ini"), QSettings.IniFormat), lambda text, kind="info", action=None: None,
                     lambda t: None, queue=queue, prefer_gpu=False)
    env = SimpleNamespace(page=page, tmp=tmp_path, services=page.services)
    add(env, song(tmp_path, "1.flac", "Uno"), song(tmp_path, "2.flac", "Dos"))
    monkeypatch.setattr(page_mod, "system_reduces_motion", lambda: False, raising=False)
    monkeypatch.setattr("marea.ui.editor.page.system_reduces_motion", lambda: False)
    monkeypatch.setattr(AlbumVideoDialog, "exec", lambda self: (self.reduce_motion.setChecked(True), self.accept(), QDialog.Accepted)[-1])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / "out.mkv"), ""))
    monkeypatch.setattr(page_mod.ffmpeg, "resolve_encoder", lambda backend, codec: ("cpu", "h264"))
    assert reduce_motion_setting(page.settings) is False  # seeded from the system (off here)
    page.export_video()
    assert ui_until(lambda: queue.items)
    assert queue.items[0].job.params.reduce is True
    assert reduce_motion_setting(page.settings) is True  # remembered: the preview reads the same value


def test_the_bridge_moments_option_is_off_by_default_reaches_the_job_and_is_remembered(qapp, tmp_path, monkeypatch):
    from tests.test_album_ui import FakeServices, add, song, until as ui_until
    from marea.ui.album.video_dialog import bridge_moments_setting
    queue = FakeQueue()
    page = AlbumPage(FakeServices(), QSettings(str(tmp_path / "b.ini"), QSettings.IniFormat), lambda text, kind="info", action=None: None,
                     lambda t: None, queue=queue, prefer_gpu=False)
    env = SimpleNamespace(page=page, tmp=tmp_path, services=page.services)
    add(env, song(tmp_path, "1.flac", "Uno"), song(tmp_path, "2.flac", "Dos"))
    monkeypatch.setattr(AlbumVideoDialog, "exec", lambda self: (self.bridge_moments.setChecked(True), self.accept(), QDialog.Accepted)[-1])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / "out.mkv"), ""))
    monkeypatch.setattr(page_mod.ffmpeg, "resolve_encoder", lambda backend, codec: ("cpu", "h264"))
    assert bridge_moments_setting(page.settings) is False
    page.export_video()
    assert ui_until(lambda: queue.items)
    assert queue.items[0].job.bridge_moments is True
    assert bridge_moments_setting(page.settings) is True  # remembered: the preview reads the same value
