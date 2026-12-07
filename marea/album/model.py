"""Album project: the ordered tracks the user added, what Marea knows about each, and the album's timing table.

Saved as `.marea-album.json` next to nothing else: it references the source audio by path and never copies or edits it.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from marea.album.audio import TrackInfo
from marea.album.timing import AlbumTiming
from marea.model.chroma import clean_spans
from marea.model.pliegue import clean_chorus
from marea.presets.look import TrackLook
from marea.presets.schema import FIELDS, _clean
from marea.render.scene import Style
from marea.project import ClipProject, ProjectError, project_from_dict, project_to_dict
from marea.i18n import t
from marea.sysutil import is_local_path

ALBUM_SCHEMA = "marea.album"
ALBUM_VERSION = 2


@dataclass
class AlbumWatermark:
    """One watermark for the whole video. The defaults are what albums drew before it could be set."""
    on: bool = True
    text: str = Style.wm_text
    side: str = Style.wm_side
    glyph: bool = Style.wm_glyph
    alpha: float = Style.wm_alpha

    def style_fields(self) -> dict:
        return {"wm_text": self.text if self.on else "", "wm_side": self.side, "wm_glyph": self.glyph, "wm_alpha": self.alpha}

    @classmethod
    def from_dict(cls, data) -> "AlbumWatermark":
        data = data if isinstance(data, dict) else {}
        out = cls()
        for name, key in (("text", "wm_text"), ("side", "wm_side"), ("glyph", "wm_glyph"), ("alpha", "wm_alpha")):
            _, _, kind, extra = FIELDS[key]
            setattr(out, name, _clean(kind, extra, data.get(name), getattr(out, name)))
        out.on = data.get("on") is not False
        return out


@dataclass
class AlbumTrack:
    info: TrackInfo  # what the file says (tags, format); title/artist below are the editable copies
    title: str
    artist: str
    lyrics_link: str = ""  # Spotify / Apple Music link that fixes a wrong automatic lyrics match
    clip: ClipProject | None = None  # lyrics, cover, cinematic and background of this track; None until lyrics were found
    ambiguous: bool = False  # the automatic match had close rivals: worth a look
    look: TrackLook | None = None  # None = the album's default look
    chorus: tuple | None = None  # Pliegue chorus lines marked by hand (this song only); None = detected
    glitch_spans: tuple = ()  # Chroma glitch spans edited by hand (this song only)

    @classmethod
    def from_info(cls, info: TrackInfo) -> "AlbumTrack":
        return cls(info, info.title or info.path.stem, info.artist)

    @property
    def lyrics_status(self) -> str:
        """"missing" | "line" (synced by line) | "word" (synced by word)."""
        if self.clip is None:
            return "missing"
        return "line" if self.clip.lyrics.kind == "line" else "word"

    @property
    def cinematic(self) -> bool:
        """The album's "Cinematic" column: the song's cinematic video and/or its emotional moments."""
        return bool(self.clip and (self.clip.cinematic.enabled or self.clip.cinematic.moments.enabled))

    @cinematic.setter
    def cinematic(self, on: bool):
        if self.clip is not None:
            # both: the album has no video import, so the moments are what this column visibly switches
            self.clip.cinematic.enabled = self.clip.cinematic.moments.enabled = bool(on)

    @property
    def offset_ms(self) -> float:
        """Audio offset against the lyrics, same convention as ClipProject.audio_offset_ms."""
        return self.clip.audio_offset_ms if self.clip else 0.0


@dataclass
class AlbumProject:
    title: str = ""
    artist: str = ""
    tracks: list[AlbumTrack] = field(default_factory=list)
    timing: AlbumTiming | None = None  # set once the album audio has been built
    path: Path | None = None  # where it was saved
    look: TrackLook = field(default_factory=TrackLook)  # the default for every track without its own
    watermark: AlbumWatermark = field(default_factory=AlbumWatermark)

    def look_for(self, i: int) -> TrackLook:
        return self.tracks[i].look or self.look

    def move(self, src: int, dst: int):
        """Drag-to-reorder: the only way the order changes (it is never re-sorted automatically)."""
        self.tracks.insert(dst, self.tracks.pop(src))
        self.timing = None  # the joined audio no longer matches

    def insert(self, index: int, track: AlbumTrack):
        self.tracks.insert(index, track)
        self.timing = None

    def remove(self, index: int) -> AlbumTrack:
        self.timing = None
        return self.tracks.pop(index)

    def lyric_shift_ms(self, i: int) -> float:
        """Add this to a track's lyric times to place them on the album clock (needs `timing`)."""
        return self.timing.start_ms(i) + self.tracks[i].offset_ms


def _info_to_dict(i: TrackInfo) -> dict:
    return {"path": str(i.path), "codec": i.codec, "rate": i.rate, "channels": i.channels, "bits": i.bits, "float": i.float_samples,
            "lossless": i.lossless, "duration_ms": i.duration_ms, "title": i.title, "artist": i.artist, "album": i.album,
            "track_no": i.track_no, "disc_no": i.disc_no, "has_cover": i.has_cover}


def _info_from_dict(d: dict) -> TrackInfo:
    path = d.get("path")
    if not isinstance(path, str) or not path or not is_local_path(path):  # a UNC path would leak credentials on open
        raise ProjectError(t("errors.album.badTrack", detail=str(path)))
    try:
        return TrackInfo(Path(path), str(d["codec"]), int(d["rate"]), int(d["channels"]), int(d["bits"]), bool(d["float"]),
                         bool(d["lossless"]), d.get("duration_ms"), str(d.get("title", "")), str(d.get("artist", "")),
                         str(d.get("album", "")), d.get("track_no"), d.get("disc_no"), bool(d.get("has_cover")))
    except (KeyError, TypeError, ValueError) as e:
        raise ProjectError(t("errors.album.badTrack", detail=str(e))) from e


def album_to_dict(album: AlbumProject) -> dict:
    return {"schema": ALBUM_SCHEMA, "version": ALBUM_VERSION, "title": album.title, "artist": album.artist,
            "look": album.look.to_dict(), "watermark": asdict(album.watermark),
            "timing": album.timing.to_dict() if album.timing else None,
            "tracks": [{"info": _info_to_dict(t.info), "title": t.title, "artist": t.artist, "lyrics_link": t.lyrics_link,
                        "ambiguous": t.ambiguous, "clip": project_to_dict(t.clip) if t.clip else None,
                        "look": t.look.to_dict() if t.look else None, "chorus": None if t.chorus is None else list(t.chorus),
                        "glitch_spans": [list(span) for span in t.glitch_spans]} for t in album.tracks]}


def _v1_to_v2(raw: dict) -> dict:
    """v1 albums only ever rendered Standard with the default watermark."""
    return {**raw, "version": 2, "look": TrackLook().to_dict(), "watermark": asdict(AlbumWatermark())}


MIGRATIONS = {1: _v1_to_v2}  # v -> transform to v+1


def album_from_dict(raw: dict) -> AlbumProject:
    if not isinstance(raw, dict) or raw.get("schema") != ALBUM_SCHEMA:
        raise ProjectError(t("errors.album.notAlbum"))
    version = raw.get("version")
    if type(version) is not int or not 1 <= version <= ALBUM_VERSION:
        raise ProjectError(t("errors.album.badVersion", version=version))
    for v in range(version, ALBUM_VERSION):
        raw = MIGRATIONS[v](raw)
    tracks = raw.get("tracks")
    if not isinstance(tracks, list):
        raise ProjectError(t("errors.album.badTrack", detail="tracks"))
    out = []
    for d in tracks:
        if not isinstance(d, dict) or not isinstance(d.get("info"), dict):
            raise ProjectError(t("errors.album.badTrack", detail="track"))
        info = _info_from_dict(d["info"])
        clip = project_from_dict(d["clip"])[0] if isinstance(d.get("clip"), dict) else None
        if clip is not None:
            clip.audio_file = info.path  # the clip's audio is always the album track's own file
        out.append(AlbumTrack(info, str(d.get("title", "")), str(d.get("artist", "")), str(d.get("lyrics_link", "")), clip,
                              bool(d.get("ambiguous")), TrackLook.from_dict(d["look"]) if isinstance(d.get("look"), dict) else None,
                              clean_chorus(d.get("chorus")), clean_spans(d.get("glitch_spans"))))
    timing = None
    if raw.get("timing") is not None:
        try:
            timing = AlbumTiming.from_dict(raw["timing"])
        except ValueError as e:
            raise ProjectError(t("errors.album.badTrack", detail="timing")) from e
        if len(timing.lengths) != len(out):
            timing = None  # stale table: the audio gets rebuilt
    return AlbumProject(str(raw.get("title", "")), str(raw.get("artist", "")), out, timing,
                        look=TrackLook.from_dict(raw.get("look")), watermark=AlbumWatermark.from_dict(raw.get("watermark")))


def save_album(album: AlbumProject, path: str | Path) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(album_to_dict(album), ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(dir=out.parent, prefix=f".{out.stem}_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(tmp_name, out)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    album.path = out
    return out


def load_album(path: str | Path) -> AlbumProject:
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ProjectError(t("errors.album.cantRead", error=str(e))) from e
    album = album_from_dict(raw)
    album.path = p
    return album
