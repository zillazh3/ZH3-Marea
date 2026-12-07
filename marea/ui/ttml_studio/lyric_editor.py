"""The lyrics box of the first step, with a gutter: verse numbers, each line's tag and a warning where a tag looks wrong."""
import difflib
import re

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QKeySequence, QPainter, QPen, QShortcut, QTextCursor
from PySide6.QtWidgets import QMenu, QPlainTextEdit, QToolTip, QWidget

from marea.lab.align_job import TAGS
from marea.ui import lang, theme
from marea.ui.ttml_studio.timeline import lane_color

LEADING_TAG = re.compile(r"^(\s*)\((lead|backing|feat|harmony)\)\s*", re.I)
_ANY_LEADING = re.compile(r"^\s*\(([A-Za-z]+)\)\s*\S")
_INLINE = re.compile(r"\([^()]+\)")
GUTTER_W = 78


def gutter_rows(lines: list[str]) -> list[tuple[str, str, str]]:
    """(verse label, tag, warning) for each text line; blank lines are ("", "", "")."""
    out, number, letters = [], 0, 0
    for text in lines:
        if not text.strip():
            out.append(("", "", ""))
            continue
        m = LEADING_TAG.match(text)
        tag = m.group(2).lower() if m and text[m.end():].strip() else ""
        rest = text[m.end():] if tag else text
        warning = ""
        if tag in ("backing", "harmony"):
            letters += 1
            label = f"{number}{chr(96 + min(letters, 26))}" if number else "–"
            if not number:
                warning = lang.t("studio.gutter.noMain")
        else:
            number, letters = number + 1, 0
            label = str(number)
            odd = None if tag else _ANY_LEADING.match(text)
            close = difflib.get_close_matches(odd.group(1).lower(), TAGS, 1, 0.7) if odd else []
            if close:
                warning = lang.t("studio.gutter.typo", tag=close[0])
            elif _INLINE.search(rest):
                warning = lang.t("studio.gutter.inline")
        out.append((label, tag, warning))
    return out


class _Gutter(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, e):
        self.editor.paint_gutter(self, e)

    def mousePressEvent(self, e):
        self.editor.tag_menu(e.position().toPoint().y(), e.globalPosition().toPoint())

    def event(self, e):
        if e.type() == QEvent.ToolTip:
            row = self.editor.row_at(e.pos().y())
            tip = "" if row is None else row[2] or ("" if self.editor.isReadOnly() or not row[0] else lang.t("studio.gutter.tip"))
            QToolTip.showText(e.globalPos(), tip, self) if tip else QToolTip.hideText()
            return True
        return super().event(e)


class LyricEditor(QPlainTextEdit):
    tag_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[tuple[str, str, str]] = []
        self.gutter = _Gutter(self)
        self.setViewportMargins(GUTTER_W, 0, 0, 0)
        self.textChanged.connect(self.reread)
        self.updateRequest.connect(self._scrolled)
        lang.signals.changed.connect(self.reread)
        for i, tag in enumerate(TAGS):
            QShortcut(QKeySequence(f"Alt+{i + 1}"), self, lambda t=tag: self.tag_requested.emit(t)).setContext(Qt.WidgetShortcut)
        self.reread()

    def reread(self):
        self.rows = gutter_rows(self.toPlainText().split("\n"))
        self.gutter.update()

    def _scrolled(self, rect, dy):
        self.gutter.scroll(0, dy) if dy else self.gutter.update(0, rect.y(), GUTTER_W, rect.height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        r = self.contentsRect()
        self.gutter.setGeometry(QRect(r.left(), r.top(), GUTTER_W, r.height()))

    def _blocks(self):
        """(block, top, height) of the text lines in view, in gutter coordinates."""
        block, offset = self.firstVisibleBlock(), self.viewport().y() - self.gutter.y()
        while block.isValid():
            geo = self.blockBoundingGeometry(block).translated(self.contentOffset())
            if geo.top() > self.viewport().height():
                break
            yield block, int(geo.top()) + offset, int(geo.height())
            block = block.next()

    def row_at(self, y: int):
        return next((self.rows[b.blockNumber()] for b, top, h in self._blocks()
                     if top <= y < top + h and b.blockNumber() < len(self.rows)), None)

    def paint_gutter(self, gutter, event):
        t, p, dpr = theme.current, QPainter(gutter), self.devicePixelRatioF()
        line_h = self.fontMetrics().height()
        p.setFont(self.font())
        for block, top, height in self._blocks():
            n = block.blockNumber()
            if n >= len(self.rows):
                continue
            label, tag, warning = self.rows[n]
            if not label:  # stanza break
                p.setPen(QPen(theme.qc(t.border), 1))
                p.drawLine(18, top + height // 2, GUTTER_W - 6, top + height // 2)
                continue
            if warning:
                p.drawPixmap(4, top + (line_h - 14) // 2, theme.icon_pixmap("studio-warn", t.warn, 14, dpr))
            p.setPen(theme.qc(t.text_muted))
            p.drawText(QRect(18, top, GUTTER_W - 42, line_h), Qt.AlignRight | Qt.AlignVCenter, label)
            if tag:
                p.drawPixmap(GUTTER_W - 20, top + (line_h - 14) // 2,
                             theme.icon_pixmap(f"studio-tag-{tag}", lane_color(tag), 14, dpr))

    def tag_menu(self, y: int, pos: QPoint):
        if self.isReadOnly():
            return
        for block, top, height in self._blocks():
            if top <= y < top + height and block.text().strip():
                self.setTextCursor(QTextCursor(block))
                menu = QMenu(self)
                for i, tag in enumerate(TAGS):
                    act = menu.addAction(theme.icon(f"studio-tag-{tag}", lane_color(tag), 16), f"({tag})\tAlt+{i + 1}")
                    act.triggered.connect(lambda _=False, t=tag: self.tag_requested.emit(t))
                menu.exec(pos)
                return
