"""Album page: add songs in album order, see what Marea knows about each, fix lyrics matches, reorder by hand, export the
gapless audio and the markers. The video render itself comes later; everything here is built on the album's timing table."""
from __future__ import annotations

import dataclasses

import threading
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QMenu, QProgressBar, QStackedWidget, QTableView, QVBoxLayout, QWidget)

from marea import accel
from marea.album import audio as album_audio
from marea.album.markers import chapters_problems, chapters_txt, resolve_edl
from marea.album.metadata import apply_resolution, resolve_track
from marea.album.model import AlbumProject, AlbumTrack, AlbumWatermark, album_to_dict, load_album, save_album
from marea.album.moments import album_moment_plans
from marea.album.wordfx import album_wordfx_plans, wordfx_flags
from marea.album.preview import boundary_window, song_window, window_audio
from marea.album.render import AlbumJob
from marea.async_util import run_async
from marea.engine.engine import Params
from marea.demo_cover import demo_cover
from marea.export import ffmpeg
from marea.export.job import PRESETS
from marea.export.queue import QueueItem
from marea.presets.look import MODES, look_from_settings
from marea.project import ProjectError
from marea.providers.links import parse_music_link
from marea.render.scene import Style
from marea.sysutil import is_local_path, safe_filename
from marea.ui import lang, theme
from marea.ui.album.preview_window import AlbumPreviewDialog
from marea.ui.album.video_dialog import bridge_moments_setting, reduce_motion_setting
from marea.ui.album.video_dialog import AlbumVideoDialog
from marea.ui.album.table import (CINEMATIC, FORMAT, LENGTH, LYRICS, MODE_KEYS, NUM, STYLE, AlbumDelegate, AlbumTableModel,
                                  audio_paths)
from marea.ui.widgets import EmptyState, SliderRow, ToggleSwitch, blocked_signals, make_button

EDL_FPS = 60  # the video's frame rate: markers land on its frames


class AlbumPage(QWidget):
    progress = Signal(int, int, float)  # worker thread -> UI: track, tracks, fraction of the track

    def __init__(self, services, settings: QSettings, toast, edit_track, parent=None, prefer_gpu: bool = True, queue=None):
        """`edit_track(AlbumTrack)` opens that track's clip in the Editor (which edits it in place)."""
        super().__init__(parent)
        self.setObjectName("Page")
        self.services, self.settings, self.toast, self._edit_track = services, settings, toast, edit_track
        self.prefer_gpu, self.queue = prefer_gpu, queue  # the export queue renders the album video
        self.preview_dialog: AlbumPreviewDialog | None = None
        self.album = AlbumProject()
        self._pristine = True  # a new album takes the Editor's style and watermark until the user sets them here
        self._seed_look()
        self.model = AlbumTableModel(self.album, self)
        self._queue: list[AlbumTrack] = []  # lyrics lookups waiting, one at a time (the providers are rate limited)
        self._looking_up = False
        self._cancel: threading.Event | None = None
        self.setAcceptDrops(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(theme.SPACE[6], theme.SPACE[5], theme.SPACE[6], theme.SPACE[6])
        lay.setSpacing(theme.SPACE[4])
        lay.addLayout(self._build_head())
        lay.addLayout(self._build_meta())
        lay.addLayout(self._build_look_rows())
        self.stack = QStackedWidget()
        self.empty = EmptyState("disc-3", "", "", [("", self.choose_files, True)])
        lang.bind(self.empty.head, "album.emptyTitle")
        lang.bind(self.empty.body, "album.emptyBody")
        lang.bind(self.empty.buttons[0], "album.add")
        self.stack.addWidget(self.empty)
        self.stack.addWidget(self._build_body())
        lay.addWidget(self.stack, 1)
        self.progress.connect(self._on_progress)
        self.model.edited.connect(self._on_edited)
        self.model.files_dropped.connect(lambda paths, row: self.add_files(paths, row))
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._sync_buttons())
        lang.signals.changed.connect(self._refresh_warnings)
        self._sync_look_controls()
        self._on_edited()

    # ---- layout ----
    def _build_head(self) -> QHBoxLayout:
        head = QHBoxLayout()
        h1 = QLabel()
        h1.setObjectName("H1")
        lang.bind(h1, "album.title")
        self.btn_add = make_button("", "Primary", self.choose_files)
        lang.bind(self.btn_add, "album.add")
        self.btn_open = make_button("", "Ghost", self.open_album)
        lang.bind(self.btn_open, "album.open")
        self.btn_save = make_button("", "Ghost", self.save_album)
        lang.bind(self.btn_save, "album.save")
        self.btn_export = make_button("", "Ghost")
        lang.bind(self.btn_export, "album.export")
        self.export_menu = QMenu(self)
        self.export_actions = {}
        for key, i18n_key, call in (("video", "album.exportVideo", self.export_video),
                                    ("wav", "album.exportWav", lambda: self.export_audio("wav")),
                                    ("flac", "album.exportFlac", lambda: self.export_audio("flac")),
                                    ("chapters", "album.exportChapters", lambda: self.export_text("chapters")),
                                    ("edl", "album.exportEdl", lambda: self.export_text("edl"))):
            action = self.export_menu.addAction("", call)
            lang.bind(action, i18n_key)
            self.export_actions[key] = action
        self.btn_export.setMenu(self.export_menu)
        head.addWidget(h1)
        head.addStretch()
        for b in (self.btn_open, self.btn_save, self.btn_export, self.btn_add):
            head.addWidget(b)
        return head

    def _build_meta(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(theme.SPACE[3])
        self.ed_title, self.ed_artist = QLineEdit(), QLineEdit()
        lang.bind(self.ed_title, "album.albumTitle", "setPlaceholderText")
        lang.bind(self.ed_artist, "album.albumArtist", "setPlaceholderText")
        self.ed_title.textEdited.connect(lambda t: setattr(self.album, "title", t))
        self.ed_artist.textEdited.connect(lambda t: setattr(self.album, "artist", t))
        row.addWidget(self.ed_title, 3)
        row.addWidget(self.ed_artist, 2)
        return row

    def _build_look_rows(self) -> QVBoxLayout:
        """The album's default lyric style and its one watermark."""
        rows = QVBoxLayout()
        rows.setSpacing(theme.SPACE[2])
        style_row, wm_row = QHBoxLayout(), QHBoxLayout()
        for row in (style_row, wm_row):
            row.setSpacing(theme.SPACE[3])
        label = QLabel()
        label.setObjectName("Caption")
        lang.bind(label, "album.style.label")
        self.cmb_style = QComboBox()
        lang.bind_items(self.cmb_style, [(MODE_KEYS[m], m) for m in MODES])
        lang.bind(self.cmb_style, "album.style.label", "setAccessibleName")
        self.cmb_style.currentIndexChanged.connect(lambda _i: self._default_style_changed())
        style_row.addWidget(label)
        style_row.addWidget(self.cmb_style)
        style_row.addStretch()
        self.btn_look = self._build_look_menu()  # acts on the selected songs
        style_row.addWidget(self.btn_look)

        self.cb_wm = ToggleSwitch()
        lang.bind(self.cb_wm, "album.watermark.on")
        self.ed_wm = QLineEdit()
        self.ed_wm.setMaxLength(60)
        lang.bind(self.ed_wm, "editor.watermark.placeholder", "setPlaceholderText")
        lang.bind(self.ed_wm, "album.watermark.text", "setAccessibleName")
        self.cmb_wm_side = QComboBox()
        lang.bind_items(self.cmb_wm_side, [("editor.watermark.left", "left"), ("editor.watermark.right", "right")])
        lang.bind(self.cmb_wm_side, "editor.watermark.position", "setAccessibleName")
        self.cb_wm_glyph = ToggleSwitch()
        lang.bind(self.cb_wm_glyph, "editor.watermark.glyph")
        self.lb_wm_alpha = QLabel()
        self.lb_wm_alpha.setObjectName("Caption")
        lang.bind(self.lb_wm_alpha, "album.watermark.opacity")
        self.sl_wm_alpha = SliderRow(0, 100, 40, lambda v: f"{v} %")
        lang.bind(self.sl_wm_alpha.slider, "album.watermark.opacity", "setAccessibleName")
        self.cb_wm.toggled.connect(lambda _v: self._watermark_changed())
        self.ed_wm.textEdited.connect(lambda _t: self._watermark_changed())
        self.cmb_wm_side.currentIndexChanged.connect(lambda _i: self._watermark_changed())
        self.cb_wm_glyph.toggled.connect(lambda _v: self._watermark_changed())
        self.sl_wm_alpha.valueChanged.connect(lambda _v: self._watermark_changed())
        for w, stretch in ((self.cb_wm, 0), (self.ed_wm, 2), (self.cmb_wm_side, 0), (self.cb_wm_glyph, 0), (self.lb_wm_alpha, 0),
                           (self.sl_wm_alpha, 1)):
            wm_row.addWidget(w, stretch)
        rows.addLayout(style_row)
        rows.addLayout(wm_row)
        return rows

    def _build_look_menu(self):
        """Actions on the selected songs' looks. The menu is how a style is set on several at once."""
        button = make_button("", "Ghost")
        lang.bind(button, "album.look.menu")
        menu = self.look_menu = QMenu(self)
        self.look_actions = {}

        def add(target, key, i18n_key, call):
            action = self.look_actions[key] = target.addAction("", call)
            lang.bind(action, i18n_key)

        styles = menu.addMenu("")
        lang.bind_fn(styles, "title", lambda: styles.setTitle(lang.t("album.look.setStyle")))
        add(styles, "default", "album.style.albumDefault", lambda: self.model.set_style(self.selected_rows(), ""))
        for mode in MODES:
            add(styles, mode, MODE_KEYS[mode], lambda *_, m=mode: self.model.set_style(self.selected_rows(), m))
        add(menu, "copySelected", "album.look.copySelected", lambda: self.model.copy_to(self._source_row(), self.selected_rows()))
        add(menu, "copyAll", "album.look.copyAll", lambda: self.model.copy_to(self._source_row(), range(len(self.album.tracks))))
        add(menu, "reset", "album.look.reset", lambda: self.model.set_style(self.selected_rows(), ""))
        add(menu, "useDefault", "album.look.useDefault", self._use_as_default)
        button.setMenu(menu)
        return button

    def _build_body(self) -> QWidget:
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(theme.SPACE[3])
        t = self.table = QTableView()
        t.setObjectName("AlbumTable")
        t.setItemDelegate(AlbumDelegate(t))
        t.setMouseTracking(True)
        t.setModel(self.model)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.ExtendedSelection)
        t.setDragDropMode(QAbstractItemView.DragDrop)  # DragDrop, not InternalMove: files dragged in from the Explorer are accepted too
        t.setDefaultDropAction(Qt.MoveAction)
        t.setDragDropOverwriteMode(False)
        t.setDropIndicatorShown(True)
        t.setDragEnabled(True)
        t.setAcceptDrops(True)
        t.setShowGrid(False)
        t.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        t.verticalHeader().hide()
        t.verticalHeader().setDefaultSectionSize(40)
        head = t.horizontalHeader()
        head.setObjectName("AlbumHeader")
        head.setHighlightSections(False)
        head.setStretchLastSection(False)
        head.setSectionResizeMode(QHeaderView.Stretch)
        for c in (NUM, FORMAT, LENGTH, LYRICS, CINEMATIC, STYLE):
            head.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        col.addWidget(t, 1)
        tools = QHBoxLayout()
        tools.setSpacing(theme.SPACE[2])
        self.tool_buttons = {}
        for key, i18n_key, call in (("up", "album.up", lambda: self._move(-1)), ("down", "album.down", lambda: self._move(1)),
                                    ("fix", "album.fixMatch", self.fix_match), ("edit", "album.edit", self.edit_selected),
                                    ("previewSong", "album.previewSong", lambda: self.preview("song")),
                                    ("previewTransition", "album.previewTransition", lambda: self.preview("transition")),
                                    ("retry", "album.retry", self.retry_selected), ("remove", "album.remove", self.remove_selected)):
            b = self.tool_buttons[key] = make_button("", "Ghost", call)
            lang.bind(b, i18n_key)
            tools.addWidget(b)
        tools.addStretch()
        col.addLayout(tools)
        self.warnings = QLabel()
        self.warnings.setObjectName("Muted")
        self.warnings.setWordWrap(True)
        self.warnings.setTextFormat(Qt.PlainText)  # texts carry track titles from file tags
        col.addWidget(self.warnings)
        status = QHBoxLayout()
        self.status = QLabel()
        self.status.setObjectName("Caption")
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.btn_cancel = make_button("", "Ghost", self.cancel_work)
        lang.bind(self.btn_cancel, "album.cancel")
        for w in (self.status, self.bar, self.btn_cancel):
            status.addWidget(w, 1 if w is self.bar else 0)
        self.status_row = QWidget()
        self.status_row.setLayout(status)
        status.setContentsMargins(0, 0, 0, 0)
        self.status_row.hide()
        col.addWidget(self.status_row)
        return body

    # ---- state ----
    def set_album(self, album: AlbumProject):
        self.album = album
        self._pristine = False
        self.model.set_album(album)
        self.ed_title.setText(album.title)
        self.ed_artist.setText(album.artist)
        self._sync_look_controls()
        self._on_edited()

    def selected_rows(self) -> list[int]:
        return sorted(i.row() for i in self.table.selectionModel().selectedRows())

    def current_track(self) -> AlbumTrack | None:
        """The selected song, when exactly one is selected: what the single-song actions work on."""
        rows = self.selected_rows()
        return self.album.tracks[rows[0]] if len(rows) == 1 else None

    def _source_row(self) -> int:
        """Which selected song a look is copied from: the one the cursor is on, else the first."""
        rows, current = self.selected_rows(), self.table.currentIndex().row()
        return current if current in rows else rows[0]

    def _use_as_default(self):
        self.model.use_as_default(self._source_row())
        self._pristine = False
        self._sync_look_controls()

    # ---- the album's default style and watermark ----
    def _seed_look(self):
        """A new album starts from what the Editor is set to."""
        s = self.settings
        text = str(s.value("watermark/text", Style.wm_text) or "")
        self.album.look = look_from_settings(s)
        self.album.watermark = AlbumWatermark.from_dict(
            {"on": bool(text.strip()), "text": text.strip() or Style.wm_text, "side": s.value("watermark/side", Style.wm_side),
             "glyph": s.value("watermark/glyph", False, type=bool)})

    def _sync_look_controls(self):
        wm = self.album.watermark
        for widget, apply in ((self.cmb_style, lambda: self.cmb_style.setCurrentIndex(self.cmb_style.findData(self.album.look.mode))),
                              (self.cb_wm, lambda: self.cb_wm.setChecked(wm.on)),
                              (self.cmb_wm_side, lambda: self.cmb_wm_side.setCurrentIndex(self.cmb_wm_side.findData(wm.side))),
                              (self.cb_wm_glyph, lambda: self.cb_wm_glyph.setChecked(wm.glyph)),
                              (self.sl_wm_alpha.slider, lambda: self.sl_wm_alpha.slider.setValue(round(wm.alpha * 100)))):
            with blocked_signals(widget):
                apply()
        self.sl_wm_alpha.label.setText(f"{self.sl_wm_alpha.slider.value()} %")
        self.ed_wm.setText(wm.text)
        self._enable_watermark_controls()

    def _enable_watermark_controls(self):
        for w in (self.ed_wm, self.cmb_wm_side, self.cb_wm_glyph, self.lb_wm_alpha, self.sl_wm_alpha):
            w.setEnabled(self.album.watermark.on)

    def _watermark_changed(self):
        self._pristine = False
        self.album.watermark = AlbumWatermark(self.cb_wm.isChecked(), self.ed_wm.text(), self.cmb_wm_side.currentData(),
                                              self.cb_wm_glyph.isChecked(), self.sl_wm_alpha.slider.value() / 100)
        self._enable_watermark_controls()

    def _default_style_changed(self):
        self._pristine = False
        self.album.look.mode = self.cmb_style.currentData()
        self.model.refresh()
        self._on_edited()

    def _on_edited(self):
        self.stack.setCurrentIndex(1 if self.album.tracks else 0)
        self._refresh_warnings()
        self._sync_buttons()

    def _sync_buttons(self):
        selected = len(self.selected_rows())
        self.btn_look.setEnabled(selected > 0)
        self.look_actions["copySelected"].setEnabled(selected > 1)
        self.look_actions["useDefault"].setEnabled(selected == 1)
        at, working = self.current_track(), self._cancel is not None
        row = self.model.row_of(at) if at else -1
        n = len(self.album.tracks)
        self.tool_buttons["up"].setEnabled(row > 0)
        self.tool_buttons["down"].setEnabled(0 <= row < n - 1)
        for key in ("fix", "retry", "remove"):
            self.tool_buttons[key].setEnabled(at is not None)
        self.tool_buttons["edit"].setEnabled(at is not None and at.clip is not None)
        self.tool_buttons["previewSong"].setEnabled(at is not None and not working)
        self.tool_buttons["previewTransition"].setEnabled(row > 0 and not working)  # the boundary where this song begins
        self.btn_export.setEnabled(n > 0 and not working)
        self.btn_save.setEnabled(n > 0)

    def _infos(self) -> list[album_audio.TrackInfo]:
        return [t.info for t in self.album.tracks]

    def _refresh_warnings(self):
        infos = self._infos()
        warnings = [w.text for w in (album_audio.plan_warnings(infos, album_audio.plan_format(infos)) if infos else [])]
        warnings += [lang.t("album.warn.transparent", name=at.title) for i, at in enumerate(self.album.tracks)
                     if at.clip is not None and at.clip.background.transparent and self.album.look_for(i).mode == "standard"]
        self.warnings.setText("\n".join(warnings))
        self.warnings.setVisible(bool(warnings))

    def _base_name(self) -> str:
        a, t = self.album.artist.strip(), self.album.title.strip()
        return f"{a} - {t}" if a and t else t or a or lang.t("album.title")

    def _dir(self) -> str:
        return str(self.settings.value("album/dir", "") or "")

    def _remember_dir(self, path: str):
        self.settings.setValue("album/dir", str(Path(path).parent))

    # ---- adding songs and looking up lyrics ----
    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, lang.t("album.addTitle"), self._dir(), lang.t("album.audioFilter"))
        if paths:
            self._remember_dir(paths[0])
            self.add_files(paths)

    def add_files(self, paths, row: int | None = None):
        paths = [p for p in audio_paths(paths) if is_local_path(p)]  # a network path would make Windows authenticate to that host
        if not paths:
            return
        self._show_status(lang.t("album.reading", count=len(paths)))

        def work():
            infos, errors = [], []
            for p in paths:
                try:
                    infos.append(album_audio.probe_track(p))
                except album_audio.AlbumError as e:
                    errors.append(str(e))
            return infos, errors

        run_async(work, lambda r: self._probed(r, row), self._failed)

    def _probed(self, result, row):
        infos, errors = result
        self._hide_status()
        for e in errors:
            self.toast(e, "error")
        tracks = [AlbumTrack.from_info(i) for i in infos]
        if not tracks:
            return
        if self._pristine and not self.album.tracks:
            self._seed_look()  # the Editor may have changed since the page was built
            self._sync_look_controls()
        self.model.add_tracks(tracks, row)
        if not self.album.title and len({i.album for i in self._infos()}) == 1 and self._infos()[0].album:
            self.album.title = self._infos()[0].album
            self.ed_title.setText(self.album.title)
        if not self.album.artist and len({i.artist for i in self._infos()}) == 1 and self._infos()[0].artist:
            self.album.artist = self._infos()[0].artist
            self.ed_artist.setText(self.album.artist)
        for t in tracks:
            self._enqueue_lookup(t)

    def _enqueue_lookup(self, at: AlbumTrack):
        if not any(q is at for q in self._queue):
            self._queue.append(at)
            self.model.set_state(at, "searching")
        self._pump()

    def _pump(self):
        if self._looking_up or not self._queue:
            return
        at = self._queue.pop(0)
        if self.model.row_of(at) < 0:  # removed while waiting
            return self._pump()
        self._looking_up = True
        run_async(lambda: resolve_track(self.services, at), lambda res: self._looked_up(at, res), lambda e: self._looked_up(at, None, e))

    def _looked_up(self, at: AlbumTrack, res, error: Exception | None = None):
        self._looking_up = False
        if self.model.row_of(at) >= 0:
            if res is None or res.error:
                self.model.set_state(at, "error")
                self.toast(str(error) if error else res.error, "error")
            else:
                apply_resolution(at, res)
                self.model.set_state(at, None)
            self._sync_buttons()
        self._pump()

    def retry_selected(self):
        if at := self.current_track():
            self._enqueue_lookup(at)

    def fix_match(self):
        at = self.current_track()
        if at is None:
            return
        link, ok = QInputDialog.getText(self, lang.t("album.linkTitle"), lang.t("album.linkPrompt"), QLineEdit.Normal, at.lyrics_link)
        if not ok:
            return
        link = link.strip()
        if link and parse_music_link(link) is None:
            self.toast(lang.t("album.badLink"), "error")
            return
        at.lyrics_link = link
        self._enqueue_lookup(at)

    def edit_selected(self):
        at = self.current_track()
        if at is None:
            return
        if at.clip is None:
            self.toast(lang.t("album.noLyricsToEdit"), "info")
            return
        self._edit_track(at)

    def preview(self, kind: str):
        """A window preview of the selected song, or of the boundary where it begins (±10 s). Needs the timing table."""
        at = self.current_track()
        if at is None or self._cancel is not None:
            return
        if self.album.timing is not None:
            self._start_preview(kind, at)
            return
        infos = self._infos()
        self._run(lambda cancel: album_audio.build_album_audio(infos, None, progress=self.progress.emit, cancel=cancel.is_set),
                  lambda res: (self._store_timing(infos, res), self._start_preview(kind, at)))

    def _start_preview(self, kind: str, at: AlbumTrack):
        row = self.model.row_of(at)
        if row < 0 or self.album.timing is None or (kind == "transition" and row == 0):
            return
        album = self.album
        window = song_window(album, row) if kind == "song" else boundary_window(album, row)
        name = at.title if kind == "song" else lang.t("album.previewBoundary", a=album.tracks[row - 1].title, b=at.title)
        self._show_status(lang.t("album.preparing"), None)
        transition_ms = float(self.settings.value("album/transition_s", 2.0)) * 1000.0  # what the export dialog offers: preview == export
        tracks = tuple(album.tracks)  # the worker reads this snapshot: reordering or removing songs meanwhile cannot misplace a plan
        snapshot = dataclasses.replace(album, tracks=list(tracks))
        bridge = bridge_moments_setting(self.settings)
        flags, timing = wordfx_flags(self.settings), album.timing
        near = [i for i in range(len(tracks)) if timing.start_ms(i) < window[1] + transition_ms
                and timing.start_ms(i) + timing.duration_ms(i) > window[0] - transition_ms]  # the songs this window can show

        def prepare():
            effects = album_wordfx_plans(snapshot, flags, near)  # first: the moment plans reuse its audio analysis
            return window_audio(album, *window), album_moment_plans(snapshot, transition_ms, bridge=bridge, near=near), effects

        def ready(r):
            same = tuple(album.tracks) == tracks
            self._show_preview(album, window, r[0], name, transition_ms, r[1] if same else {}, bridge, r[2] if same else {})

        run_async(prepare, ready, self._failed)

    def _show_preview(self, album: AlbumProject, window, audio, name: str, transition_ms: float, plans: dict, bridge: bool = False,
                      wordfx: dict | None = None):
        self._hide_status()
        if album is not self.album:
            return
        if self.preview_dialog is not None:
            self.preview_dialog.close()
        preset = self.settings.value("export/preset", "tiktok")
        canvas = PRESETS[preset if preset in PRESETS else "tiktok"][1:]
        self.preview_dialog = d = AlbumPreviewDialog(album, window, audio, lang.t("album.previewTitle", name=name), canvas,
                                                     transition_ms=transition_ms, moment_plans=plans, prefer_gpu=self.prefer_gpu, parent=self,
                                                     params=Params(reduce=reduce_motion_setting(self.settings)), bridge_moments=bridge,
                                                     wordfx_plans=wordfx)
        d.setAttribute(Qt.WA_DeleteOnClose)
        d.destroyed.connect(lambda *_: setattr(self, "preview_dialog", None))
        d.show()

    def remove_selected(self):
        if (at := self.current_track()) is not None:
            self.model.remove_track(self.model.row_of(at))

    def _move(self, delta: int):
        if (at := self.current_track()) is not None:
            self.model.move_by(self.model.row_of(at), delta)
            self.table.selectRow(self.model.row_of(at))

    # ---- project file ----
    def save_album(self):
        default = Path(self._dir()) / (safe_filename(self._base_name(), "Album") + ".marea-album.json")
        path, _ = QFileDialog.getSaveFileName(self, lang.t("album.save"), str(default), lang.t("album.projectFilter"))
        if not path:
            return
        try:
            save_album(self.album, path)
        except (OSError, ProjectError) as e:
            self.toast(str(e), "error")
            return
        self._remember_dir(path)
        self.toast(lang.t("album.saved", name=Path(path).name), "ok")

    def open_album(self):
        path, _ = QFileDialog.getOpenFileName(self, lang.t("album.open"), self._dir(), lang.t("album.projectFilter"))
        if not path:
            return
        try:
            self.set_album(load_album(path))
        except (OSError, ProjectError) as e:
            self.toast(str(e), "error")
            return
        self._remember_dir(path)

    # ---- exports ----
    def canvas(self) -> tuple[int, int]:
        preset = self.settings.value("export/preset", "tiktok")
        return PRESETS[preset if preset in PRESETS else "tiktok"][1:]

    def export_video(self):
        """Queue the album video: options, destination, then the export queue renders it in parallel chunks (see marea.album.render)."""
        if not self.album.tracks or self._cancel is not None or self.queue is None:
            return
        dialog = AlbumVideoDialog(self.settings, self.canvas(), self)
        if dialog.exec() != QDialog.Accepted:
            return
        opts = dialog.options()
        default = Path(self._dir()) / f"{safe_filename(self._base_name(), 'Album')} [ZH3 Marea].{opts.container}"
        path, _ = QFileDialog.getSaveFileName(self, lang.t("album.video.saveTitle"), str(default), lang.t("album.video.filter", ext=opts.container))
        if not path:
            return
        self._remember_dir(path)
        want = (accel.backend(accel.mode(self.settings), self.settings.value("export/encoder", "auto")), self.settings.value("export/codec", "h264"))
        album = self.album
        run_async(lambda: ffmpeg.resolve_encoder(*want),  # the first call probes the encoders: off the UI thread
                  lambda enc: self._enqueue_video(album, opts, Path(path), *enc), self._failed)

    def _enqueue_video(self, album: AlbumProject, opts, path: Path, backend: str, codec: str):
        if album is not self.album or self.queue is None:
            return
        mode = accel.mode(self.settings)
        accel.log.info("album export: mode=%s encoder=%s/%s", mode, backend, codec)
        job = AlbumJob(album_to_dict(album), path, size=self.canvas(), encoder=backend, codec=codec, container=opts.container,
                       transition_ms=opts.transition_ms, workers=opts.workers, params=Params(reduce=opts.reduce_motion),
                       bridge_moments=opts.bridge_moments, wordfx_flags=wordfx_flags(self.settings),
                       prefer_gpu=self.prefer_gpu and accel.prefer_gpu(mode), require_gpu=accel.require_gpu(mode))
        first = next((t.clip for t in album.tracks if t.clip is not None), None)
        cover = first.cover_png() if first is not None else bytes(demo_cover().encodeToData())
        self.queue.add(QueueItem(album.title or self._base_name(), album.artist, cover, job))
        self.toast(lang.t("album.video.queued", name=path.name), "ok")

    def export_audio(self, container: str):
        infos = self._infos()
        if not infos or self._cancel is not None:
            return
        default = Path(self._dir()) / f"{safe_filename(self._base_name(), 'Album')}.{container}"
        path, _ = QFileDialog.getSaveFileName(self, lang.t("album.saveAudioTitle"), str(default), lang.t("album.audioOutFilter", ext=container))
        if not path:
            return
        self._remember_dir(path)
        self._run(lambda cancel: album_audio.build_album_audio(infos, path, container, progress=self.progress.emit, cancel=cancel.is_set),
                  lambda res: (self._store_timing(infos, res), self.toast(lang.t("album.saved", name=Path(path).name), "ok")))

    def export_text(self, kind: str):
        if not self.album.tracks or self._cancel is not None:
            return
        name, flt = ("chapters.txt", "album.textFilter") if kind == "chapters" else (f"{safe_filename(self._base_name(), 'Album')}.edl", "album.edlFilter")
        path, _ = QFileDialog.getSaveFileName(self, lang.t("album.saveTextTitle"), str(Path(self._dir()) / name), lang.t(flt))
        if not path:
            return
        self._remember_dir(path)
        if self.album.timing is not None:
            self._write_text(kind, path)
            return
        infos = self._infos()  # the table needs every track's decoded length: measure them without writing any audio
        self._run(lambda cancel: album_audio.build_album_audio(infos, None, progress=self.progress.emit, cancel=cancel.is_set),
                  lambda res: (self._store_timing(infos, res), self._write_text(kind, path)))

    def _store_timing(self, infos, res):
        if infos == self._infos():  # the album may have been edited while this ran
            self.album.timing = res.timing

    def _write_text(self, kind: str, path: str):
        timing, tracks = self.album.timing, self.album.tracks
        if timing is None or len(timing.lengths) != len(tracks):
            return
        names = [t.title for t in tracks]
        if kind == "chapters":
            text = chapters_txt(names, [timing.start_ms(i) for i in range(len(tracks))])
            for code, i in chapters_problems([timing.start_ms(i) for i in range(len(tracks))], timing.total_ms):
                self.toast(lang.t("album.chapters.tooFew") if code == "tooFew" else lang.t("album.chapters.tooShort", name=names[i]), "info")
        else:
            text = resolve_edl(self.album.title or self._base_name(), names, list(timing.starts), timing.rate, EDL_FPS)
        try:
            Path(path).write_text(text, encoding="utf-8")
        except OSError as e:
            self.toast(str(e), "error")
            return
        self.toast(lang.t("album.saved", name=Path(path).name), "ok")

    # ---- background work with progress ----
    def _run(self, fn, ok):
        self._cancel = cancel = threading.Event()
        self._show_status(lang.t("album.joining"), 0.0)
        self._sync_buttons()

        def done(res):
            self._finish_work()
            ok(res)

        run_async(lambda: fn(cancel), done, self._work_failed)

    def _finish_work(self):
        self._cancel = None
        self._hide_status()
        self._sync_buttons()

    def _work_failed(self, e: Exception):
        self._finish_work()
        if not isinstance(e, album_audio.AlbumCancelled):
            self.toast(str(e), "error")

    def _failed(self, e: Exception):
        self._hide_status()
        self.toast(str(e), "error")

    def cancel_work(self):
        if self._cancel is not None:
            self._cancel.set()

    def _on_progress(self, track: int, total: int, fraction: float):
        self.status.setText(lang.t("album.joiningTrack", done=min(track + 1, total), total=total))
        self.bar.setValue(round((track + fraction) / max(1, total) * 1000))

    def _show_status(self, text: str, value: float | None = None):
        self.status.setText(text)
        self.bar.setVisible(value is not None)
        self.btn_cancel.setVisible(value is not None)
        self.bar.setValue(round((value or 0.0) * 1000))
        self.status_row.show()

    def _hide_status(self):
        self.status_row.hide()

    # ---- files dropped anywhere on the page (including the empty state) ----
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            e.acceptProposedAction()
            self.add_files(paths)

    def showEvent(self, e):
        super().showEvent(e)
        self.model.refresh()  # the Editor may have changed lyrics, cinematic or titles of a track
        self._sync_buttons()
