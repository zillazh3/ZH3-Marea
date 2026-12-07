"""Settings panel for installing the lab environment and downloading models."""
import shutil
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QProgressBar, QVBoxLayout, QWidget

from marea.async_util import run_async
from marea.lab import env
from marea.ui import lang, theme
from marea.ui.lab._pkg import pkg_attr
from marea.ui.lab.runner import Runner
from marea.ui.widgets import make_button

LAB_DIR_KEY = "experimental/lab_dir"

COMPONENTS = [  # first field: i18n key of the component name
    ("lab.component.alignEs", "hf", "jonatasgrosman/wav2vec2-large-xlsr-53-spanish", "fetch_model", {"lang": "es"}, "1.2 GB"),
    ("lab.component.alignEn", "hf", "facebook/wav2vec2-base-960h", "fetch_model", {"lang": "en"}, "0.4 GB"),
    ("lab.component.asr", "hf", "mobiuslabsgmbh/faster-whisper-large-v3-turbo", "fetch_asr", {}, "1.6 GB"),
    ("lab.component.separation", "sep", env.SEPARATION_MODEL, "fetch_separator", {}, "0.6 GB"),
    ("lab.component.karaoke", "sep", env.KARAOKE_MODEL, "fetch_separator", {"model": env.KARAOKE_MODEL}, "0.9 GB"),
]

ENV_STAGES = {  # progress stage id -> i18n key (other stage ids are shown as they come)
    "paquetes": "lab.envStage.packages",
    "verificación": "lab.envStage.verification",
    "separación": "lab.envStage.separation",
}

# uv reports no percentages, so the bar estimates from the disk space each step consumes: stage id -> (start %, span %, bytes)
ENV_PHASES = {
    "uv": (0, 2, 30e6),
    "python": (2, 4, 130e6),
    "torch": (6, 64, 4.5e9),
    "paquetes": (70, 25, 700e6),
    "verificación": (95, 4, 1),
    "separación": (0, 99, 300e6),
}


class _Bridge(QObject):
    """Para llevar texto desde un hilo de trabajo al hilo de la UI."""
    line = Signal(str, str)  # stage id, uv's own line


class LabSettingsPanel(QWidget):
    """Instalar/desinstalar el entorno pesado y descargar modelos. Jobs keep running while the person is on other pages."""

    jobs_changed = Signal(int)  # running plus waiting, for the sidebar badge

    def __init__(self, settings, notify, parent=None):
        super().__init__(parent)
        self.settings, self.notify = settings, notify
        self.confirm = lambda text: QMessageBox.question(self, "ZH3 Marea", text) == QMessageBox.Yes
        self._cancel = None
        self._runner = None
        self._active = None  # "env" or the id of the model being downloaded
        self._queue: list[tuple] = []  # downloads waiting their turn
        self._broken: set[str] = set()  # what failed last time: its button offers a retry
        self._error = ""
        self._phase = (0, 99, 1.0, 0)
        self._stage, self._line = None, ""
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(500)
        self._tick_timer.timeout.connect(self._tick)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(theme.SPACE[2])
        self.status = QLabel()
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        self.progress = QLabel()
        self.progress.setObjectName("Caption")
        self.progress.setWordWrap(True)
        row = QHBoxLayout()
        self.btn_install = make_button("", "Primary", self.install)
        lang.bind(self.btn_install, "lab.settings.install")
        self.btn_repair = make_button("", "Ghost", self.repair)
        lang.bind(self.btn_repair, "lab.settings.repair")
        self.btn_uninstall = make_button("", "Ghost", self.uninstall)
        lang.bind(self.btn_uninstall, "lab.settings.uninstall")
        self.btn_cancel = make_button("", "Ghost", self.cancel)
        lang.bind(self.btn_cancel, "lab.common.cancel")
        for b in (self.btn_install, self.btn_repair, self.btn_uninstall, self.btn_cancel):
            row.addWidget(b)
        row.addStretch()
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)  # the theme's bar is too thin for text: the percentage goes in the line below
        lang.bind(self.bar, "lab.settings.progressName", "setAccessibleName")
        self.error = QLabel()
        self.error.setObjectName("Muted")
        self.error.setWordWrap(True)
        lay.addWidget(self.status)
        lay.addLayout(row)
        lay.addWidget(self.bar)
        lay.addWidget(self.progress)
        lay.addWidget(self.error)
        note = QLabel()
        lang.bind(note, "lab.settings.modelNote", folder=self.root / "separator-models")
        note.setObjectName("Caption")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.rows = {}
        for name, kind, ident, cmd, params, size in COMPONENTS:
            r = QHBoxLayout()
            label = QLabel()
            lang.bind_fn(label, "setText", lambda label=label, name=name, size=size: label.setText(lang.t("lab.settings.componentLabel", name=lang.t(name), size=size)))
            label.setObjectName("Body")
            state = QLabel()
            state.setObjectName("Caption")
            btn = make_button("", "Ghost", lambda _=False, c=(kind, ident, cmd, params, name): self.download(*c))
            lang.bind(btn, "lab.settings.download")
            r.addWidget(label, 1)
            r.addWidget(state)
            r.addWidget(btn)
            lay.addLayout(r)
            self.rows[ident] = (state, btn)
        self.refresh()

    @property
    def root(self) -> Path:
        return env.lab_root(self.settings)

    @property
    def busy(self) -> bool:
        return self._cancel is not None or (self._runner is not None and self._runner.busy)

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()  # the folder may have been deleted or changed since the last look

    def refresh(self):
        root, busy = self.root, self.busy
        installed = env.is_installed(root)
        lang.bind(self.status, "lab.settings.envInstalled" if installed else "lab.settings.envMissing")
        self.btn_install.setEnabled(not installed and not busy)
        lang.bind(self.btn_install, "lab.settings.retry" if "env" in self._broken else "lab.settings.install")
        self.btn_repair.setVisible(not busy and (installed or "env" in self._broken))
        self.btn_uninstall.setEnabled(root.exists() and not busy)
        self.btn_cancel.setVisible(busy)
        self.bar.setVisible(busy)
        (self._tick_timer.start if busy else self._tick_timer.stop)()
        self.progress.setVisible(busy)
        self.error.setText(self._error)
        self.error.setVisible(bool(self._error) and not busy)
        queued = {job[1] for job in self._queue}
        for _name, kind, ident, _cmd, _params, _size in COMPONENTS:
            state, btn = self.rows[ident]
            ready = env.hf_model_ready(root, ident) if kind == "hf" else env.separator_model_ready(root, ident) and env.separation_installed(root)
            key = ("ready" if ready else "active" if ident == self._active else "queued" if ident in queued
                   else "failed" if ident in self._broken else "pending")
            lang.bind(state, f"lab.settings.{key}")
            lang.bind(btn, "lab.settings.retry" if key == "failed" else "lab.settings.download")
            btn.setEnabled((installed or self._active == "env") and key in ("pending", "failed"))
        self.jobs_changed.emit(len(queued | ({self._active} if busy and self._active else set())))

    # ---- progress ----
    def _free(self) -> int:
        root = self.root
        try:
            return shutil.disk_usage(next(p for p in (root, *root.parents) if p.exists())).free
        except (OSError, StopIteration):
            return 0

    def _plan(self, start: int, width: int, size: float):
        self._phase = (start, width, size, self._free())
        self.bar.setValue(max(start, self.bar.value()))

    def _tick(self):
        start, width, size, free = self._phase
        share = min(1.0, max(0, free - self._free()) / size)
        self.bar.setValue(max(self.bar.value(), int(start + width * share)))
        self._show_line()

    def _show_line(self, text: str | None = None):
        if text is not None:
            self._line = text
        self.progress.setText(f"{self.bar.value()} % · {self._line}")

    def _begin(self, ident: str, text: str):
        self._active, self._stage, self._error = ident, None, ""
        self._broken.discard(ident)
        self.bar.setValue(0)
        self._show_line(text)

    # ---- environment ----
    def _run_env_step(self, fn, on_done):
        self._cancel = threading.Event()
        bridge = _Bridge()
        bridge.line.connect(self._env_line)
        self._bridge = bridge
        cancel, root = self._cancel, self.root
        pkg_attr("run_async", run_async)(lambda: fn(root, bridge.line.emit, cancel), on_done, self._failed)
        self.refresh()

    def _env_line(self, stage: str, text: str):
        if stage != self._stage:
            self._stage = stage
            self._plan(*ENV_PHASES.get(stage, (self.bar.value(), 0, 1)))
        self._show_line(f"{lang.t(ENV_STAGES[stage]) if stage in ENV_STAGES else stage}: {text}")

    def install(self):
        if self.busy or not self.confirm(lang.t("lab.settings.installConfirm")):
            return
        self._begin("env", lang.t("lab.settings.preparing"))
        self._run_env_step(env.install, lambda _: self._finished(lang.t("lab.settings.envInstalledOk"), "ok"))

    def repair(self):
        """Start the environment over (a damaged one cannot be fixed by installing on top of it); models stay."""
        if self.busy or not self.confirm(lang.t("lab.settings.repairConfirm")):
            return
        self._begin("env", lang.t("lab.settings.preparing"))

        def start_over(root, progress, cancel):
            env.clean(root)
            return env.install(root, progress, cancel)

        self._run_env_step(start_over, lambda _: self._finished(lang.t("lab.settings.envInstalledOk"), "ok"))

    def uninstall(self):
        if not self.confirm(lang.t("lab.settings.uninstallConfirm")):
            return
        try:
            env.uninstall(self.root)
        except (OSError, env.InstallError) as e:
            self.notify(lang.t("lab.settings.uninstallFailed", error=e), "error")
        else:
            self._error = ""
            self._broken.clear()
            self.notify(lang.t("lab.settings.uninstalled"), "ok")
        self.refresh()

    # ---- models ----
    def download(self, kind: str, ident: str, cmd: str, params: dict, name: str):
        """Queue a model: it starts now, or when the current job ends."""
        job = (kind, ident, cmd, params, name)
        if job in self._queue or (self.busy and ident == self._active):
            return
        asked = any(queued[0] == "sep" for queued in self._queue)
        if kind == "sep" and not asked and not env.separation_installed(self.root) and not self.confirm(lang.t("lab.settings.separationConfirm")):
            return
        self._broken.discard(ident)
        self._queue.append(job)
        self._next()

    def _next(self):
        if self.busy or not self._queue:
            self.refresh()
            return
        kind, ident, cmd, params, name = self._queue[0]
        if kind == "sep" and not env.separation_installed(self.root):
            self._begin(ident, lang.t("lab.settings.preparing"))
            self._run_env_step(env.install_separation, self._separation_done)
            return
        self._queue.pop(0)
        self._begin(ident, lang.t("lab.settings.downloading", name=lang.t(name)))
        size = next(c[5] for c in COMPONENTS if c[2] == ident)
        self._plan(0, 99, float(size.split()[0]) * 1e9)
        runner = pkg_attr("Runner", Runner)(self.root, online=True, parent=self)
        self._runner = runner
        runner.stage.connect(self._show_line)
        done = lang.t("lab.settings.componentDone", name=lang.t(name))
        runner.done.connect(lambda _c, _d: (runner.close(), self._finished(done, "ok")))
        runner.failed.connect(lambda _c, msg: (runner.close(), self._failed(RuntimeError(msg))))
        runner.cancelled.connect(lambda: (runner.close(), self._failed(env.InstallCancelled())))
        runner.ask(cmd, **params)
        self.refresh()

    def _separation_done(self, _result):
        if env.separation_installed(self.root):
            self._finished(lang.t("lab.settings.separationInstalled"), "ok")
        else:  # without this the queued model would ask for the package again, forever
            self._failed(env.InstallError(lang.t("errors.lab.separationFailed")))

    def cancel(self):
        self._queue.clear()
        if self._cancel is not None:
            self._cancel.set()
        if self._runner is not None:
            self._runner.cancel()
        self._show_line(lang.t("lab.common.cancelling"))

    def _finished(self, text: str, kind: str):
        self._cancel = self._active = None
        self.notify(text, kind)
        self._next()

    def _failed(self, e):
        ident, self._cancel, self._active = self._active, None, None
        if isinstance(e, env.InstallCancelled):
            self._queue.clear()
            self.notify(lang.t("lab.common.cancelled"), "info")
        else:
            self._error = str(e)  # stays on screen: the toast is gone before it can be read
            if ident:
                self._broken.add(ident)
            self._queue = [] if ident == "env" else [job for job in self._queue if job[1] != ident]
            self.notify(str(e), "error")
        self._next()
