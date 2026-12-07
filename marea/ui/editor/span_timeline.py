"""Small timeline to edit time spans (glitch moments) over the song: pan/zoom, drag to move or resize, snapped to 0.1 s."""
from collections.abc import Iterable, Sequence

import numpy as np
from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from marea.ui import theme

HEIGHT, RULER_H, PAD = 84, 12, 2
EDGE_PX = 5
SNAP, MIN_LEN = 0.1, 0.2
MAX_ZOOM = 20.0
STEPS = (0.1, 0.2, 0.5, 1, 2, 5, 10, 30, 60, 120, 300)


def snap(t: float) -> float:
    return round(round(t / SNAP) * SNAP, 1)


class SpanTimeline(QWidget):
    """Intensity curve + detected spans (faint, read-only) + custom spans the user can add, move, resize and delete."""
    spans_changed = Signal(object)  # tuple[(start_s, end_s, amount), ...], sorted
    seek_requested = Signal(float)
    selection_changed = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(HEIGHT)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName("Glitch spans")  # callers with i18n override it with lang.bind(..., "setAccessibleName")
        self._duration, self._zoom, self._t0 = 0.0, 1.0, 0.0
        self._curve, self._rate = np.zeros(0, np.float32), 1.0
        self._auto: list[tuple[float, float]] = []
        self._spans: list[list[float]] = []  # [start, end, amount]
        self._sel: list[float] | None = None
        self._editable, self._playhead = True, None
        self._drag = None
        self._static: QPixmap | None = None  # everything but the playhead and the scroll indicator over it
        self._static_key = None
        theme.signals.changed.connect(self.update)

    def sizeHint(self):
        return QSize(448, HEIGHT)

    # ---- data ----
    def set_duration(self, seconds: float) -> None:
        self._duration = max(0.0, float(seconds))
        self._zoom, self._t0 = 1.0, 0.0
        self._invalidate()

    def set_curve(self, values: Sequence[float], rate: float) -> None:
        self._curve = np.clip(np.asarray(values, np.float32).ravel(), 0.0, 1.0)
        self._rate = max(1e-6, float(rate))
        self._invalidate()

    def set_auto_spans(self, spans) -> None:
        self._auto = [(float(s[0]), float(s[1])) for s in (spans or ())]
        self._invalidate()

    def set_spans(self, spans) -> None:
        sel = self._sel_index()
        self._spans = [[float(s), float(e), min(1.0, max(0.0, float(a)))] for s, e, a in (spans or ()) if float(e) > float(s)]
        self._spans.sort()
        self._sel = None
        self._invalidate()
        if sel != -1:
            self.selection_changed.emit(-1)

    def spans(self) -> tuple:
        return tuple(tuple(s) for s in self._spans)

    def set_editable(self, on: bool) -> None:
        """Only gates user input (mouse / keys); the programmatic API keeps working."""
        self._editable = bool(on)
        self._drag = None
        self._invalidate()

    def set_playhead(self, seconds: float) -> None:
        old, self._playhead = self._playhead, float(seconds)
        if self._duration > 0:
            for s in (old, self._playhead):
                if s is not None:
                    self.update(QRect(int(self._x(s)) - 3, 0, 7, self.height()))

    def _invalidate(self) -> None:
        self._static = None
        self.update()

    # ---- selection ----
    def _sel_index(self) -> int:
        return next((i for i, s in enumerate(self._spans) if s is self._sel), -1)

    def selected(self) -> int:
        return self._sel_index()

    def select(self, index: int) -> None:
        old = self._sel_index()
        self._sel = self._spans[index] if 0 <= index < len(self._spans) else None
        self._invalidate()
        if self._sel_index() != old:
            self.selection_changed.emit(self._sel_index())

    # ---- edits ----
    def _commit(self, old: int | None = None) -> None:
        old = self._sel_index() if old is None else old
        self._spans.sort()
        self._invalidate()
        self.spans_changed.emit(self.spans())
        if self._sel_index() != old:
            self.selection_changed.emit(self._sel_index())

    def add_span(self, start: float, length: float = 4.0, amount: float = 0.6) -> int:
        if self._duration < MIN_LEN:
            return -1
        length = min(self._duration, max(MIN_LEN, snap(length)))
        start = min(max(0.0, snap(start)), snap(self._duration - length))
        span = [start, round(start + length, 1), min(1.0, max(0.0, float(amount)))]
        old = self._sel_index()
        self._spans.append(span)
        self._sel = span
        self._commit(old)
        return self._sel_index()

    def remove_selected(self) -> None:
        if self._sel is not None:
            self._remove(self._sel)

    def _remove(self, span: list[float]) -> None:
        self._spans = [s for s in self._spans if s is not span]
        if self._sel is span:
            self._sel = None
            self.selection_changed.emit(-1)
        self._invalidate()
        self.spans_changed.emit(self.spans())

    def update_selected(self, start=None, end=None, amount=None) -> None:
        s = self._sel
        if s is None:
            return
        a = min(max(0.0, snap(s[0] if start is None else start)), max(0.0, self._duration - MIN_LEN))
        b = min(self._duration, max(a + MIN_LEN, snap(s[1] if end is None else end)))
        s[0], s[1] = a, round(b, 1)
        if amount is not None:
            s[2] = min(1.0, max(0.0, float(amount)))
        self._commit()

    # ---- geometry ----
    def _span_len(self) -> float:
        return self._duration / self._zoom

    def _x(self, t: float) -> float:
        return (t - self._t0) / max(1e-9, self._span_len()) * self.width()

    def _t(self, x: float) -> float:
        return self._t0 + x / max(1, self.width()) * self._span_len()

    def _fit_view(self) -> None:
        self._t0 = min(max(0.0, self._t0), max(0.0, self._duration - self._span_len()))

    def _hit(self, x: float) -> tuple[list[float], str] | None:
        """(span, 'start'|'end'|'') under x; edges win so they stay grabbable on short spans."""
        hits = [s for s in self._spans if self._x(s[0]) - EDGE_PX <= x <= self._x(s[1]) + EDGE_PX]
        for s in hits:
            if abs(x - self._x(s[0])) <= EDGE_PX:
                return s, "start"
            if abs(x - self._x(s[1])) <= EDGE_PX:
                return s, "end"
        return (min(hits, key=lambda s: s[1] - s[0]), "") if hits else None

    # ---- painting ----
    def paintEvent(self, _e):
        t, w, h, dpr = theme.current, self.width(), self.height(), self.devicePixelRatioF()
        key = (w, h, dpr, t, self.isEnabled())
        if self._static is None or self._static_key != key:
            pix = QPixmap(round(w * dpr), round(h * dpr))
            pix.setDevicePixelRatio(dpr)
            pix.fill(Qt.transparent)
            sp = QPainter(pix)
            sp.setRenderHint(QPainter.Antialiasing)
            if not self.isEnabled():
                sp.setOpacity(0.45)
            self._paint_static(sp, t, h)
            sp.end()
            self._static, self._static_key = pix, key
        p = QPainter(self)
        p.drawPixmap(0, 0, self._static)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.45)  # after the blit: the layer already carries it
        if self._duration <= 0:
            return
        if self._playhead is not None:
            p.setPen(QPen(theme.qc(t.text), 1))
            x = self._x(self._playhead)
            p.drawLine(QPointF(x, 0), QPointF(x, h))
        if self._zoom > 1.0:  # thin scroll indicator
            p.setPen(QPen(theme.qc(t.text_faint), 2))
            p.drawLine(QPointF(w * self._t0 / self._duration, h - 2), QPointF(w * self._t0 / self._duration + w / self._zoom, h - 2))

    def _paint_static(self, p: QPainter, t, h: int) -> None:
        p.setPen(Qt.NoPen)
        p.setBrush(theme.qc(t.surface))
        p.drawRoundedRect(QRectF(self.rect()), theme.RADIUS["control"], theme.RADIUS["control"])
        if self._duration <= 0:
            return
        top, bottom = RULER_H, h - PAD - 3
        a, b = self._t0, self._t0 + self._span_len()
        step = next((s for s in STEPS if (b - a) / s <= 12), STEPS[-1])
        p.setPen(QPen(theme.qc(t.text_faint), 1))
        for k in range(int(a // step) + 1, int(b // step) + 1):
            x = self._x(k * step)
            p.drawLine(QPointF(x, RULER_H - 4), QPointF(x, RULER_H))
        # detected spans: faint, read-only
        faint = theme.qc(t.text_faint)
        faint.setAlpha(45)
        p.setPen(Qt.NoPen)
        p.setBrush(faint)
        for s, e in self._auto:
            if e >= a and s <= b:
                p.drawRect(QRectF(self._x(s), top, max(1.5, self._x(e) - self._x(s)), bottom - top))
        self._draw_curve(p, theme.qc(t.text_muted), top, bottom, a, b)
        for s in self._spans:
            if s[1] >= a and s[0] <= b:
                self._draw_span(p, s, top, bottom)

    def _draw_curve(self, p: QPainter, color, top: int, bottom: int, a: float, b: float) -> None:
        n = len(self._curve)
        if n < 2:
            return
        i0, i1 = max(0, int(a * self._rate) - 1), min(n, int(b * self._rate) + 2)
        if i1 - i0 < 2:
            return
        stride = max(1, (i1 - i0) // max(1, self.width()))
        idx = np.arange(i0, i1, stride)
        poly = QPolygonF([QPointF(self._x(idx[0] / self._rate), bottom)])
        for i in idx:
            poly.append(QPointF(self._x(i / self._rate), bottom - float(self._curve[i]) * (bottom - top)))
        poly.append(QPointF(self._x(idx[-1] / self._rate), bottom))
        fill = QColor(color)
        fill.setAlpha(70)
        p.setPen(QPen(color, 1))
        p.setBrush(fill)
        p.drawPolygon(poly)

    def _draw_span(self, p: QPainter, s: list[float], top: int, bottom: int) -> None:
        t = theme.current
        rect = QRectF(self._x(s[0]), top, max(1.5, self._x(s[1]) - self._x(s[0])), bottom - top)
        selected = s is self._sel and self._editable
        col = theme.qc(t.accent if self._editable else t.text_faint)
        fill = theme.qc(t.accent if self._editable else t.text_faint)
        fill.setAlpha(round(30 + 190 * s[2]))
        p.setPen(QPen(theme.qc(t.accent_icon) if selected else col, 2.5 if selected else 1))
        p.setBrush(fill)
        p.drawRoundedRect(rect, 3, 3)

    # ---- mouse ----
    def wheelEvent(self, e):
        if self._duration <= 0:
            return
        d = e.angleDelta().y() or e.angleDelta().x()
        if not d:
            return
        if e.modifiers() & Qt.ControlModifier:
            anchor, frac = self._t(e.position().x()), e.position().x() / max(1, self.width())
            self._zoom = min(MAX_ZOOM, max(1.0, self._zoom * (1.25 if d > 0 else 0.8)))
            self._t0 = anchor - frac * self._span_len()
        else:
            self._t0 += self._span_len() * 0.1 * (-1 if d > 0 else 1)
        self._fit_view()
        self._invalidate()
        e.accept()

    def mousePressEvent(self, e):
        self.setFocus(Qt.MouseFocusReason)
        x = e.position().x()
        hit = self._hit(x) if self._editable else None
        if e.button() == Qt.RightButton:
            if hit:
                self._remove(hit[0])
            return
        if e.button() != Qt.LeftButton or self._duration <= 0:
            return
        if hit is None:
            self.select(-1)
            self._drag = {"kind": "seek"}
            self.seek_requested.emit(min(max(0.0, self._t(x)), self._duration))
            return
        span, edge = hit
        self.select(self._spans.index(span))
        self._drag = {"kind": edge or "move", "span": span, "orig": tuple(span), "grab": self._t(x) - span[0]}

    def mouseMoveEvent(self, e):
        x, d = e.position().x(), self._drag
        if d is None:
            hit = self._hit(x) if self._editable else None
            self.setCursor(Qt.SizeHorCursor if hit and hit[1] else Qt.ArrowCursor)
            return
        t = min(max(0.0, self._t(x)), self._duration)
        if d["kind"] == "seek":
            self.seek_requested.emit(t)
            return
        s = d["span"]
        if d["kind"] == "move":
            length = s[1] - s[0]
            start = min(max(0.0, snap(self._t(x) - d["grab"])), snap(self._duration - length))
            s[0], s[1] = start, round(start + length, 1)
        elif d["kind"] == "start":
            s[0] = min(max(0.0, snap(t)), round(s[1] - MIN_LEN, 1))
        else:
            s[1] = max(round(s[0] + MIN_LEN, 1), min(self._duration, snap(t)))
        self._invalidate()

    def mouseReleaseEvent(self, e):
        d, self._drag = self._drag, None
        if d and d["kind"] != "seek" and tuple(d["span"]) != d["orig"]:
            self._commit()

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton and self._editable and self._duration > 0 and self._hit(e.position().x()) is None:
            self._drag = None
            self.add_span(self._t(e.position().x()))

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self._editable and self._sel is not None:
            self.remove_selected()
            e.accept()
        else:
            super().keyPressEvent(e)
