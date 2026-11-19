"""Per-track metadata and lyrics for an album: the file's own tags first, the catalog (Spotify/Deezer) as fallback, then the lyrics chain.

Blocking (network): run it off the UI thread. `services` is `marea.ui.services.Services` (or anything with the same methods).
"""
from __future__ import annotations

from dataclasses import dataclass

import skia

from marea.album.audio import extract_cover
from marea.album.model import AlbumTrack
from marea.demo_cover import demo_cover
from marea.project import ClipProject
from marea.providers.errors import ProviderError
from marea.providers.track import Track


@dataclass
class Resolution:
    clip: ClipProject | None  # None: no synced lyrics found (or the lookup failed)
    ambiguous: bool = False
    error: str = ""


def _decode(data: bytes | None) -> skia.Image | None:
    return skia.Image.MakeFromEncoded(skia.Data.MakeWithCopy(data)) if data else None


def find_track(services, at: AlbumTrack) -> tuple[Track | None, bool]:
    """The catalog entry for a track: the pasted link when there is one, otherwise the best ranked search hit.

    Returns (track, ambiguous). With Spotify connected the entry carries a Spotify id, which is what Spicy Lyrics needs;
    without it the lyrics chain falls back to LRCLIB."""
    link = at.lyrics_link.strip()
    if link:
        tracks, _ = services.search_tracks(link)
        return (tracks[0] if tracks else None), False
    duration = round(at.info.duration_ms) if at.info.duration_ms else None
    ranked, ambiguous = services.resolve_metadata(title=at.title, artist=at.artist, duration_ms=duration)
    return (ranked[0].track if ranked else None), ambiguous


def resolve_track(services, at: AlbumTrack) -> Resolution:
    try:
        track, ambiguous = find_track(services, at)
        lyrics = services.fetch_lyrics_for_track(track) if track else None
        if lyrics is None:
            return Resolution(None, ambiguous)
        cover = _decode(extract_cover(at.info.path)) if at.info.has_cover else None  # the file's own art wins over the catalog's
        if cover is None and track.cover_url:
            try:
                cover = _decode(services.cover_bytes(track.cover_url))
            except ProviderError:
                pass  # a placeholder cover is better than no clip
    except ProviderError as e:
        return Resolution(None, error=str(e))
    clip = ClipProject(lyrics, at.title or track.title, at.artist or track.artist, cover or demo_cover(label=False), track=track,
                       audio_file=at.info.path, album=at.info.album or track.album)
    return Resolution(clip, ambiguous)


def apply_resolution(at: AlbumTrack, res: Resolution):
    """Store the result on the track, keeping what the user already set on an existing clip (cinematic, background, audio offset)."""
    at.ambiguous = res.ambiguous
    if res.clip is None:
        return
    old = at.clip
    if old is not None:
        res.clip.cinematic, res.clip.background, res.clip.audio_offset_ms = old.cinematic, old.background, old.audio_offset_ms
    at.clip = res.clip
