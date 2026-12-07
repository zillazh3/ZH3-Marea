"""Audacity-style timeline for the TTML Studio: a ruler, the waveform and one lane per line tag with a clip for every line.

The widget only draws and reports gestures (select, trim, move, seek, range); the page applies them through the `Session`.
"""
import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QTimer, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QToolTip, QWidget

from marea.audio import local
from marea.lab.align_job import TAGS, tag_of, verse_labels
from marea.ui import lang, theme

RULER_H, WAVE_H, LANE_H, GAP, HEAD_W = 22, 76, 34, 14, 96  # the gap is where a backing voice's link to its line shows
RAIL_H = 16  # warning markers
TOP = RULER_H + RAIL_H
MAX_WAVE_H = 200
PEAK_MS = 10
SNAP_MS = 10
EDGE_PX = 6
MIN_CLIP_MS = 50
STEPS = [100, 200, 500, 1000, 2000, 5000, 10000, 30000, 60000]
LANE_COLORS = {"lead": "accent", "backing": "accent2", "harmony": "ok"}
FEAT_COLOR = {"dark": "#FFB454", "light": "#A85200"}  # amber: the theme's accent_icon equals the lead blue on light, so feat needs its own hue


HARMONY_COLOR = {"dark": "#3DDC97", "light": "#0B7A50"}


def lane_color(tag: str) -> str:
    t = theme.current
    if tag == "feat":
        return FEAT_COLOR[t.name]
    return HARMONY_COLOR[t.name] if tag == "harmony" else getattr(t, LANE_COLORS[tag])


def line_tag(line) -> str:
    """The lane a line lives in: its tag, or lead for plain and unclassified lines."""
    return tag_of({"role": line.role, "agent": line.agent, "bg": line.bg}) or "lead"


def _luminance(c: QColor) -> float:
    def lin(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(c.red()) + 0.7152 * lin(c.green()) + 0.0722 * lin(c.blue())


def _ink(fill: QColor) -> QColor:
    """Black or white text, whichever has the higher WCAG contrast on `fill`."""
    lum = _luminance(fill)
    return QColor("#101018") if (lum + 0.05) / 0.05 > 1.05 / (lum + 0.05) else QColor("#FFFFFF")


def severity(issues) -> str:
    """"block", "warn" or "" for a line's [(kind, severity)] list."""
    return "" if not issues else "block" if any(s == "block" for _, s in issues) else "warn"


def severity_color(level: str) -> str:
    return theme.current.danger if level == "block" else theme.current.warn


def reasons(issues) -> str:
    """"Blocks export: undecided · approximate timing": the level in words, so color is never the only signal."""
    level = severity(issues)
    return f"{lang.t(f'studio.issue.{level}')}: {', '.join(lang.t(f'studio.issue.{k}') for k, _ in issues)}" if level else ""


def fmt_clock(ms: float) -> str:
    return f"{int(ms // 60000)}:{ms % 60000 / 1000:05.2f}"


def fmt_ruler(ms: float, step: int) -> str:
    """Ruler labels drop the fractions when the ticks are whole seconds apart."""
    return f"{int(ms // 60000)}:{int(ms % 60000 // 1000):02d}" if step >= 1000 else fmt_clock(ms)


def compute_peaks(samples) -> tuple[np.ndarray, np.ndarray]:
    """(peak, rms) per PEAK_MS bin. Heavy for a whole song, so the page runs it on a worker thread."""
    empty = np.zeros(0, np.float32)
    if samples is None or not len(samples):
        return empty, empty
    per = round(local.RATE * PEAK_MS / 1000)
    m = np.abs(samples).max(axis=1) if samples.ndim > 1 else np.abs(samples)
    n = len(m) // per * per
    if not n:
        return empty, empty
    bins = m[:n].reshape(-1, per)
    return bins.max(axis=1), np.sqrt((bins ** 2).mean(axis=1))


class StudioTimeline(QWidget):
    seek_requested = Signal(float)
    range_changed = Signal(object)  # (start_ms, end_ms) or None
    clip_selected = Signal(str)
    clip_trimmed = Signal(str, int, int)
    clip_moved = Signal(str, int)  # id, delta ms
    clip_context = Signal(str, object)  # id, global QPoint
    clip_play = Signal(str)
    view_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("StudioTimeline")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setAccessibleName(lang.t("studio.timeline.aria"))
        self.session = None
        self._peaks = np.zeros(0, np.float32)
        self._duration = 1.0
        self._view = [0.0, 20000.0]
        self._sel, self._playhead, self._range = "", None, None
        self._multi: set[str] = set()  # clips picked with Ctrl+click, besides the primary one
        self._issues: dict = {}
        self._labels: dict = {}
        self._drag = None
        self._rows: dict[str, tuple[int, int]] = {}  # tag -> (first sub-row, sub-row count)
        self._layer: dict[str, int] = {}
        self._rms = np.zeros(0, np.float32)
        self._flash = ""
        self._static: QPixmap | None = None  # ruler + wave + lanes, drawn once; playback only moves the cursor over it
        self._back: QPixmap | None = None  # ruler + wave alone: a clip drag redraws the lanes over it
        self._back_key: tuple | None = None
        theme.signals.changed.connect(self._invalidate)
        lang.signals.changed.connect(self._retitle)
        self._retitle()
        self.setMinimumHeight(TOP + WAVE_H + 4 * (LANE_H + GAP) + 8)

    def _retitle(self):
        self.setAccessibleName(lang.t("studio.timeline.aria"))
        self._invalidate()

    def _invalidate(self):
        """Everything but the playhead and the focus ring changed: redraw the cached layer on the next paint."""
        self._static = None
        self.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._static = None

    # ---- data ----
    def set_session(self, session):
        self.session = session
        self._duration = max(1.0, float(session.alignment.duration_ms))
        self._view = [0.0, min(self._duration, 20000.0)]
        self.refresh()

    def set_samples(self, samples):
        self.set_peaks(*compute_peaks(samples), len(samples) / local.RATE * 1000.0 if samples is not None and len(samples) else 0.0)

    def set_peaks(self, peaks, rms, duration_ms: float = 0.0):
        self._peaks, self._rms = peaks, rms
        self._duration = max(self._duration, duration_ms)
        self._back_key = None
        self._invalidate()

    def refresh(self, issues: dict | None = None):
        if issues is None:
            issues = self.session.review_issues() if self.session else {}
        self._issues = issues
        self._labels = verse_labels(self.session.alignment.lines) if self.session else {}
        if self.session:
            have = {l.id for l in self.session.alignment.lines}
            self._multi &= have
        counts, self._layer, ends = {tag: 1 for tag in TAGS}, {}, {tag: [] for tag in TAGS}
        if self.session:  # clips of one tag that overlap in time get their own sub-row
            for line in sorted(self.session.alignment.lines, key=lambda l: (l.start, l.end)):
                tag = line_tag(line)
                row = next((i for i, end in enumerate(ends[tag]) if end <= line.start), len(ends[tag]))
                if row == len(ends[tag]):
                    ends[tag].append(0)
                ends[tag][row] = line.end
                self._layer[line.id] = row
                counts[tag] = max(counts[tag], row + 1)
        self._rows, first = {}, 0
        for tag in TAGS:
            self._rows[tag] = (first, counts[tag])
            first += counts[tag]
        self.setMinimumHeight(TOP + WAVE_H + first * (LANE_H + GAP) + 8)
        self._invalidate()

    # ---- view ----
    @property
    def view(self) -> tuple[float, float]:
        return self._view[0], self._view[1]

    @property
    def selected(self) -> str:
        return self._sel

    @property
    def selection(self):
        return self._range

    @property
    def selected_ids(self) -> list[str]:
        """Every picked clip, in time order."""
        picked = self._multi | ({self._sel} if self._sel else set())
        return [l.id for l in self._ordered() if l.id in picked]

    def set_selection(self, ids: list[str], primary: str = ""):
        self._sel = primary or (ids[0] if ids else "")
        self._multi = set(ids) - {self._sel}
        self.describe()
        self._invalidate()

    def select(self, uid: str, center: bool = False):
        self._sel, self._multi = uid, set()
        found = self.session.find(uid) if (self.session and uid) else None
        if found and center:
            self.ensure_visible((found[1].start + found[1].end) / 2, center=True)
        self.describe()
        self._invalidate()

    def _playhead_x(self):
        return None if self._playhead is None else self._x(self._playhead)

    def set_playhead(self, ms):
        old = self._playhead_x()
        self._playhead = ms
        if ms is not None and not self._drag:
            self.ensure_visible(ms)  # scrolling invalidates the whole layer; plain playback does not
        for x in (old, self._playhead_x()):
            if x is not None:
                self.update(QRect(int(x) - 3, 0, 7, self.height()))

    def set_range(self, rng):
        self._range = rng
        self._invalidate()

    def _span(self) -> float:
        return self._view[1] - self._view[0]

    def _x(self, ms: float) -> float:
        return HEAD_W + (ms - self._view[0]) / self._span() * max(1, self.width() - HEAD_W)

    def _ms(self, x: float) -> float:
        return self._view[0] + (x - HEAD_W) / max(1, self.width() - HEAD_W) * self._span()

    def _snap(self, ms: float) -> int:
        return int(round(ms / SNAP_MS) * SNAP_MS)

    def _set_view(self, a: float, span: float):
        span = min(self._duration, max(500.0, span))
        a = min(max(0.0, a), max(0.0, self._duration - span))
        self._view = [a, a + span]
        self.view_changed.emit()
        self._invalidate()

    def zoom(self, factor: float, anchor_ms: float | None = None):
        span = self._span()
        anchor = (self._view[0] + span / 2) if anchor_ms is None else anchor_ms
        frac = (anchor - self._view[0]) / span
        new = min(self._duration, max(500.0, span * factor))
        self._set_view(anchor - frac * new, new)

    def pan(self, delta_ms: float):
        self._set_view(self._view[0] + delta_ms, self._span())

    def fit(self):
        self._set_view(0.0, self._duration)

    def ensure_visible(self, ms: float, center: bool = False):
        a, b = self._view
        if center or ms < a or ms > b - self._span() * 0.05:
            self._set_view(ms - self._span() * (0.5 if center else 0.1), self._span())

    # ---- geometry ----
    def _wave_h(self) -> int:
        """The waveform takes whatever height the lanes leave, so a tall window shows a bigger wave instead of empty space."""
        rows = sum(count for _, count in self._rows.values())
        return int(min(MAX_WAVE_H, max(WAVE_H, self.height() - TOP - rows * (LANE_H + GAP) - GAP - 8)))

    def _lane_top(self, tag: str, layer: int = 0) -> float:
        return TOP + self._wave_h() + GAP + (self._rows[tag][0] + layer) * (LANE_H + GAP)

    def _clip_rect(self, line, start=None, end=None) -> QRectF:
        s, e = (line.start if start is None else start), (line.end if end is None else end)
        x0, x1 = self._x(s), self._x(e)
        return QRectF(x0, self._lane_top(line_tag(line), self._layer.get(line.id, 0)), max(3.0, x1 - x0), LANE_H)

    def clip_at(self, x: float, y: float):
        """(line, zone) under the point; zone is "start", "end" or "body"."""
        if not self.session or x < HEAD_W:
            return None
        for line in reversed(self.session.alignment.lines):
            r = self._clip_rect(line)
            if r.adjusted(-2, 0, 2, 0).contains(x, y):
                if r.width() > 3 * EDGE_PX and abs(x - r.left()) <= EDGE_PX:
                    return line, "start"
                if r.width() > 3 * EDGE_PX and abs(x - r.right()) <= EDGE_PX:
                    return line, "end"
                return line, "body"
        return None

    # ---- paint ----
    def paintEvent(self, _):
        t = theme.current
        w, h, dpr = self.width(), self.height(), self.devicePixelRatioF()
        if self._static is None or self._static.deviceIndependentSize().toSize() != self.size() or self._static.devicePixelRatio() != dpr:
            pix = QPixmap(round(w * dpr), round(h * dpr))
            pix.setDevicePixelRatio(dpr)
            pix.fill(Qt.transparent)
            sp = QPainter(pix)
            sp.setRenderHint(QPainter.Antialiasing)
            self._paint_static(sp, t, w, h)
            sp.end()
            self._static = pix
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.drawPixmap(0, 0, self._static)
        x = self._playhead_x()
        if x is not None and HEAD_W <= x <= w:
            p.setPen(QPen(theme.qc(t.text), 1.5))
            p.drawLine(QPointF(x, 0), QPointF(x, h))
        if self.hasFocus():
            p.setPen(QPen(theme.qc(t.accent_icon), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(1, 1, w - 2, h - 2), theme.RADIUS["control"], theme.RADIUS["control"])

    def _backdrop(self, t, w, h, font) -> QPixmap:
        dpr = self.devicePixelRatioF()
        key = (w, h, dpr, *self._view, self._wave_h(), t)
        if key != self._back_key:
            pix = QPixmap(round(w * dpr), round(h * dpr))
            pix.setDevicePixelRatio(dpr)
            pix.fill(Qt.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.Antialiasing)
            p.fillRect(QRect(0, 0, w, h), theme.qc(t.surface))
            p.setFont(font)
            self._paint_ruler(p, t, w)
            self._paint_wave(p, t, w)
            p.end()
            self._back, self._back_key = pix, key
        return self._back

    def _paint_static(self, p, t, w, h):
        font = QFont(theme.FAMILY)
        font.setPixelSize(theme.FONT_SIZES["xs"])
        p.drawPixmap(0, 0, self._backdrop(t, w, h, font))
        p.setFont(font)
        self._paint_lanes(p, t, w)
        self._paint_rail(p, t, w)
        if self._range:
            a, b = self._x(self._range[0]), self._x(self._range[1])
            veil = theme.qc(t.accent)
            veil.setAlpha(46)
            p.fillRect(QRectF(a, RULER_H, b - a, h - RULER_H), veil)
            p.setPen(QPen(theme.qc(t.accent_icon), 1))
            p.drawLine(QPointF(a, RULER_H), QPointF(a, h))
            p.drawLine(QPointF(b, RULER_H), QPointF(b, h))

    def _paint_ruler(self, p, t, w):
        step = next((s for s in STEPS if s / self._span() * (w - HEAD_W) >= 96), STEPS[-1])
        p.setPen(theme.qc(t.text_faint))
        first = int(self._view[0] // step) * step
        ms = first
        while ms <= self._view[1] + step:
            x = self._x(ms)
            if x >= HEAD_W:
                p.drawLine(QPointF(x, RULER_H - 6), QPointF(x, RULER_H))
                p.drawText(QPointF(x + 4, RULER_H - 8), fmt_ruler(ms, step))
            ms += step

    def _paint_wave(self, p, t, w):
        wave_h = self._wave_h()
        mid = TOP + wave_h / 2
        p.setPen(theme.qc(t.border))
        p.drawLine(QPointF(HEAD_W, mid), QPointF(w, mid))
        n = len(self._peaks)
        if not n:
            return
        cols, room = max(1, w - HEAD_W), wave_h / 2 - 3
        p.setRenderHint(QPainter.Antialiasing, False)
        edges = np.floor((self._view[0] + np.arange(cols + 1) * self._span() / cols) / PEAK_MS).astype(np.int64)
        start = np.clip(edges[:-1], 0, n - 1)
        end = np.clip(np.maximum(edges[1:], start + 1), 0, n)
        # one reduceat call per curve: even entries of the interleaved (start, end) indices are the real per-column ranges
        idx = np.empty(cols * 2, np.int64)
        idx[0::2], idx[1::2] = start, end
        xs = HEAD_W + np.arange(cols) + 0.5
        visible = edges[:-1] < n
        for data, color in ((self._peaks, t.text_faint), (self._rms, t.text_muted)):
            amp = np.minimum(1.0, np.maximum.reduceat(np.append(data, 0.0), idx)[0::2]) ** 0.6 * room
            x, a = xs[visible], amp[visible]
            if not len(x):
                continue
            # one filled outline per curve instead of a line per pixel column: same look, a fraction of the cost
            p.setPen(Qt.NoPen)
            p.setBrush(theme.qc(color))
            p.drawPolygon(QPolygonF([QPointF(*pt) for pt in np.concatenate([np.column_stack([x, mid - a]), np.column_stack([x, mid + a])[::-1]])]))
        p.setBrush(Qt.NoBrush)
        p.setPen(Qt.NoPen)
        p.setRenderHint(QPainter.Antialiasing, True)

    def _paint_lanes(self, p, t, w):
        small = QFont(theme.FAMILY)
        small.setPixelSize(theme.FONT_SIZES["xs"])
        small.setWeight(QFont.DemiBold)
        for i, tag in enumerate(TAGS):
            first, count = self._rows[tag]
            y0 = self._lane_top(tag)
            lane = QRectF(HEAD_W, y0 - GAP / 2, w - HEAD_W, count * (LANE_H + GAP))
            p.fillRect(lane, QColor(255, 255, 255, 18 if i % 2 else 8) if t.name == "dark" else QColor(14, 13, 26, 18 if i % 2 else 8))
            p.setPen(QPen(theme.qc(t.border), 1))
            p.drawLine(QPointF(0, lane.top()), QPointF(w, lane.top()))
            p.drawPixmap(10, int(y0 + (LANE_H - 20) / 2), theme.icon_pixmap(f"studio-tag-{tag}", lane_color(tag), 20, self.devicePixelRatioF()))
            p.setFont(small)
            p.setPen(theme.qc(lane_color(tag)))
            p.drawText(QRectF(36, y0, HEAD_W - 40, LANE_H), Qt.AlignVCenter | Qt.AlignLeft, tag)  # tags are English everywhere
        if not self.session:
            return
        self._paint_overlaps(p, t, w)
        self._paint_links(p, t, w)
        picked = self._multi | {self._sel}
        for line in self.session.alignment.lines:
            rect = self._shown_rect(line)
            if rect.right() < HEAD_W or rect.left() > w:
                continue
            rect = rect.intersected(QRectF(HEAD_W, 0, w - HEAD_W, self.height()))
            tag = line_tag(line)
            fill = theme.qc(lane_color(tag))
            fill.setAlpha(255 if line.id in picked else 232)
            level = severity(self._issues.get(line.id))
            rejected = line.id == self._flash
            edge = (theme.qc(t.danger) if rejected else theme.qc(t.text) if line.id in picked
                    else theme.qc(severity_color(level)) if level else QColor(0, 0, 0, 0))
            p.setPen(QPen(edge, 3 if rejected else 2))
            p.setBrush(fill)
            body = rect.adjusted(0, 1, 0, -1)
            radius = body.height() / 2 if tag == "backing" else 5  # a pill for backing: shape, not only color, tells the lanes apart
            p.drawRoundedRect(body, radius, radius)
            if tag == "harmony":
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(QColor(255, 255, 255, 70) if _luminance(fill) < 0.3 else QColor(0, 0, 0, 55), Qt.BDiagPattern))
                p.drawRoundedRect(body, radius, radius)
            p.setPen(QPen(_ink(fill)))
            if rect.width() > 18:
                text = f"{self._labels.get(line.id, '')}  {line.text}"
                p.drawText(rect.adjusted(9 if tag == "backing" else 7, 0, -4, 0), Qt.AlignVCenter | Qt.AlignLeft,
                           p.fontMetrics().elidedText(text, Qt.ElideRight, int(rect.width() - 11)))
            if line.id == self._sel and rect.width() > 3 * EDGE_PX:  # trim handles
                p.setPen(QPen(_ink(fill), 2, Qt.SolidLine, Qt.RoundCap))
                for x in (rect.left() + 3, rect.right() - 3):
                    p.drawLine(QPointF(x, rect.center().y() - 6), QPointF(x, rect.center().y() + 6))
            if level and rect.width() > 14:  # corner badge on the clip's top edge
                badge = QPointF(rect.right() - 14, rect.top() - 7)
                p.setPen(Qt.NoPen)
                p.setBrush(theme.qc(t.bg))
                p.drawEllipse(QRectF(badge.x() - 1, badge.y() - 1, 15, 15))
                p.drawPixmap(badge, theme.icon_pixmap(f"studio-{level}", severity_color(level), 13, self.devicePixelRatioF()))

    def _shown_rect(self, line) -> QRectF:
        drag = self._drag if self._drag and self._drag["id"] == line.id else None
        return self._clip_rect(line, drag["start"], drag["end"]) if drag else self._clip_rect(line)

    def _paint_overlaps(self, p, t, w):
        """Hatch where two voices are heard, in the backing lane: a place that may be missing a backing line."""
        top, count = self._lane_top("backing"), self._rows["backing"][1]
        color = theme.qc(lane_color("backing"))
        color.setAlpha(120)
        for region in self.session.alignment.source_lyrics.get("overlaps") or []:
            x0, x1 = max(HEAD_W, self._x(region["start"])), min(w, self._x(region["end"]))
            if x1 > x0:
                p.fillRect(QRectF(x0, top, x1 - x0, count * (LANE_H + GAP) - GAP), QBrush(color, Qt.BDiagPattern))

    def _paint_links(self, p, t, w):
        """A curve from each backing voice to its line: the dot marks where on the line it comes in, the bar how long it runs."""
        by_id = {l.id: l for l in self.session.alignment.lines}
        picked = self._multi | {self._sel}
        p.save()
        p.setClipRect(QRectF(HEAD_W, TOP, w - HEAD_W, self.height() - TOP))
        for line in self.session.alignment.lines:
            parent = by_id.get(line.ref.get("parent", "")) if line.bg else None
            if parent is None:
                continue
            child, host = self._shown_rect(line), self._shown_rect(parent)
            if max(child.right(), host.right()) < HEAD_W or min(child.left(), host.left()) > w:
                continue
            strong = line.id in picked or parent.id in picked
            color = theme.qc(lane_color(line_tag(line)))
            color.setAlpha(255 if strong else 150)
            below = child.top() > host.top()
            x0 = min(max(child.left(), host.left() + 4), host.right() - 4)
            start = QPointF(x0, host.bottom() if below else host.top())
            end = QPointF(child.left() + min(10.0, child.width() / 2), child.top() if below else child.bottom())
            path = QPainterPath(start)
            mid = (start.y() + end.y()) / 2
            path.cubicTo(QPointF(start.x(), mid), QPointF(end.x(), mid), end)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(color, 2.5 if strong else 1.5))
            p.drawPath(path)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawEllipse(start, 3.5 if strong else 2.5, 3.5 if strong else 2.5)
            span_end = min(host.right(), max(child.right(), x0 + 4))
            p.drawRoundedRect(QRectF(x0, start.y() + (1 if below else -4), max(4.0, span_end - x0), 3), 1.5, 1.5)
        p.restore()

    def _markers(self) -> list[tuple[float, str]]:
        """(x, line id) of the warning markers in view; blocking ones last so they draw on top."""
        if not self.session:
            return []
        out = [(self._x(l.start), l.id) for l in self.session.alignment.lines if l.id in self._issues]
        return sorted(((x, i) for x, i in out if HEAD_W - 4 <= x <= self.width()), key=lambda m: severity(self._issues[m[1]]) == "block")

    def _paint_rail(self, p, t, w):
        p.setPen(theme.qc(t.text_muted))
        p.drawText(QRectF(10, RULER_H, HEAD_W - 12, RAIL_H), Qt.AlignVCenter | Qt.AlignLeft, lang.t("studio.rail"))
        dpr = self.devicePixelRatioF()
        for x, uid in self._markers():
            level = severity(self._issues[uid])
            p.drawPixmap(QPointF(max(HEAD_W, x), RULER_H + 1), theme.icon_pixmap(f"studio-{level}", severity_color(level), 14, dpr))

    def marker_at(self, x: float, y: float) -> str:
        if not RULER_H <= y < TOP:
            return ""
        return next((uid for mx, uid in reversed(self._markers()) if max(HEAD_W, mx) - 2 <= x <= max(HEAD_W, mx) + 16), "")

    def flash(self, uid: str):
        """Outline a clip in red for a moment: the one a change was refused for."""
        self._flash = uid
        self._invalidate()
        QTimer.singleShot(700, lambda: (setattr(self, "_flash", ""), self._invalidate()))

    # ---- keyboard ----
    def _ordered(self) -> list:
        return sorted(self.session.alignment.lines, key=lambda l: (l.start, l.end, l.id)) if self.session else []

    def step_clip(self, step: int) -> bool:
        """Select the next/previous clip in time order; False when there is none further that way."""
        lines = self._ordered()
        if not lines:
            return False
        ids = [l.id for l in lines]
        if self._sel not in ids:
            idx = 0 if step > 0 else len(ids) - 1
        else:
            idx = ids.index(self._sel) + step
            if not 0 <= idx < len(ids):
                return False
        self.select(ids[idx], center=True)
        self.clip_selected.emit(ids[idx])
        return True

    def _tip_at(self, x: float, y: float) -> str:
        uid = self.marker_at(x, y)
        hit = None if uid else self.clip_at(x, y)
        uid = uid or (hit[0].id if hit else "")
        found = self.session.find(uid) if (self.session and uid) else None
        if not found:
            return ""
        text = f"{self._labels.get(uid, '')}  {found[1].text}"
        why = reasons(self._issues.get(uid))
        return f"{text}\n{why}" if why else text

    def event(self, e):
        if e.type() == QEvent.KeyPress and e.key() in (Qt.Key_Tab, Qt.Key_Backtab) and not (e.modifiers() & (Qt.ControlModifier | Qt.AltModifier)):
            if self.step_clip(-1 if (e.key() == Qt.Key_Backtab or e.modifiers() & Qt.ShiftModifier) else 1):
                return True  # Tab walks the clips; past the last one it leaves the timeline as usual
        if e.type() == QEvent.ToolTip and e.pos().x() < HEAD_W:
            for tag in TAGS:
                top = self._lane_top(tag)
                if top - GAP <= e.pos().y() <= top + self._rows[tag][1] * (LANE_H + GAP):
                    QToolTip.showText(e.globalPos(), f"({tag})  {lang.t(f'studio.tag.{tag}')}  [{TAGS.index(tag) + 1}]", self)
                    return True
        if e.type() == QEvent.ToolTip:
            tip = self._tip_at(e.pos().x(), e.pos().y())
            if tip:
                QToolTip.showText(e.globalPos(), tip, self)
            else:
                QToolTip.hideText()
            return True
        return super().event(e)

    def describe(self):
        """Keep the accessible description in step with the selected clip, since the painted clips are not widgets."""
        found = self.session.find(self._sel) if (self.session and self._sel) else None
        line = found[1] if found and found[0] == "line" else None
        if not line:
            self.setAccessibleDescription("")
            return
        text = lang.t("studio.timeline.selected", text=line.text, tag=line_tag(line), start=fmt_clock(line.start), end=fmt_clock(line.end))
        self.setAccessibleDescription(" ".join(filter(None, (self._labels.get(line.id, ""), text, reasons(self._issues.get(line.id))))))

    # ---- mouse ----
    def wheelEvent(self, e):
        step = e.angleDelta().y() or e.angleDelta().x()
        if e.modifiers() & Qt.ControlModifier:
            self.zoom(0.8 if step > 0 else 1.25, self._ms(e.position().x()))
        else:
            self.pan(self._span() * 0.1 * (-1 if step > 0 else 1))
        e.accept()

    def mousePressEvent(self, e):
        self.setFocus()
        x, y = e.position().x(), e.position().y()
        if e.button() == Qt.RightButton:
            hit = self.clip_at(x, y)
            if hit:
                if hit[0].id not in self._multi:
                    self._multi = set()
                else:
                    self._multi.add(self._sel)
                self._sel = hit[0].id
                self._multi.discard(self._sel)
                self.clip_selected.emit(hit[0].id)
                self._invalidate()
                self.clip_context.emit(hit[0].id, e.globalPosition().toPoint())
            return
        if e.button() != Qt.LeftButton:
            return
        uid = self.marker_at(x, y)
        if uid:
            self.select(uid, center=False)
            self.clip_selected.emit(uid)
            return
        hit = self.clip_at(x, y)
        if hit and y > TOP + self._wave_h():
            line, zone = hit
            if self._range:
                self.set_range(None)
                self.range_changed.emit(None)
            if e.modifiers() & Qt.ControlModifier:  # add to or drop from the selection; no dragging
                picked = set(self.selected_ids) ^ {line.id}
                primary = line.id if line.id in picked else next(iter(picked), "")
                self.set_selection(sorted(picked), primary)
                self.clip_selected.emit(primary)
                return
            if line.id not in self._multi:
                self._multi = set()
            else:
                self._multi.add(self._sel)
                self._multi.discard(line.id)
            self._sel = line.id
            self.describe()
            self.clip_selected.emit(line.id)
            self._drag = {"id": line.id, "zone": zone, "grab": self._ms(x), "orig": (line.start, line.end),
                          "start": line.start, "end": line.end, "moved": False}
            self._invalidate()
            return
        if y > TOP + self._wave_h():  # empty lane space
            self._sel, self._multi = "", set()
            self.describe()
            self.clip_selected.emit("")
        ms = self._snap(max(0.0, min(self._duration, self._ms(x))))
        self._drag = {"id": "", "zone": "range", "grab": ms, "moved": False}
        self._invalidate()

    def mouseMoveEvent(self, e):
        x, y = e.position().x(), e.position().y()
        d = self._drag
        if not d:
            hit = self.clip_at(x, y) if y > TOP + self._wave_h() else None
            self.setCursor(Qt.PointingHandCursor if self.marker_at(x, y) else Qt.SizeHorCursor if hit and hit[1] != "body"
                           else Qt.OpenHandCursor if hit else Qt.ArrowCursor)
            return
        ms = self._ms(x)
        if d["zone"] == "range":
            cur = self._snap(max(0.0, min(self._duration, ms)))
            if abs(x - self._x(d["grab"])) > 3:
                d["moved"] = True
                self.set_range((min(d["grab"], cur), max(d["grab"], cur)))
            return
        o_s, o_e = d["orig"]
        latest_start, earliest_end = o_e - MIN_CLIP_MS, o_s + MIN_CLIP_MS
        if d["zone"] == "start":
            d["start"] = int(min(max(0, self._snap(ms)), latest_start))
        elif d["zone"] == "end":
            d["end"] = int(max(min(self._duration, self._snap(ms)), earliest_end))
        else:
            delta = self._snap(ms - d["grab"])
            delta = max(-o_s, min(int(self._duration) - o_e, delta))
            d["start"], d["end"] = o_s + delta, o_e + delta
        d["moved"] = (d["start"], d["end"]) != d["orig"]
        self.setCursor(Qt.ClosedHandCursor if d["zone"] == "body" else Qt.SizeHorCursor)
        self._invalidate()

    def mouseReleaseEvent(self, e):
        d, self._drag = self._drag, None
        if not d or e.button() != Qt.LeftButton:
            return
        if d["zone"] == "range":
            if d["moved"]:
                self.range_changed.emit(self._range)
            else:  # a click: put the playhead there and drop any selection
                self.set_range(None)
                self.range_changed.emit(None)
                self.seek_requested.emit(float(d["grab"]))
        elif d["moved"]:
            if d["zone"] == "body":
                self.clip_moved.emit(d["id"], d["start"] - d["orig"][0])
            else:
                self.clip_trimmed.emit(d["id"], d["start"], d["end"])
        self._invalidate()

    def mouseDoubleClickEvent(self, e):
        hit = self.clip_at(e.position().x(), e.position().y())
        if hit:
            self.clip_play.emit(hit[0].id)

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.update()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.update()
