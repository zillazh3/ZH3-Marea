"""Panel de Ajustes del TTML Studio (entorno y modelos) y sus precondiciones. El worker es simulado; lo real está en test_lab_real.py."""
from pathlib import Path

import threading

import pytest
from PySide6.QtCore import QObject, QPoint, QSettings, Qt, Signal
from PySide6.QtTest import QTest

from marea.lab import env
from marea.ui import lab
from marea.ui.ttml_studio.prereq import prerequisites

ROOT = Path(__file__).resolve().parents[1]


class FakeRunner(QObject):
    stage = Signal(str)
    done = Signal(str, dict)
    failed = Signal(str, str)
    cancelled = Signal()

    def __init__(self):
        super().__init__()
        self.calls, self.busy = [], False

    def ask(self, cmd, **params):
        self.calls.append((cmd, params))
        self.busy = True

    def cancel(self):
        self.calls.append(("cancel", {}))

    def close(self):
        pass

    def deliver(self, cmd, data):
        self.busy = False
        self.done.emit(cmd, data)




def fake_installed(root, req_dir=env.REQ_DIR):
    """What a complete environment looks like on disk."""
    env.env_python(root).parent.mkdir(parents=True, exist_ok=True)
    env.env_python(root).write_bytes(b"")
    (root / "bin").mkdir(exist_ok=True)
    (root / "bin" / "uv.exe").write_bytes(b"")
    for name in env._PACKAGES:
        (root / "env" / "Lib" / "site-packages" / name).mkdir(parents=True, exist_ok=True)
    (root / "ready.json").write_text('{"requirements": "%s"}' % env.requirements_hash(req_dir))


# ---------------- precondiciones ----------------

def test_prerequisites_name_exactly_what_is_missing(tmp_path):
    root, audio = tmp_path / "lab", tmp_path / "a.wav"
    assert "audio" in prerequisites(root, lang="es", separate=False, audio=None)
    audio.write_bytes(b"x")
    assert "instalar el entorno" in prerequisites(root, lang="es", separate=False, audio=audio)
    fake_installed(root)
    assert "idioma" in prerequisites(root, lang="", separate=False, audio=audio)
    assert "alineación (es)" in prerequisites(root, lang="es", separate=False, audio=audio)
    snap = root / "hf" / "hub" / "models--jonatasgrosman--wav2vec2-large-xlsr-53-spanish" / "snapshots" / "x"
    snap.mkdir(parents=True)
    (snap / "pytorch_model.bin").write_bytes(b"1")
    assert prerequisites(root, lang="es", separate=False, audio=audio) is None
    assert "separación de voz" in prerequisites(root, lang="es", separate=True, audio=audio)
    assert "transcripción" in prerequisites(root, lang="", separate=False, audio=audio, asr=True)


# ---------------- Ajustes ----------------

@pytest.fixture
def panel(qapp, tmp_path):
    settings = QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat)
    settings.setValue(lab.LAB_DIR_KEY, str(tmp_path / "lab"))
    notes = []
    p = lab.LabSettingsPanel(settings, lambda text, kind="info", action=None: notes.append((text, kind)))
    p.confirm = lambda text: True
    yield p, notes, tmp_path / "lab"
    p.deleteLater()


def test_settings_panel_states_follow_what_is_on_disk(panel):
    p, _, root = panel
    assert p.btn_install.isEnabled() and not p.btn_uninstall.isEnabled() and "sin instalar" in p.status.text()
    assert all(not btn.isEnabled() for _, btn in p.rows.values())  # sin entorno no se puede descargar nada
    fake_installed(root)
    p.refresh()
    assert not p.btn_install.isEnabled() and p.btn_uninstall.isEnabled() and "instalado" in p.status.text()
    assert all(btn.isEnabled() and state.text() == "Pendiente" for state, btn in p.rows.values())


def test_install_asks_first_and_runs_in_the_background_reporting_real_lines(panel, monkeypatch):
    p, notes, root = panel
    p.confirm = lambda text: False
    ran = []
    monkeypatch.setattr(lab, "run_async", lambda fn, ok, err: ran.append(fn))
    p.install()
    assert ran == []  # sin confirmación no se descarga nada
    p.confirm = lambda text: True

    def fake_install(root_, progress, cancel):
        progress("torch", "Downloading torch (2.6GiB)")
        fake_installed(root_)

    monkeypatch.setattr(env, "install", fake_install)
    monkeypatch.setattr(lab, "run_async", lambda fn, ok, err: ok(fn()))
    p.install()
    assert ("Entorno instalado.", "ok") in notes and not p.btn_install.isEnabled() and not p.btn_cancel.isVisibleTo(p)
    assert isinstance(p._cancel, (threading.Event, type(None)))


def test_cancelling_an_install_is_reported_as_cancelled_not_as_an_error(panel, monkeypatch):
    p, notes, _ = panel

    def fake_install(root_, progress, cancel):
        raise env.InstallCancelled()

    monkeypatch.setattr(env, "install", fake_install)
    monkeypatch.setattr(lab, "run_async", lambda fn, ok, err: _call(fn, ok, err))
    p.install()
    assert notes[-1] == ("Cancelado.", "info")


def _call(fn, ok, err):
    try:
        ok(fn())
    except Exception as e:
        err(e)


def test_uninstall_removes_the_whole_lab_folder_after_asking(panel):
    p, notes, root = panel
    (root / "env").mkdir(parents=True)
    (root / "env" / "x.bin").write_bytes(b"1")
    p.confirm = lambda text: False
    p.uninstall()
    assert root.exists()
    p.confirm = lambda text: True
    p.uninstall()
    assert not root.exists() and notes[-1][1] == "ok"


def test_a_deleted_folder_is_offered_for_install_again(panel):
    p, _, root = panel
    fake_installed(root)
    p.refresh()
    assert not p.btn_install.isEnabled() and p.btn_repair.isVisibleTo(p)
    (root / "env" / "Lib" / "site-packages" / "torch").rmdir()  # part of the folder was removed by hand
    p.show()  # coming back to the page looks at the disk again
    assert p.btn_install.isEnabled() and "sin instalar" in p.status.text()
    p.hide()


def test_a_failed_install_stays_on_screen_and_can_be_retried_or_started_over(panel, monkeypatch):
    p, _, root = panel
    attempts = []

    def fake_install(root_, progress, cancel):
        attempts.append("install")
        progress("torch", "Downloading torch")
        if len(attempts) == 1:
            raise env.InstallError("sin internet")
        fake_installed(root_)

    monkeypatch.setattr(env, "install", fake_install)
    monkeypatch.setattr(env, "clean", lambda root_: attempts.append("clean"))
    monkeypatch.setattr(lab, "run_async", _call)
    p.install()
    assert p.error.text() == "sin internet" and p.error.isVisibleTo(p)
    assert p.btn_install.isEnabled() and p.btn_install.text() == "Reintentar" and p.btn_repair.isVisibleTo(p)
    p.repair()
    assert attempts == ["install", "clean", "install"]
    assert not p.error.isVisibleTo(p) and not p.btn_install.isEnabled()


def test_downloads_queue_up_and_keep_going_while_the_page_is_hidden(panel, monkeypatch):
    p, _, root = panel
    fake_installed(root)
    runners, jobs = [], []
    monkeypatch.setattr(lab, "Runner", lambda root_, **kwargs: (runners.append(FakeRunner()), runners[-1])[1])
    p.jobs_changed.connect(jobs.append)
    p.refresh()
    es, en = [ident for _name, _kind, ident, *_ in lab.COMPONENTS[:2]]
    p.show()
    p.rows[es][1].click()
    assert p.rows[en][1].isEnabled() and p.bar.isVisibleTo(p)
    p.rows[en][1].click()
    assert p.rows[en][0].text() == "En cola" and jobs[-1] == 2 and len(runners) == 1
    p.hide()  # the person goes to another page
    runners[0].deliver("fetch_model", {})
    assert [r.calls for r in runners] == [[("fetch_model", {"lang": "es"})], [("fetch_model", {"lang": "en"})]]
    runners[1].deliver("fetch_model", {})
    assert jobs[-1] == 0 and not p.busy


def test_a_worker_that_dies_while_loading_fails_instead_of_restarting_forever(qapp, tmp_path, monkeypatch):
    runner = lab.Runner(tmp_path, online=True)
    starts, failures = [], []
    monkeypatch.setattr(runner, "_ensure_started", lambda: starts.append(1))
    runner.failed.connect(lambda cmd, message: failures.append(cmd))
    runner.ask("fetch_asr")
    runner.client.exited.emit(1)
    assert failures == ["fetch_asr"] and len(starts) == 1 and not runner.busy
