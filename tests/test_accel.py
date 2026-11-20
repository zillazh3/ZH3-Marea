"""«Hardware acceleration» (Auto / GPU / CPU) and the preview's Eco mode: the setting reaches the jobs, the context and the preview."""
import pytest

from marea import accel
from marea.export import ffmpeg
from marea.render import gpu as gpu_mod
from marea.ui.preview import PreviewWidget
from marea.ui.screens import SettingsBody


class Fake:
    def __init__(self, **values):
        self.values = values

    def value(self, key, default=None):
        return self.values.get(key, default)


@pytest.fixture
def win(make_window, qapp, monkeypatch):
    monkeypatch.setattr(accel, "eco", False)  # module state: restored after the test
    monkeypatch.setattr(accel, "current", "auto")
    w = make_window()
    w.show()
    w.load_demo()
    qapp.processEvents()
    return w


def test_mode_helpers():
    assert accel.mode(Fake()) == "auto" and accel.mode(Fake(**{"render/accel": "nonsense"})) == "auto"
    assert [accel.mode(Fake(**{"render/accel": m})) for m in accel.MODES] == ["auto", "gpu", "cpu"]
    assert (accel.prefer_gpu("auto"), accel.prefer_gpu("gpu"), accel.prefer_gpu("cpu")) == (True, True, False)
    assert (accel.require_gpu("auto"), accel.require_gpu("gpu"), accel.require_gpu("cpu")) == (False, True, False)
    assert accel.backend("cpu", "nvenc") == "cpu" and accel.backend("auto", "nvenc") == "nvenc" and accel.backend("gpu", "auto") == "auto"


def test_make_context_falls_back_unless_the_gpu_is_required(monkeypatch):
    def no_gl():
        raise RuntimeError("no OpenGL")

    monkeypatch.setattr(gpu_mod, "GpuContext", no_gl)
    assert gpu_mod.make_context(True).gpu is False  # Auto: the CPU raster, never a crash
    assert gpu_mod.make_context(False).gpu is False
    with pytest.raises(RuntimeError, match="no OpenGL"):  # GPU: the user asked for it, so say it is missing
        gpu_mod.make_context(True, require=True)


def test_editor_job_follows_the_setting(win):
    e = win.editor
    for mode, prefer, require, encoder in (("auto", True, False, ffmpeg.default_encoder()), ("gpu", True, True, ffmpeg.default_encoder()),
                                           ("cpu", False, False, "cpu")):
        e.settings.setValue("render/accel", mode)
        job = e.build_job()
        assert (job.prefer_gpu, job.require_gpu, job.encoder) == (prefer, require, encoder), mode


def test_settings_rows_persist_and_eco_is_live(win):
    body = win.page_settings.findChild(SettingsBody)
    assert body.accel.currentData() == "auto" and body.preview_quality.currentData() == "normal"
    body.accel.setCurrentIndex(body.accel.findData("cpu"))
    assert win.settings.value("render/accel") == "cpu"
    body.preview_quality.setCurrentIndex(body.preview_quality.findData("eco"))
    assert win.settings.value("preview/quality") == "eco" and accel.eco is True
    body.preview_quality.setCurrentIndex(body.preview_quality.findData("normal"))
    assert accel.eco is False


def test_eco_draws_every_other_step_only_while_playing(qapp, monkeypatch):
    monkeypatch.setattr(accel, "eco", True)
    w = PreviewWidget(prefer_gpu=False, async_video=False)
    drawn = []
    monkeypatch.setattr(w, "_render", lambda: drawn.append(1))
    w.playing = True
    for _ in range(6):
        w._draw()
    assert len(drawn) == 3  # 30 fps out of 60 Hz steps
    drawn.clear()
    w.playing = False  # paused / scrubbing: every step is drawn
    for _ in range(6):
        w._draw()
    assert len(drawn) == 6
    drawn.clear()
    monkeypatch.setattr(accel, "eco", False)
    w.playing = True
    for _ in range(6):
        w._draw()
    assert len(drawn) == 6
    w.shutdown()


def test_preview_context_follows_the_setting(win):
    pv = win.editor.preview
    before = pv.ctx
    body = win.page_settings.findChild(SettingsBody)
    body.accel.setCurrentIndex(body.accel.findData("cpu"))
    assert accel.current == "cpu"
    pv.rebuild()
    assert pv._accel_mode == "cpu" and pv.ctx is not before and pv.ctx.gpu is False
