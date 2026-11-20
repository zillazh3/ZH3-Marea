"""Oleaje's assignments tab: which preset each WordFX category uses, and which one the open song's lines and words use."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QFormLayout, QLabel, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from marea.kinetic.presets import NONE, PresetError
from marea.kinetic.studio import AssignModel
from marea.ui import lang, theme
from marea.wordfx.songs import SongError


class AssignTab(QWidget):
    def __init__(self, on_error):
        super().__init__()
        self._on_error, self.model = on_error, None
        self.cats: dict[str, QComboBox] = {}
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(2)
        self.tree.setMinimumHeight(220)
        self.tree.setUniformRowHeights(True)
        self.tree.itemExpanded.connect(self._fill_words)
        self.cat_form = QFormLayout()
        self.cat_form.setLabelAlignment(Qt.AlignLeft)
        self.h_cats, self.h_song, self.note = QLabel(), QLabel(), QLabel()
        for lbl, key in ((self.h_cats, "oleaje.assign.categories"), (self.h_song, "oleaje.assign.song")):
            lbl.setObjectName("H3")
            lang.bind(lbl, key)
        self.note.setObjectName("Caption")
        self.note.setWordWrap(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, theme.SPACE[2], 0, 0)
        lay.addWidget(self.h_cats)
        lay.addLayout(self.cat_form)
        lay.addWidget(self.h_song)
        lay.addWidget(self.note)
        lay.addWidget(self.tree)
        lay.addStretch(1)
        lang.bind_fn(self, "assign", self.rebuild)

    def set_model(self, model: AssignModel):
        self.model = model
        self.rebuild()

    # ---- building ----
    def _combo(self, current: str | None, inherit_key: str) -> QComboBox:
        c = QComboBox()
        c.addItem(lang.t(inherit_key), "")
        c.addItem(lang.t("oleaje.assign.none"), NONE)
        for p in self.model.store.all():
            c.addItem(p.name, p.id)
        c.setCurrentIndex(max(0, c.findData(current or "")))
        return c

    def rebuild(self):
        m = self.model
        if m is None:
            return
        while self.cat_form.rowCount():
            self.cat_form.removeRow(0)
        self.cats = {}
        for cat in m.categories():
            c = self._combo(m.category(cat), "oleaje.assign.default")
            c.activated.connect(lambda _=0, cat=cat, c=c: self._set_category(cat, c))
            self.cats[cat] = c
            self.cat_form.addRow(cat, c)
        self.tree.clear()
        self.note.setText(lang.t("oleaje.assign.lineHint") if m.has_song else lang.t("oleaje.assign.noSong"))
        self.tree.setVisible(m.has_song)
        self.h_song.setVisible(m.has_song)
        for row in m.lines():
            it = QTreeWidgetItem([row.text])
            it.setData(0, Qt.UserRole, row.index)
            it.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator if len(row.words) > 1 else QTreeWidgetItem.DontShowIndicator)
            self.tree.addTopLevelItem(it)
            self._attach(it, row.index, None)

    def _attach(self, item: QTreeWidgetItem, line: int, word: int | None):
        c = self._combo(self.model.assigned(line, word), "oleaje.assign.inherit")
        c.activated.connect(lambda _=0: self._set_entry(line, word, c))
        self.tree.setItemWidget(item, 1, c)

    def _fill_words(self, item: QTreeWidgetItem):
        if item.childCount() or self.model is None:
            return
        line = item.data(0, Qt.UserRole)
        for wi, text in enumerate(next(r.words for r in self.model.lines() if r.index == line)):
            child = QTreeWidgetItem([text])
            item.addChild(child)
            self._attach(child, line, wi)

    # ---- writing ----
    def _set_category(self, cat: str, combo: QComboBox):
        self._write(lambda: self.model.set_category(cat, combo.currentData() or None), combo, self.model.category(cat))

    def _set_entry(self, line: int, word: int | None, combo: QComboBox):
        pid = combo.currentData() or None
        self._write(lambda: self.model.set_line(line, pid) if word is None else self.model.set_word(line, word, pid), combo,
                    self.model.assigned(line, word))

    def _write(self, call, combo: QComboBox, previous: str | None):
        try:
            call()
        except (PresetError, SongError, OSError) as e:
            combo.setCurrentIndex(max(0, combo.findData(previous or "")))  # what is saved is what is shown
            self._on_error(str(e))
