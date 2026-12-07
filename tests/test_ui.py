import ctypes
import re
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from marea.ui import theme
from marea.ui.window import MainWindow
from tests.test_spotify_ui import until

UI = Path(__file__).parent.parent / "marea" / "ui"


def settle(app, ms=350):
    QTest.qWait(ms)  # deja terminar la animación del sidebar (200 ms)


def test_no_loose_colors_in_widgets():
    """Todo el estilo vive en theme.py: ningún otro archivo de ui/ define colores."""
    pat = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(")
    for f in UI.glob("*.py"):
        if f.name != "theme.py":
            assert not pat.search(f.read_text(encoding="utf-8")), f.name


def test_qss_uses_tokens_and_scale():
    qss = theme.build_qss(theme.DARK)
    assert theme.DARK.bg == "#0E0D1A" and "border-radius: 12px" in qss and "1px solid rgba(255,255,255,0.08)" in qss
    assert {theme.FONT_SIZES[k] for k in theme.FONT_SIZES} == {12, 13, 15, 20, 28}
    assert theme.qc("rgba(255,255,255,0.08)").alpha() == 20 and theme.qc("#2B56FF").red() == 0x2B


def test_sidebar_toggle_widths_tooltips_and_shortcut(qapp, make_window):
    win = make_window()
    win.resize(1400, 800)
    win.show()
    assert win.sidebar.width() == 220 and win.sidebar.buttons[0].toolTip() == "Ctrl+1"  # expanded: just the shortcut
    shortcut = next(s for s in win.findChildren(QShortcut) if s.key() == QKeySequence("Ctrl+B"))
    assert shortcut.context() == Qt.ApplicationShortcut
    shortcut.activated.emit()  # offscreen no tiene ventana activa: se verifica el cableado, no el teclado
    settle(qapp)
    assert until(lambda: win.sidebar.width() == 64)  # espera a que termine la animación (con la máquina cargada tarda más)
    assert win.sidebar.collapsed and win.sidebar.buttons[6].toolTip() == "Biblioteca · Ctrl+7"
    assert win.sidebar.command.text() == "" and win.sidebar.command.accessibleName()
    assert win.sidebar.command.geometry().right() < 64  # the icon is inside the collapsed column
    win.sidebar.toggle.click()
    settle(qapp)
    assert until(lambda: win.sidebar.width() == 220)
    assert not win.sidebar.collapsed and win.sidebar.buttons[6].toolTip() == "Ctrl+7"
    assert win.sidebar.command.width() == 196  # full width again


def test_auto_collapse_below_1200_keeps_user_preference(qapp, make_window):
    win = make_window()
    win.resize(1400, 800)
    win.show()
    win.resize(1150, 800)
    settle(qapp)
    assert win.sidebar.collapsed
    win.resize(1400, 800)
    settle(qapp)
    assert not win.sidebar.collapsed  # volvió a lo que el usuario tenía
    win.sidebar.set_collapsed(True)  # el usuario lo cierra a propósito
    win.resize(1150, 800)
    win.resize(1400, 800)
    settle(qapp)
    assert win.sidebar.collapsed


def test_navigation_and_empty_states(qapp, make_window):
    win = make_window()
    win.show()
    assert win.pages.count() == 9
    for i in (0, 1, 2, 3, 4, 6, 7, 8):  # 5 is Oleaje (experimental): no button until its Settings switch is on
        assert win.sidebar.buttons[i].isVisible()
        win.sidebar.buttons[i].click()
        settle(qapp, 250)
        assert win.pages.currentIndex() == i and win.sidebar.current() == i


def test_settings_persist_between_sessions(qapp, make_window, tmp_path):
    a = make_window("p.ini")
    a.show()
    a.sidebar.set_collapsed(True, animate=False)
    a.set_theme("light")
    a.close()
    raw = QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat)  # ya está en disco, sin esperar a destruir `a`
    assert raw.value("geometry") is not None and raw.value("theme") == "light"
    b = make_window("p.ini")
    b.show()
    assert b.sidebar.collapsed and theme.saved_name(b.settings) == "light"
    # (el tamaño no se compara: la plataforma offscreen simula una pantalla de 800x600 y Qt recorta la geometría)


def test_expanding_settings_reserves_height_for_lab_controls(qapp, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from marea.lab import env
    from marea.ui import lang, settings as settings_ui
    from marea.ui.services import Services
    from marea.ui.widgets import scrollable

    monkeypatch.setattr(settings_ui, "_loopback_fn", lambda _: lambda: [])
    monkeypatch.setattr(settings_ui, "detect_encoders", lambda: {})
    monkeypatch.setattr(env, "is_installed", lambda _: True)
    lang.apply_preference("en")
    prefs = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    prefs.setValue("experimental/lab_dir", str(tmp_path))
    services = Services(prefs, secrets=SimpleNamespace(get=lambda _: ""))
    body = settings_ui.SettingsBody(prefs, lambda _: None, services, lambda *_: None)
    area = scrollable(body)
    try:
        area.resize(1598, 540)
        area.show()
        qapp.processEvents()
        assert body._cols == 2
        for width, columns in ((1598, 2), (818, 1), (1598, 2)):
            area.resize(width, 540)
            QTest.qWait(30)
            assert body._cols == columns
            collapsed = area.verticalScrollBar().maximum()
            body.cb_loop.click()
            qapp.processEvents()
            panel = body._lab_panel
            buttons = [panel.btn_install, panel.btn_uninstall, *(button for _, button in panel.rows.values())]
            assert all(button.height() >= button.minimumSizeHint().height() for button in buttons)
            assert panel.height() >= panel.heightForWidth(panel.width())
            assert area.verticalScrollBar().maximum() > collapsed
            body.cb_loop.click()
            QTest.qWait(30)
            assert area.verticalScrollBar().maximum() == collapsed
    finally:
        area.close()
        services.close()


def test_minimum_size_and_song_title(qapp, make_window):
    win = make_window()
    win.resize(500, 300)
    assert (win.width(), win.height()) == (1100, 700)
    win.set_song("Una canción con un título larguísimo " * 6)
    win.show()
    qapp.processEvents()
    assert win.titlebar.title.text().endswith("…")
    win.set_song(None)
    assert win.titlebar.title.text() == "ZH3 Marea"


def test_toast_buttons_receive_real_clicks(qapp, make_window):
    win = make_window()
    win.show()
    assert not win.toasts.isVisible()  # sin avisos la capa no tapa ni intercepta nada
    hits = []
    toast = win.toast("Listo", "ok", ("Abrir", lambda: hits.append(1)))
    qapp.processEvents()
    btn = next(b for b in toast.findChildren(QPushButton) if b.text() == "Abrir")
    pos = btn.mapTo(win, btn.rect().center())
    assert win.childAt(pos) is btn  # con WA_TransparentForMouseEvents en el host, aquí saldría la UI de abajo
    # por el QWindow, que sí hace hit-testing; QTest.mouseClick(widget) entrega el evento directo al widget y no lo probaría
    QTest.mouseClick(win.windowHandle(), Qt.LeftButton, Qt.NoModifier, pos)
    assert hits == [1] and win.toasts.count() == 0 and not win.toasts.isVisible()


def test_toast_close_button_dismisses(qapp, make_window):
    win = make_window()
    win.show()
    toast = win.toast("Algo")
    qapp.processEvents()
    close = toast.findChildren(QPushButton)[-1]
    QTest.mouseClick(win.windowHandle(), Qt.LeftButton, Qt.NoModifier, close.mapTo(win, close.rect().center()))
    assert win.toasts.count() == 0


def test_app_icon_has_taskbar_sizes_and_is_not_blank(qapp, make_window):
    ic = theme.app_icon()
    assert {16, 32, 256} <= {s.width() for s in ic.availableSizes()}
    for size in (16, 32, 256):  # chico y grande salen de SVG distintos: ambos deben tener píxeles visibles
        img = ic.pixmap(size, size).toImage()
        assert any(img.pixelColor(x, y).alpha() > 200 for x in range(0, size, 2) for y in range(0, size, 2)), size
    assert not make_window().windowIcon().isNull()


@pytest.mark.skipif(sys.platform != "win32", reason="AppUserModelID es de Windows")
def test_app_user_model_id_is_set():
    from marea import app
    app.set_app_id()
    out = ctypes.c_wchar_p()
    assert ctypes.windll.shell32.GetCurrentProcessExplicitAppUserModelID(ctypes.byref(out)) == 0
    assert out.value == app.APP_ID == "ZH3.Marea"


def test_reduced_motion_disables_animation(qapp, make_window, monkeypatch):
    monkeypatch.setattr(theme, "reduced_motion", lambda: True)
    win = make_window()
    win.show()
    win.sidebar.set_collapsed(True)
    assert win.sidebar.width() == 64  # sin animar: inmediato
    assert theme.duration() == 0


def test_sidebar_groups_fit_the_minimum_window_and_spotify_lives_in_the_player(qapp):
    from marea.ui.sidebar import Sidebar
    sb = Sidebar()  # every item visible, Oleaje included
    sb.resize(220, 660)  # what the 700 px minimum window leaves under the title bar
    sb.show()
    qapp.processEvents()
    assert sb.inner.layout().minimumSize().height() <= 660
    assert sb.buttons[1].geometry().bottom() < sb.headers[0].geometry().top() < sb.buttons[2].geometry().top()
    assert sb.buttons[5].geometry().bottom() < sb.headers[1].geometry().top() < sb.buttons[6].geometry().top()
    assert sb.buttons[-1].geometry().bottom() <= sb.player.geometry().top()
    assert sb.buttons[2].accessibleName() == "Editor" and sb.player.artist._full == "Conecta Spotify"
    sb.player.set_connected(True)
    assert sb.player.dot.ok and sb.player.cover.accessibleName() == "Spotify conectado"
    sb.close()


def test_export_badge_counts_unfinished_jobs(qapp, make_window, monkeypatch):
    from types import SimpleNamespace as NS
    from marea.ui.sidebar import EXPORTS
    win = make_window()
    button = win.sidebar.buttons[EXPORTS]
    assert button.badge == 0
    jobs = [NS(finished=False), NS(finished=True)]
    monkeypatch.setattr(win.queue, "items", jobs)
    win._sync_export_badge()  # what queue.changed calls
    assert button.badge == 1 and button.accessibleName() == "Exportaciones (1)"
    jobs[0].finished = True
    win._sync_export_badge()
    assert button.badge == 0 and button.accessibleName() == "Exportaciones"


def test_number_shortcuts_and_empty_editor_buttons_navigate(qapp, make_window):
    win = make_window()
    win.show()
    keys = {s.key().toString(): s for s in win.findChildren(QShortcut)}
    keys["Ctrl+3"].activated.emit()
    assert win.pages.currentWidget() is win.page_editor
    qapp.processEvents()
    body = win.editor.empty.body
    assert body.height() >= body.heightForWidth(body.width())  # the message is not clipped
    keys["Ctrl+6"].activated.emit()  # Oleaje is off: nothing happens
    assert win.pages.currentWidget() is win.page_editor
    win.editor.empty.buttons[0].click()
    assert win.pages.currentWidget() is win.page_search


def test_title_bar_shows_the_playing_song_unless_a_project_is_open(qapp, make_window):
    from types import SimpleNamespace as NS
    win = make_window()
    title = lambda: win.titlebar.title._full  # noqa: E731
    assert title() == "ZH3 Marea"
    win._on_playback(NS(track=NS(title="ENTROPÍA", artist="HUMBE"), is_playing=True))
    assert title() == "ENTROPÍA — HUMBE"
    win.set_song("Mi proyecto")  # an open project takes priority over the playing song
    win._on_playback(NS(track=NS(title="Otra", artist="X"), is_playing=True))
    assert title() == "Mi proyecto"
    win.set_song(None)
    assert title() == "Otra — X"
    win._on_playback(None)  # nothing playing and no project: back to the app name
    assert title() == "ZH3 Marea"


def test_empty_cover_disc_is_centred(qapp):
    from marea.ui.widgets import placeholder_pixmap
    img = placeholder_pixmap(200, 12, 112).toImage()
    box = img.pixelColor(img.width() // 8, img.height() // 2)
    marks = [(x, y) for x in range(40, img.width() - 40, 2) for y in range(40, img.height() - 40, 2) if img.pixelColor(x, y) != box]
    xs, ys = [x for x, _ in marks], [y for _, y in marks]
    assert abs((min(xs) + max(xs)) / 2 - img.width() / 2) <= 4 and abs((min(ys) + max(ys)) / 2 - img.height() / 2) <= 4
    assert max(xs) - min(xs) > img.width() * 0.4  # drawn at the asked size, not half of it


def test_home_and_player_show_the_album_cover(qapp, make_window):
    from PySide6.QtGui import QColor, QPixmap
    win = make_window()
    home, player = win.page_home, win.sidebar.player
    centre = lambda label: label.pixmap().toImage().pixelColor(label.pixmap().width() // 2, label.pixmap().height() // 2).name()  # noqa: E731
    empty = centre(home.hero_cover)
    win.load_demo()  # an open project: its cover fills the big square, the player stays on Spotify's state
    assert centre(home.hero_cover) != empty and player.art is None
    art = QPixmap(64, 64)
    art.fill(QColor("#ff0000"))
    home.services = type("S", (), {"connected": True})()
    home._pb, home.card.art = object(), art
    home.card.art_changed.emit()  # the playing song's art arrived: it wins, in both places
    assert centre(home.hero_cover) == "#ff0000" and centre(player.cover_icon) == "#ff0000"
    home._pb = None  # playback stopped
    home._sync_art()
    assert centre(home.hero_cover) != "#ff0000" and player.art is None
