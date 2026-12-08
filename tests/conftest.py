import os
import sys
import uuid
import traceback

import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # los tests de UI no abren ventanas en el escritorio
os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="marea_test_")  # los tests no tocan el historial ni la caché reales

import pytest


@pytest.fixture(autouse=True, scope="session")
def private_caches(tmp_path_factory):
    """Tests never read or fill the user's caches."""
    from marea import diskcache
    folder = tmp_path_factory.mktemp("cache")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(diskcache, "root", lambda: folder)
        yield folder


@pytest.fixture(autouse=True)
def cache_of_its_own(private_caches, monkeypatch):
    """Each test starts with nothing stored, so what an earlier one computed never stands in for its own work."""
    from marea import diskcache
    folder = private_caches / uuid.uuid4().hex
    monkeypatch.setattr(diskcache, "root", lambda: folder)


@pytest.fixture(autouse=True)
def pin_spanish_ui():
    """The suite asserts the Spanish UI text; tests that exercise other languages switch inside the test."""
    from marea import i18n
    i18n.set_language("es")
    yield
    i18n.set_language("es")


@pytest.fixture(autouse=True)
def fail_on_unhandled_qt_exceptions():
    """PySide imprime (no propaga) las excepciones de paintEvent, slots y señales: sin esto, un dibujo roto pasa en verde."""
    errors, previous = [], sys.excepthook
    sys.excepthook = lambda *exc: errors.append("".join(traceback.format_exception(*exc)))
    yield
    sys.excepthook = previous
    assert not errors, "Excepción no capturada dentro de Qt:\n" + "\n".join(errors)


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    from marea.ui import theme

    from PySide6.QtCore import QThreadPool

    app = QApplication.instance() or QApplication([])
    theme.load_fonts()
    theme.apply(app, "dark")
    yield app
    QThreadPool.globalInstance().waitForDone(5000)  # que ningún hilo emita sobre objetos ya destruidos al cerrar
    app.processEvents()


@pytest.fixture
def make_window(qapp, tmp_path):
    """Ventanas con ajustes temporales (INI en tmp_path), sin Mica; se cierran solas."""
    from PySide6.QtCore import QSettings

    from marea.ui import theme
    from marea.ui.window import MainWindow

    made = []

    def make(ini="t.ini", **kw):
        win = MainWindow(settings=QSettings(str(tmp_path / ini), QSettings.IniFormat), mica=False, **kw)
        made.append(win)
        return win

    yield make
    for w in made:
        w.close()
    # closed windows stay alive, so restyling costs grow with every test (UI files looked hung): only when a test left another theme
    if theme.current is not theme.THEMES["dark"]:
        theme.apply(qapp, "dark")
