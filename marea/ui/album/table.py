"""Table model of the album's tracks: order is what the user set (drag a row to move it), nothing is ever re-sorted by itself."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QByteArray, QMimeData, QModelIndex, QRectF, Qt, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QComboBox, QStyle, QStyledItemDelegate

from marea.album.model import AlbumProject, AlbumTrack
from marea.presets.look import MODES, TrackLook
from marea.ui import lang, theme
from marea.ui.source_tag import plain_tooltip, source_label
from marea.ui.widgets import fmt_ms

MIME_ROW = "application/x-marea-album-row"
NUM, TITLE, ARTIST, FORMAT, LENGTH, LYRICS, CINEMATIC, STYLE = range(8)
HEADER_KEYS = ("album.col.num", "album.col.title", "album.col.artist", "album.col.format", "album.col.length", "album.col.lyrics",
               "album.col.cinematic", "album.col.style")
MODE_KEYS = {"standard": "lyrics_mode.standard", "chroma": "lyrics_mode.chroma", "pliegue": "lyrics_mode.pliegue"}


def copy_look(look: TrackLook) -> TrackLook:
    """An independent copy: editing one song's look never reaches another's."""
    return TrackLook.from_dict(look.to_dict())


def format_badge(at: AlbumTrack) -> str:
    i = at.info
    if not i.lossless:
        return lang.t("album.format.lossy", codec=i.codec.upper())
    depth = "float" if i.float_samples else str(i.bits)
    return f"{i.codec.removeprefix('pcm_').upper()} {depth}/{i.rate / 1000:g}"


class AlbumTableModel(QAbstractTableModel):
    files_dropped = Signal(list, int)  # local paths, row to insert them at
    edited = Signal()  # the order, the tracks or a title changed

    def __init__(self, album: AlbumProject, parent=None):
        super().__init__(parent)
        self.album = album
        self.states: dict[int, str] = {}  # id(track) -> "searching" | "error"
        lang.signals.changed.connect(lambda: self.headerDataChanged.emit(Qt.Horizontal, 0, STYLE))
        lang.signals.changed.connect(self.refresh)

    # ---- model ----
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.album.tracks)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(HEADER_KEYS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return lang.t(HEADER_KEYS[section])
        return None

    def lyrics_text(self, at: AlbumTrack) -> str:
        state = self.states.get(id(at))
        if state == "searching":
            return lang.t("album.lyrics.searching")
        if state == "error":
            return lang.t("album.lyrics.error")
        status = at.lyrics_status
        text = lang.t("album.lyrics.word") if status == "word" else lang.t("album.lyrics.line") if status == "line" else lang.t("album.lyrics.missing")
        return f"{text} ?" if at.ambiguous and at.clip is not None else text

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        at, col = self.album.tracks[index.row()], index.column()
        if role == Qt.CheckStateRole and col == CINEMATIC:
            return Qt.Checked if at.cinematic else Qt.Unchecked
        if role in (Qt.DisplayRole, Qt.EditRole):
            if col == NUM:
                return str(index.row() + 1)
            if col == TITLE:
                return at.title
            if col == ARTIST:
                return at.artist
            if col == FORMAT:
                return format_badge(at)
            if col == LENGTH:
                return fmt_ms(at.info.duration_ms) if at.info.duration_ms else ""
            if col == LYRICS:
                return self.lyrics_text(at)
            if col == STYLE:
                if role == Qt.EditRole:
                    return at.look.mode if at.look else ""
                if at.look is None:
                    return lang.t("album.style.inherited", style=lang.t(MODE_KEYS[self.album.look.mode]))
                return lang.t(MODE_KEYS[at.look.mode])
        if role == Qt.ToolTipRole:  # tag/provider text is external data: tooltips would render it as HTML
            if col == CINEMATIC and self.full_frame(index.row()):
                return lang.t("album.cinematicFullFrame")
            if col == LYRICS and at.clip is not None:
                tip = source_label(at.clip.lyrics.resolved_source_tag)
                return plain_tooltip(f"{tip}\n{lang.t('album.lyrics.checkTip')}" if at.ambiguous else tip)
            if col in (TITLE, ARTIST, FORMAT):
                return plain_tooltip(at.info.path.name)
        if role == Qt.TextAlignmentRole and col in (NUM, LENGTH):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None

    def flags(self, index):
        base = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDropEnabled
        if not index.isValid():
            return base
        base |= Qt.ItemIsDragEnabled
        if index.column() in (TITLE, ARTIST, STYLE):
            base |= Qt.ItemIsEditable
        if index.column() == CINEMATIC and self.album.tracks[index.row()].clip is not None and not self.full_frame(index.row()):
            base |= Qt.ItemIsUserCheckable
        return base

    def setData(self, index, value, role=Qt.EditRole):
        if not index.isValid():
            return False
        at, col = self.album.tracks[index.row()], index.column()
        if role == Qt.EditRole and col == STYLE:
            if value not in ("", *MODES):
                return False
            self.set_style([index.row()], value)
            return True
        if role == Qt.CheckStateRole and col == CINEMATIC and at.clip is not None and not self.full_frame(index.row()):
            at.cinematic = Qt.CheckState(value) == Qt.Checked
        elif role == Qt.EditRole and col in (TITLE, ARTIST):
            text = str(value).strip()
            if col == TITLE and not text:
                return False
            if col == TITLE:
                at.title = text
            else:
                at.artist = text
            if at.clip is not None:
                at.clip.title, at.clip.artist = at.title, at.artist
        else:
            return False
        self.dataChanged.emit(index, index)
        self.edited.emit()
        return True

    # ---- looks ----
    def full_frame(self, row: int) -> bool:
        """The song's style paints the whole canvas: no cinematic mode or video background there (their values are kept)."""
        return self.album.look_for(row).mode != "standard"

    def set_style(self, rows, mode: str):
        """`mode` "" = follow the album default. Only the style changes: the song's other knobs stay."""
        for row in rows:
            at = self.album.tracks[row]
            if not mode:
                at.look = None
            elif at.look is None or at.look.mode != mode:
                look = copy_look(self.album.look_for(row))
                look.mode = mode
                at.look = look
        self._looks_changed()

    def copy_to(self, source: int, rows):
        """The whole look of `source` (not its chorus lines or glitch spans, which belong to that song) onto `rows`."""
        look = self.album.look_for(source)
        for row in rows:
            if row != source:
                self.album.tracks[row].look = copy_look(look)
        self._looks_changed()

    def use_as_default(self, row: int):
        self.album.look = copy_look(self.album.look_for(row))
        self.album.tracks[row].look = None
        self._looks_changed()

    def _looks_changed(self):
        self.refresh()
        self.edited.emit()

    # ---- drag and drop: a row moves by hand, files dropped from the Explorer are added ----
    def supportedDropActions(self):
        return Qt.MoveAction | Qt.CopyAction

    def mimeTypes(self):
        return [MIME_ROW, "text/uri-list"]

    def mimeData(self, indexes):
        data = QMimeData()
        rows = sorted({i.row() for i in indexes})
        data.setData(MIME_ROW, QByteArray(",".join(map(str, rows)).encode()))
        return data

    def canDropMimeData(self, data, action, row, column, parent):
        return data.hasFormat(MIME_ROW) or data.hasUrls()

    def dropMimeData(self, data, action, row, column, parent):
        if row < 0:
            row = parent.row() if parent.isValid() else len(self.album.tracks)
        if data.hasFormat(MIME_ROW):
            rows = [int(r) for r in bytes(data.data(MIME_ROW)).decode().split(",") if r]
            if len(rows) == 1:
                self.move_track(rows[0], row)
            return True  # handled here; the view must not also remove the source row (see removeRows)
        paths = [u.toLocalFile() for u in data.urls() if u.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths, row)
        return bool(paths)

    def removeRows(self, row, count, parent=QModelIndex()):
        return False  # after a drag the view would delete the source row: moves are done in dropMimeData, removal in remove_track

    # ---- changes ----
    def move_track(self, src: int, dst: int):
        """Move row `src` so it ends up before row `dst` (the drop position, 0..n)."""
        n = len(self.album.tracks)
        if not 0 <= src < n or dst in (src, src + 1) or not 0 <= dst <= n:
            return
        self.beginMoveRows(QModelIndex(), src, src, QModelIndex(), dst)
        self.album.move(src, dst if dst < src else dst - 1)
        self.endMoveRows()
        self._renumber()
        self.edited.emit()

    def move_by(self, row: int, delta: int):
        self.move_track(row, row + 2 if delta > 0 else row - 1)

    def add_tracks(self, tracks: list[AlbumTrack], row: int | None = None):
        row = len(self.album.tracks) if row is None else max(0, min(row, len(self.album.tracks)))
        self.beginInsertRows(QModelIndex(), row, row + len(tracks) - 1)
        for k, t in enumerate(tracks):
            self.album.insert(row + k, t)
        self.endInsertRows()
        self._renumber()
        self.edited.emit()

    def remove_track(self, row: int):
        self.beginRemoveRows(QModelIndex(), row, row)
        at = self.album.remove(row)
        self.endRemoveRows()
        self.states.pop(id(at), None)
        self._renumber()
        self.edited.emit()

    def set_album(self, album: AlbumProject):
        self.beginResetModel()
        self.album = album
        self.states.clear()
        self.endResetModel()

    def set_state(self, at: AlbumTrack, state: str | None):
        if state is None:
            self.states.pop(id(at), None)
        else:
            self.states[id(at)] = state
        self.refresh_track(at)

    def row_of(self, at: AlbumTrack) -> int:
        """Row of `at` by identity (tracks are dataclasses: == would compare every field), or -1 if it was removed."""
        return next((i for i, t in enumerate(self.album.tracks) if t is at), -1)

    def refresh_track(self, at: AlbumTrack):
        row = self.row_of(at)
        if row >= 0:
            self.dataChanged.emit(self.index(row, 0), self.index(row, STYLE))

    def refresh(self):
        if self.album.tracks:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.album.tracks) - 1, STYLE))

    def _renumber(self):
        if self.album.tracks:
            self.dataChanged.emit(self.index(0, NUM), self.index(len(self.album.tracks) - 1, NUM))


class AlbumDelegate(QStyledItemDelegate):
    """Selection, hover and the cinematic check box painted with the theme's tokens (QSS can't style this view's items), and the
    style column's combo box."""

    def createEditor(self, parent, option, index):
        if index.column() != STYLE:
            return super().createEditor(parent, option, index)
        combo = QComboBox(parent)
        combo.addItem(lang.t("album.style.albumDefault"), "")
        for mode, key in MODE_KEYS.items():
            combo.addItem(lang.t(key), mode)

        def commit(_index):
            self.commitData.emit(combo)
            self.closeEditor.emit(combo)

        combo.activated.connect(commit)
        return combo

    def setEditorData(self, editor, index):
        if index.column() != STYLE:
            return super().setEditorData(editor, index)
        editor.setCurrentIndex(max(0, editor.findData(index.data(Qt.EditRole))))

    def setModelData(self, editor, model, index):
        if index.column() != STYLE:
            return super().setModelData(editor, model, index)
        selected = [i.row() for i in editor.parent().parent().selectionModel().selectedRows()]
        model.set_style(selected if index.row() in selected else [index.row()], editor.currentData())

    def paint(self, painter: QPainter, option, index):
        t, opt = theme.current, option
        painter.save()
        if opt.state & QStyle.State_Selected:
            painter.fillRect(opt.rect, theme.qc(t.pill))
        elif opt.state & QStyle.State_MouseOver:
            painter.fillRect(opt.rect, theme.qc(t.hover))
        painter.restore()
        self.initStyleOption(opt, index)
        if index.data(Qt.CheckStateRole) is not None:
            self._paint_check(painter, opt, index)
            return
        opt.state &= ~(QStyle.State_Selected | QStyle.State_MouseOver | QStyle.State_HasFocus)  # already painted above
        super().paint(painter, opt, index)

    def _paint_check(self, painter: QPainter, opt, index):
        t = theme.current
        box = opt.widget.style().subElementRect(QStyle.SE_ItemViewItemCheckIndicator, opt, opt.widget)  # where the view hit-tests a click
        side = 16
        r = QRectF(box.center().x() - side / 2, box.center().y() - side / 2, side, side)
        on = index.data(Qt.CheckStateRole) == Qt.Checked
        enabled = bool(index.flags() & Qt.ItemIsUserCheckable)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(theme.qc(t.accent if on else t.border), 1.5))
        painter.setBrush(theme.qc(t.accent) if on else theme.qc(t.surface))
        painter.setOpacity(1.0 if enabled else 0.35)
        painter.drawRoundedRect(r, 4, 4)
        if on:
            tick = QPainterPath()
            tick.moveTo(r.left() + 4, r.center().y() + 0.5)
            tick.lineTo(r.left() + 7, r.bottom() - 4.5)
            tick.lineTo(r.right() - 4, r.top() + 4.5)
            painter.setPen(QPen(theme.qc(t.text), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(tick)
        painter.restore()


def audio_paths(paths) -> list[str]:
    """Drop folders and keep the order the OS gave (never sorted: the order is the user's)."""
    return [str(p) for p in map(Path, paths) if p.is_file()]
