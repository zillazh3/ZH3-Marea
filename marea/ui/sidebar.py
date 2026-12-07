"""Sidebar desplegable: 220 px con etiquetas, 64 px solo íconos; el ancho se anima y recorta las etiquetas."""
from PySide6.QtCore import QEasingCurve, QRectF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
                               QWidget)

from marea.ui import lang, theme
from marea.ui.widgets import ElidedLabel, rounded_pixmap

# mismo orden que la web: crear (Inicio, Buscar, Editor, Álbum, TTML Studio) | guardado (Biblioteca, Exportaciones) | Ajustes al fondo
ITEMS = [("house", "nav.home"), ("search", "nav.search"), ("sliders-horizontal", "nav.editor"), ("disc-3", "nav.album"),
         ("studio-nav", "nav.ttmlStudio"), ("audio-lines", "nav.oleaje"), ("library", "nav.library"), ("download", "nav.exports"), ("settings", "nav.settings")]  # (ícono, clave i18n)
OLEAJE = 5  # índice de Oleaje (experimental: su botón solo se ve con el interruptor de Ajustes)
EXPORTS = 7  # carries the badge with the unfinished render jobs
SETTINGS = 8  # badge with the installs and model downloads in progress
GROUPS = {2: "nav.groupCreate", 6: "nav.groupYours"}  # a title goes before that ITEMS index
ICON = 20
LABEL_X = 64  # las etiquetas empiezan donde acaba la columna de íconos colapsada


class NavButton(QAbstractButton):
    def __init__(self, icon_name: str, label_key: str):
        super().__init__()
        self.icon_name, self.label_key, self._hover = icon_name, label_key, 0.0
        self.badge = 0
        self.vis_w = theme.SIDEBAR["expanded"]  # ancho visible del sidebar (el botón siempre mide 220)
        self.setCheckable(True)
        self.setFixedHeight(40)  # with the group titles, 44 px no longer fits the minimum window
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self._anim = QVariantAnimation(self, valueChanged=self._set_hover)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        theme.signals.changed.connect(self.update)
        lang.signals.changed.connect(self.update)

    @property
    def label(self) -> str:
        return lang.t(self.label_key)

    def _set_hover(self, v):
        self._hover = v
        self.update()

    def _fade(self, to: float):
        self._anim.stop()
        self._anim.setDuration(theme.duration("fast"))
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(to)
        self._anim.start()

    def enterEvent(self, e):
        self._fade(1.0)

    def leaveEvent(self, e):
        self._fade(0.0)

    def paintEvent(self, e):
        t, p = theme.current, QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = self.height()
        pill = QRectF(8, 2, self.vis_w - 16, h - 4)
        if self.isChecked():  # sección activa: píldora sutil + ícono en acento, sin barras gruesas
            p.setBrush(theme.qc(t.pill))
        else:
            c = theme.qc(t.hover)
            c.setAlphaF(c.alphaF() * self._hover)
            p.setBrush(c)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(pill, 10, 10)
        if self.hasFocus():
            p.setBrush(Qt.NoBrush)
            p.setPen(theme.qc(t.accent))
            p.drawRoundedRect(pill.adjusted(1, 1, -1, -1), 10, 10)
        color = t.accent_icon if self.isChecked() else t.text if self._hover > 0.5 else t.text_muted
        p.drawPixmap((LABEL_X - ICON) // 2, (h - ICON) // 2, theme.icon_pixmap(self.icon_name, color, ICON, self.devicePixelRatioF()))
        f = self.font()
        f.setWeight(f.Weight.DemiBold if self.isChecked() else f.Weight.Medium)
        f.setPixelSize(theme.FONT_SIZES["sm"] + 1)
        p.setFont(f)
        p.setPen(theme.qc(t.text if self.isChecked() or self._hover > 0.5 else t.text_muted))
        p.drawText(QRectF(LABEL_X, 0, 160, h), Qt.AlignVCenter | Qt.AlignLeft, self.label)
        if not self.badge:
            return
        p.setPen(Qt.NoPen)
        p.setBrush(theme.qc(t.accent))
        if self.vis_w <= theme.SIDEBAR["collapsed"]:
            p.drawEllipse(QRectF(LABEL_X // 2 + 6, h // 2 - 13, 8, 8))
            return
        f.setPixelSize(theme.FONT_SIZES["xs"])
        p.setFont(f)
        w = max(20, p.fontMetrics().horizontalAdvance(str(self.badge)) + 12)
        box = QRectF(self.vis_w - 16 - w, (h - 20) / 2, w, 20)
        p.drawRoundedRect(box, 10, 10)
        p.setPen(theme.qc(t.on_accent))
        p.drawText(box, Qt.AlignCenter, str(self.badge))


class NavHeader(QWidget):
    """Group title of the nav; collapsed it is a short rule of the same height, so nothing jumps."""

    def __init__(self, label_key: str):
        super().__init__()
        self.label_key, self.vis_w = label_key, theme.SIDEBAR["expanded"]
        self.setFixedHeight(20)
        lang.bind(self, label_key, "setAccessibleName")
        theme.signals.changed.connect(self.update)
        lang.signals.changed.connect(self.update)

    def paintEvent(self, e):
        t, p = theme.current, QPainter(self)
        if self.vis_w <= 100:
            p.fillRect(QRectF(16, self.height() // 2, self.vis_w - 32, 1), theme.qc(t.border))
            return
        f = self.font()
        f.setWeight(f.Weight.DemiBold)
        f.setPixelSize(theme.FONT_SIZES["xs"])
        p.setFont(f)
        p.setPen(theme.qc(t.text_faint))
        p.drawText(QRectF(22, 0, self.vis_w - 30, self.height()), Qt.AlignVCenter | Qt.AlignLeft, lang.t(self.label_key))


class StatusDot(QWidget):
    def __init__(self):
        super().__init__()
        self.ok = False
        self.setFixedSize(8, 8)
        theme.signals.changed.connect(self.update)

    def set_ok(self, ok: bool):
        self.ok = ok
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.qc(theme.current.ok if self.ok else theme.current.text_faint))
        p.drawEllipse(self.rect())


class MiniPlayer(QWidget):
    """Qué suena en Spotify, con anterior / play-pausa / siguiente (los comandos los ejecuta quien escuche las señales)."""
    prev_clicked, play_clicked, next_clicked = Signal(), Signal(), Signal()

    def __init__(self):
        super().__init__()
        col = QVBoxLayout(self)
        col.setContentsMargins(12, 4, 12, 4)
        col.setSpacing(theme.SPACE[1])
        top = QHBoxLayout()
        top.setSpacing(theme.SPACE[3])
        self.cover = QFrame()
        self.cover.setObjectName("Cover")
        self.cover.setFixedSize(40, 40)
        self.cover_icon = QLabel(self.cover)
        self.cover_icon.setGeometry(10, 10, 20, 20)
        self.dot = StatusDot()  # Spotify connection, on the corner of the cover (also visible collapsed)
        self.dot.setParent(self.cover)
        self.dot.move(29, 29)
        text = QVBoxLayout()
        text.setSpacing(0)
        self.title, self.artist = ElidedLabel(), ElidedLabel()
        self.title.setObjectName("PlayerTitle")
        self.artist.setObjectName("PlayerArtist")
        for lb in (self.title, self.artist):
            text.addWidget(lb)
        top.addWidget(self.cover)
        top.addLayout(text)
        col.addLayout(top)
        self.controls = QWidget()  # se oculta con el sidebar colapsado: ahí solo cabe la portada
        row = QHBoxLayout(self.controls)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme.SPACE[2])
        self.prev, self.play, self.next = (self._button(sig) for sig in (self.prev_clicked, self.play_clicked, self.next_clicked))
        lang.bind(self.prev, "nav.playerPrev", "setToolTip")
        lang.bind(self.play, "nav.playerPlayPause", "setToolTip")
        lang.bind(self.next, "nav.playerNext", "setToolTip")
        row.addStretch()
        for b in (self.prev, self.play, self.next):
            row.addWidget(b)
        row.addStretch()
        col.addWidget(self.controls)
        self.playing = self.connected = False
        self._title = self._artist = self.art = None
        theme.signals.changed.connect(self._refresh)
        lang.bind_fn(self, "texts", self._texts)
        self.set_track(None, None)

    @staticmethod
    def _button(signal) -> QPushButton:
        b = QPushButton()
        b.setObjectName("IconBtn")
        b.setFixedSize(32, 32)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(signal)
        return b

    def set_track(self, title, artist, playing=False):
        self.has_track, self.playing = bool(title), playing
        self._title, self._artist = title, artist
        self._texts()
        for b in (self.prev, self.play, self.next):
            b.setEnabled(self.has_track)
        self._refresh()

    def set_cover(self, art):
        """`art`: QPixmap of what is playing, or None for the disc."""
        self.art = art
        self._refresh()

    def set_connected(self, ok: bool):
        self.connected = ok
        self.dot.set_ok(ok)
        self._texts()

    def _texts(self):
        state = lang.t("nav.spotifyConnected" if self.connected else "nav.connectSpotify")
        self.title.set_full_text(self._title or lang.t("nav.nothingPlaying"))
        self.artist.set_full_text(self._artist or state)
        self.cover.setToolTip(state)  # the dot is only colour: say it in words too
        self.cover.setAccessibleName(state)

    def _refresh(self):
        t, dpr = theme.current, self.devicePixelRatioF()
        if self.art is None:
            self.cover_icon.setGeometry(10, 10, ICON, ICON)
            self.cover_icon.setPixmap(theme.icon_pixmap("disc-3", t.text_faint, ICON, dpr))
        else:
            self.cover_icon.setGeometry(0, 0, 40, 40)
            self.cover_icon.setPixmap(rounded_pixmap(self.art, 40, theme.RADIUS["control"]))
        color = t.text if self.has_track else t.text_faint
        self.prev.setIcon(theme.icon("skip-back", color, 16))
        self.play.setIcon(theme.icon("pause" if self.playing else "play", color, 16))
        self.next.setIcon(theme.icon("skip-forward", color, 16))


class Sidebar(QFrame):
    navigated = Signal(int)
    collapsed_changed = Signal(bool)
    palette_requested = Signal()

    def __init__(self, logo_pixmap_fn=theme.logo_pixmap):
        super().__init__()
        self.setObjectName("Sidebar")
        self._collapsed = False
        self._anim = QVariantAnimation(self, valueChanged=self._set_width)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        # el contenido mide siempre 220 px y el sidebar lo recorta al encogerse (si no, el layout lo aprieta)
        self.inner = QWidget(self)
        lay = QVBoxLayout(self.inner)
        lay.setContentsMargins(0, theme.SPACE[3], 0, theme.SPACE[3])
        lay.setSpacing(2)

        head = QHBoxLayout()  # hamburguesa siempre visible; logo y nombre se revelan al expandir
        head.setContentsMargins(12, 0, 0, 0)
        head.setSpacing(theme.SPACE[3])  # el logo empieza justo donde acaba la columna colapsada (64 px)
        self.toggle = QPushButton()
        self.toggle.setObjectName("IconBtn")
        self.toggle.setFixedSize(40, 40)
        self.toggle.setCursor(Qt.PointingHandCursor)
        lang.bind(self.toggle, "nav.toggleMenu", "setToolTip")
        self.toggle.clicked.connect(lambda: self.set_collapsed(not self._collapsed))
        self.logo = QLabel()
        self.logo.setFixedSize(26, 26)
        self.logo.setPixmap(logo_pixmap_fn(26, self.devicePixelRatioF()))
        self.name = QLabel("ZH3 Marea")
        self.name.setObjectName("SidebarName")
        self.name.setFixedWidth(100)
        for w in (self.toggle, self.logo, self.name):
            head.addWidget(w)
        head.addStretch()
        lay.addLayout(head)
        lay.addSpacing(theme.SPACE[2])

        self.command = QPushButton()  # paleta Ctrl+K; colapsado solo se ve el ícono (texto en _describe)
        self.command.setObjectName("CommandBtn")
        self.command.setCursor(Qt.PointingHandCursor)
        self.command.clicked.connect(self.palette_requested)
        cmd_row = QHBoxLayout()
        cmd_row.setContentsMargins(12, 0, 12, 0)
        cmd_row.addWidget(self.command, 1)
        cmd_row.addStretch()  # takes the rest when the button shrinks, so the icon stays in the visible column
        lay.addLayout(cmd_row)
        lay.addSpacing(theme.SPACE[2])

        self.group, self.buttons, self.headers = QButtonGroup(self), [], []
        for i, (icon_name, label_key) in enumerate(ITEMS):
            b = NavButton(icon_name, label_key)
            b.clicked.connect(lambda _=False, i=i: self.navigated.emit(i))
            self.group.addButton(b, i)
            self.buttons.append(b)
            if i in GROUPS:
                self.headers.append(NavHeader(GROUPS[i]))
                lay.addWidget(self.headers[-1])
            if i == len(ITEMS) - 1:
                lay.addStretch()  # Ajustes queda fijo abajo
            lay.addWidget(b)
        self.buttons[0].setChecked(True)

        lay.addSpacing(theme.SPACE[2])
        self.player = MiniPlayer()
        lay.addWidget(self.player)
        theme.signals.changed.connect(self._refresh)
        self._refresh()
        lang.bind_fn(self, "tooltips", self._describe)
        self.set_collapsed(False, animate=False)

    def _refresh(self):
        self.toggle.setIcon(theme.icon("menu", theme.current.text_muted, 20))
        self.command.setIcon(theme.icon("command", theme.current.text_muted, 16))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.inner.setGeometry(0, 0, theme.SIDEBAR["expanded"], self.height())

    def _set_width(self, w):
        w = round(w)
        self.setFixedWidth(w)
        for item in (*self.buttons, *self.headers):
            item.vis_w = w
            item.update()

    def _describe(self):
        """Accessible names and tooltips: the shortcut always, the name too when the labels are hidden."""
        for i, b in enumerate(self.buttons):
            name = f"{b.label} ({b.badge})" if b.badge else b.label
            b.setAccessibleName(name)
            b.setToolTip(f"{name} · Ctrl+{i + 1}" if self._collapsed else f"Ctrl+{i + 1}")
        # collapsed there is only room for the icon (a clipped label reads as a broken button)
        self.command.setText("" if self._collapsed else lang.t("nav.commandButton"))
        self.command.setMaximumWidth(40 if self._collapsed else theme.SIDEBAR["expanded"])
        self.command.setAccessibleName(lang.t("nav.commandTooltip"))
        self.command.setToolTip(lang.t("nav.commandTooltip") if self._collapsed else "")

    def current(self) -> int:
        return self.group.checkedId()

    def set_badge(self, index: int, count: int):
        self.buttons[index].badge = count
        self.buttons[index].update()
        self._describe()

    def set_item_visible(self, index: int, on: bool):
        self.buttons[index].setVisible(on)

    def select(self, index: int):
        self.buttons[index].setChecked(True)

    @property
    def collapsed(self) -> bool:
        return self._collapsed

    def set_collapsed(self, collapsed: bool, animate: bool = True):
        self._collapsed = collapsed
        target = theme.SIDEBAR["collapsed" if collapsed else "expanded"]
        self._describe()
        self.player.controls.setVisible(not collapsed)
        self._anim.stop()
        if animate and theme.duration() and self.isVisible():
            self._anim.setDuration(theme.duration())
            self._anim.setStartValue(self.width())
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self._set_width(target)
        self.collapsed_changed.emit(collapsed)
