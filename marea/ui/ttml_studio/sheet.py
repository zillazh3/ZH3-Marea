"""The lyric sheet beside the timeline: the song read top to bottom, one row per line, backing voices under their line.

Like the timeline it only draws and reports; the page applies every change through the `Session`.
"""
from PySide6.QtCore import QRect, QSize, QTimer, Qt, Signal
from PySide6.QtGui import QBrush, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeWidget,
    QTreeWidgetItem,
)

from marea.lab.align_job import verse_labels
from marea.ui import lang, theme
from marea.ui.ttml_studio.timeline import fmt_clock, lane_color, line_tag, reasons, severity, severity_color

ID, WHY, LEVEL = Qt.UserRole, Qt.UserRole + 1, Qt.UserRole + 2
NUM, TEXT, TIME, FLAG = range(4)


class _TextDelegate(QStyledItemDelegate):
    """A flagged line shows why under its text, in the severity color."""

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        line = QFontMetrics(option.font).height()
        return QSize(size.width(), line * (2 if index.data(WHY) else 1) + 2 * theme.SPACE[1] + 4)

    def paint(self, p: QPainter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text, opt.text = opt.text, ""
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem, opt, p, opt.widget)  # background and selection from the theme
        p.save()
        fm = QFontMetrics(opt.font)
        why = index.data(WHY)
        rect = opt.rect.adjusted(theme.SPACE[1], 0, -theme.SPACE[1], 0)
        top = rect.top() + (rect.height() - fm.height() * (2 if why else 1)) // 2
        p.setFont(opt.font)
        p.setPen(theme.qc(theme.current.text))
        p.drawText(QRect(rect.left(), top, rect.width(), fm.height()), Qt.AlignVCenter, fm.elidedText(text, Qt.ElideRight, rect.width()))
        if why:
            font = opt.font
            font.setPixelSize(theme.FONT_SIZES["xs"])
            p.setFont(font)
            p.setPen(theme.qc(severity_color(index.data(LEVEL))))
            p.drawText(QRect(rect.left(), top + fm.height(), rect.width(), fm.height()), Qt.AlignVCenter,
                       QFontMetrics(font).elidedText(why, Qt.ElideRight, rect.width()))
        p.restore()


class LyricSheet(QTreeWidget):
    picked = Signal(list, str)  # selected line ids, current one
    text_edited = Signal(str, str)
    play_requested = Signal(str)
    context_requested = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("LyricSheet")
        self.setColumnCount(4)
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setItemsExpandable(False)
        self.setIndentation(theme.SPACE[4])
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditKeyPressed)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.setMinimumWidth(260)
        header = self.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(NUM, QHeaderView.Fixed)
        header.setSectionResizeMode(TEXT, QHeaderView.Stretch)
        header.setSectionResizeMode(TIME, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(FLAG, QHeaderView.Fixed)
        self.setColumnWidth(NUM, 66)
        self.setColumnWidth(FLAG, 22)
        self.setItemDelegateForColumn(TEXT, _TextDelegate(self))
        self._items: dict[str, QTreeWidgetItem] = {}
        self._playing = ""
        self._spans: list[tuple[int, int, str]] = []
        self.itemSelectionChanged.connect(self._selection)
        self.itemChanged.connect(self._changed)
        self.itemDoubleClicked.connect(self._double_clicked)
        self.customContextMenuRequested.connect(self._context)
        lang.bind(self, "studio.sheet.aria", "setAccessibleName")

    def fill(self, session):
        """Rebuild from the session, keeping the scroll position."""
        scroll = self.verticalScrollBar().value()
        self.blockSignals(True)
        self.clear()
        self._items, self._playing = {}, ""
        if session is not None:
            lines = sorted(session.alignment.lines, key=lambda l: (l.start, l.end, l.id))
            issues, labels = session.review_issues(), verse_labels(lines)
            self._spans = [(l.start, l.end, l.id) for l in lines if not l.bg]
            for line in sorted(lines, key=lambda l: l.bg):  # every main row exists before its backing rows
                parent = self._items.get(line.ref.get("parent", "")) if line.bg else None
                item = QTreeWidgetItem()
                self._fill_item(item, line, labels.get(line.id, ""), issues.get(line.id))
                if parent is not None:
                    parent.addChild(item)
                else:  # keep time order among the top-level rows
                    at = next((i for i in range(self.topLevelItemCount())
                               if self.topLevelItem(i).data(TIME, Qt.UserRole) > line.start), self.topLevelItemCount())
                    self.insertTopLevelItem(at, item)
                self._items[line.id] = item
        self.expandAll()
        self.blockSignals(False)
        self.verticalScrollBar().setValue(scroll)

    def _fill_item(self, item, line, label: str, issues):
        t, tag = theme.current, line_tag(line)
        level = severity(issues)
        item.setFlags(item.flags() | Qt.ItemIsEditable)
        item.setData(NUM, ID, line.id)
        item.setData(TIME, Qt.UserRole, line.start)
        item.setText(NUM, label)
        item.setIcon(NUM, theme.icon(f"studio-tag-{tag}", lane_color(tag), 16))
        item.setText(TEXT, line.text)
        item.setText(TIME, fmt_clock(line.start))
        item.setForeground(TIME, QBrush(theme.qc(t.text_muted)))
        item.setForeground(NUM, QBrush(theme.qc(t.text_muted)))
        why = reasons(issues)
        item.setData(TEXT, WHY, why)
        item.setData(TEXT, LEVEL, level)
        if level:
            item.setIcon(FLAG, theme.icon(f"studio-{level}", severity_color(level), 16))
        spoken = " ".join(filter(None, (label, lang.t(f"studio.tag.{tag}"), line.text, fmt_clock(line.start), why)))
        item.setData(TEXT, Qt.AccessibleTextRole, spoken)
        for column in range(4):
            item.setToolTip(column, why or lang.t(f"studio.tag.{tag}"))

    def item_for(self, uid: str):
        return self._items.get(uid)

    def ids(self) -> list[str]:
        """Line ids top to bottom."""
        out = []
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            out.append(top.data(NUM, ID))
            out.extend(top.child(k).data(NUM, ID) for k in range(top.childCount()))
        return out

    def sync(self, ids: list[str], primary: str):
        """Show the timeline's selection without reporting it back."""
        self.blockSignals(True)
        self.clearSelection()
        current = self._items.get(primary)
        if current is not None:
            self.setCurrentItem(current, TEXT)
            self.scrollToItem(current)
        for uid in ids:
            if uid in self._items:
                self._items[uid].setSelected(True)
        self.blockSignals(False)

    def set_playing(self, ms: float):
        """Mark the line under the playhead."""
        uid = next((i for s, e, i in self._spans if s <= ms < e), "")
        if uid == self._playing:
            return
        veil = theme.qc(theme.current.accent)
        veil.setAlpha(48)
        self.blockSignals(True)
        for key, brush in ((self._playing, QBrush()), (uid, QBrush(veil))):
            if key in self._items:
                for column in range(4):
                    self._items[key].setBackground(column, brush)
        self.blockSignals(False)
        self._playing = uid
        if uid in self._items:
            self.scrollToItem(self._items[uid])

    def edit_text(self, uid: str):
        item = self._items.get(uid)
        if item is not None:
            self.setFocus()
            self.scrollToItem(item)
            self.editItem(item, TEXT)

    def _selection(self):
        ids = [i.data(NUM, ID) for i in self.selectedItems()]
        current = self.currentItem()
        primary = current.data(NUM, ID) if current is not None and current.isSelected() else (ids[0] if ids else "")
        self.picked.emit(ids, primary)

    def _changed(self, item, column):
        if column == TEXT:
            uid, text = item.data(NUM, ID), item.text(TEXT)
            QTimer.singleShot(0, lambda: self.text_edited.emit(uid, text))  # the rebuild must not delete the row mid-commit

    def _double_clicked(self, item, column):
        if column == TEXT:
            self.editItem(item, TEXT)
        else:
            self.play_requested.emit(item.data(NUM, ID))

    def _context(self, pos):
        item = self.itemAt(pos)
        if item is not None:
            if not item.isSelected():
                self.setCurrentItem(item, TEXT)
            self.context_requested.emit(item.data(NUM, ID), self.viewport().mapToGlobal(pos))

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self.topLevelItemCount():
            p = QPainter(self.viewport())
            p.setPen(theme.qc(theme.current.text_muted))
            p.drawText(self.viewport().rect().adjusted(16, 16, -16, -16), Qt.AlignCenter | Qt.TextWordWrap, lang.t("studio.sheet.empty"))

    def drawBranches(self, painter, rect, index):
        pass  # the indent alone shows that a backing voice hangs from the line above

    def edit(self, index, trigger, event):
        return index.column() == TEXT and super().edit(index, trigger, event)
