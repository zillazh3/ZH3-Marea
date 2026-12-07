"""Editing one album song in the Editor. The Editor shows that song's look without touching the user's own settings: while the
session lasts, the look keys live in memory. On the way out the look is stored on the album track and the Editor is put back."""
from __future__ import annotations

import json
from dataclasses import asdict, replace

from marea.album.model import AlbumProject, AlbumTrack
from marea.presets.look import TrackLook
from marea.ui.widgets import blocked_signals

_EXACT = {"chroma/mode", "chroma/animation", "chroma/semantic", "chroma/accent", "chroma/texture", "chroma/reduced",
          "chroma/atmosphere", "wordfx/adapt_bg"}
_PREFIXES = ("pliegue/", "watermark/")
_REMOVED = object()


class SessionSettings:
    """A QSettings whose look keys are kept in memory; everything else goes to the real one."""

    def __init__(self, base):
        self.base, self.values = base, {}

    @staticmethod
    def _mine(key: str) -> bool:
        return key in _EXACT or key.startswith(_PREFIXES)

    def value(self, key, defaultValue=None, type=None):  # noqa: A002, N803 - QSettings' own signature
        if self._mine(key) and key in self.values:
            value = self.values[key]
            if value is _REMOVED:
                return defaultValue
            return value if type is None else type(value)
        return self.base.value(key, defaultValue) if type is None else self.base.value(key, defaultValue, type=type)

    def setValue(self, key, value):
        if self._mine(key):
            self.values[key] = value
        else:
            self.base.setValue(key, value)

    def remove(self, key):
        if self._mine(key):
            self.values[key] = _REMOVED
        else:
            self.base.remove(key)

    def __getattr__(self, name):
        return getattr(self.base, name)


class AlbumSession:
    def __init__(self, editor, settings_body, album: AlbumProject, track: AlbumTrack, on_back):
        self.editor, self.settings_body, self.album, self.track = editor, settings_body, album, track
        self._enter(on_back)

    # ---- in ----
    def _enter(self, on_back):
        editor, track = self.editor, self.track
        editor.flush_atmosphere_edits()
        editor._pliegue.flush_pending()
        # what the Editor shows now, to put it back
        self._previous = editor.project
        self._previous_state = editor.editor_state() if editor.project is not None else None
        self._widgets = editor.look()
        self._extras = editor.chroma_colors, editor.atmosphere, editor._pliegue.chorus, editor._presets.applied
        self._checks = [(w, w.isChecked()) for w in (editor.cb_credit, editor.cb_reduce)]  # the two `set_look` leaves alone
        self._real = editor.settings

        look, wm = track.look or self.album.look, self.album.watermark.style_fields()
        overlay = SessionSettings(self._real)
        k = look.chroma
        seed = {"chroma/mode": look.mode, "chroma/animation": round(k.animation * 100), "chroma/semantic": round(k.semantic * 100),
                "chroma/accent": round(k.accent * 100), "chroma/texture": k.texture, "chroma/reduced": k.reduced,
                "chroma/atmosphere": json.dumps(look.atmosphere.to_dict()), "wordfx/adapt_bg": look.fx.adapt_bg,
                "watermark/text": wm["wm_text"], "watermark/side": wm["wm_side"], "watermark/glyph": wm["wm_glyph"]}
        for key, value in seed.items():
            overlay.setValue(key, value)
        editor.settings = self.settings_body.settings = overlay

        moments = track.clip.cinematic.moments  # the song's own: the look must not overwrite them
        fx = replace(look.fx, mom_enabled=moments.enabled, mom_intensity=moments.intensity, mom_frequency=moments.frequency,
                     mom_min_duration_s=moments.min_duration_s, mom_letterbox=moments.letterbox,
                     mom_time_dilation=moments.time_dilation, mom_grade=moments.grade, mom_length=moments.length)
        data = look.to_dict()
        state = {"style": {**asdict(look.style), **data["style"], **wm}, "params": {**asdict(look.params), **data["params"]},
                 "fx": asdict(fx), "preset": look.preset, "chroma_colors": data["chroma_colors"],
                 "chroma_atmosphere": replace(look.atmosphere, glitch_spans=track.glitch_spans).to_dict(),
                 "pliegue": {} if track.chorus is None else {"chorus": list(track.chorus)}}
        editor.set_project(track.clip, editor_state=state)
        editor.refresh_chroma()
        self.settings_body.sync_chroma_controls()
        editor.show_album_banner(track.title, on_back)
        # what the Editor makes of this look: only a difference from it is a change the user made
        self._baseline = self._current()
        self._title, self._artist = track.clip.title, track.clip.artist

    def _current(self) -> dict:
        return TrackLook.from_dict(self.editor.current_look().to_dict()).to_dict()

    # ---- out ----
    def end(self):
        editor = self.editor
        editor.flush_atmosphere_edits()
        editor._pliegue.flush_pending()
        self._commit()
        editor.hide_album_banner()
        # clear first: putting the widgets back must not write into the song's clip
        editor.clear_project()
        editor.settings.values.clear()  # reads fall through to the user's own settings; writes still stay in memory
        editor.set_look(*self._widgets, rebuild=False)
        for widget, checked in self._checks:
            with blocked_signals(widget):
                widget.setChecked(checked)
        editor.chroma_colors, editor.atmosphere, editor._pliegue.chorus, editor._presets.applied = self._extras
        if self._previous is not None:  # still in memory: reopening a project writes its Pliegue knobs back to the settings
            editor.set_project(self._previous, editor_state=self._previous_state)
        editor.settings = self.settings_body.settings = self._real
        editor._pliegue.sync()
        self.settings_body.sync_chroma_controls()
        editor.refresh_chroma()

    def _commit(self):
        editor, track, clip = self.editor, self.track, self.editor.project
        if clip is None or not any(t is track for t in self.album.tracks):
            return
        now = self._current()
        if now != self._baseline:
            track.look = None if now == self.album.look.to_dict() else TrackLook.from_dict(now)
        track.chorus = editor._pliegue.chorus
        track.glitch_spans = editor.atmosphere.glitch_spans
        track.clip = clip  # new lyrics make a new ClipProject
        if clip.title != self._title:
            track.title = clip.title
        if clip.artist != self._artist:
            track.artist = clip.artist
