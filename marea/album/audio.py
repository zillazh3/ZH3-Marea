"""Gapless album audio: probe each source, then stream every track, decoded at its native quality, into one continuous file.

Nothing here normalises, fades, trims silence or pads: the album is the exact concatenation of the decoded tracks. The only
processing is a high-quality (SoX) resample / channel conversion for a track that does not match the album's format, and
that always comes with a warning. Source files are only ever opened for reading, and the audio never goes through memory
as a whole (a 24-bit album is ~1 GB per hour).
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from marea.album.timing import AlbumTiming
from marea.i18n import t
from marea.sysutil import NO_WINDOW, find_ffmpeg, kill_tree, run_ffmpeg

CHUNK = 1 << 20
LOSSLESS_CODECS = frozenset({"flac", "alac", "wavpack", "ape", "tta", "tak", "mlp", "truehd", "shorten"})

_STREAM = re.compile(r"Stream #\d+:\d+[^:]*: Audio: (?P<codec>\w+)[^,]*, (?P<rate>\d+) Hz, (?P<layout>[^,]+)"
                     r"(?:, (?P<fmt>[a-z]+\d*p?)(?: \((?P<bits>\d+) bit\))?)?")
_DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")
_LAYOUTS = {"mono": 1, "stereo": 2, "quad": 4, "3.0": 3, "4.0": 4, "5.0": 5, "5.1": 6, "6.1": 7, "7.1": 8}


class AlbumError(ValueError):
    pass


class AlbumCancelled(Exception):
    pass


@dataclass(frozen=True)
class TrackInfo:
    """What a source file says about itself (from `ffmpeg -i`; the app ships ffmpeg only, no ffprobe)."""
    path: Path
    codec: str
    rate: int
    channels: int
    bits: int  # 0 when unknown (lossy)
    float_samples: bool
    lossless: bool
    duration_ms: float | None
    title: str = ""
    artist: str = ""
    album: str = ""
    track_no: int | None = None
    disc_no: int | None = None
    has_cover: bool = False

    @property
    def name(self) -> str:
        return self.title or self.path.stem


@dataclass(frozen=True)
class AlbumFormat:
    rate: int
    channels: int
    bits: int  # 16 or 24

    @property
    def raw(self) -> str:  # decoder output: 24-bit audio travels left-justified in 32 bits, which keeps it exact
        return "s16le" if self.bits == 16 else "s32le"

    @property
    def frame_bytes(self) -> int:
        return self.channels * (2 if self.bits == 16 else 4)


@dataclass(frozen=True)
class AlbumWarning:
    code: str  # "lossy" | "resampled" | "channels" | "depth" | "order"
    index: int  # track index
    text: str


@dataclass(frozen=True)
class AlbumAudio:
    path: Path | None  # None when only measured
    timing: AlbumTiming
    format: AlbumFormat
    warnings: tuple[AlbumWarning, ...]


# ---- probing ----
def parse_ffmetadata(text: str) -> dict[str, str]:
    """Global tags of `ffmpeg -f ffmetadata` output as {lowercase key: value}; stops at the first [STREAM]/[CHAPTER] section."""
    tags, pending = {}, ""
    for raw in text.splitlines():
        line = pending + raw
        pending = ""
        if len(line) - len(line.rstrip("\\")) & 1:  # trailing odd backslash: the value continues on the next line
            pending = line[:-1] + "\n"
            continue
        if line.startswith("["):
            break
        if not line or line[0] in ";#":
            continue
        m = re.search(r"(?<!\\)=", line)
        if m:
            tags[re.sub(r"\\(.)", r"\1", line[:m.start()]).strip().lower()] = re.sub(r"\\(.)", r"\1", line[m.end():]).strip()
    return tags


def _number(value: str | None) -> int | None:
    m = re.match(r"\s*(\d+)", value or "")
    return int(m.group(1)) if m else None


def _channels(layout: str) -> int:
    layout = layout.strip()
    if layout in _LAYOUTS:
        return _LAYOUTS[layout]
    m = re.match(r"(\d+) channels", layout)
    if m:
        return int(m.group(1))
    m = re.match(r"(\d+)\.(\d)", layout)  # 5.1(side) and friends
    return int(m.group(1)) + int(m.group(2)) if m else 2


def parse_track_info(path: Path, info_text: str, metadata: str) -> TrackInfo | None:
    """None when `ffmpeg -i` shows no audio stream."""
    m = _STREAM.search(info_text)
    if not m:
        return None
    codec, fmt = m["codec"], m["fmt"] or ""
    pcm = re.fullmatch(r"pcm_([suf])(\d+)[lb]e", codec)
    is_float = fmt.startswith(("flt", "dbl")) or bool(pcm and pcm[1] == "f")
    if m["bits"]:
        bits = int(m["bits"])
    elif pcm:
        bits = int(pcm[2])
    else:
        bits = {"s16": 16, "s16p": 16, "s32": 32, "s32p": 32}.get(fmt, 0)
    lossless = codec in LOSSLESS_CODECS or bool(pcm)
    d = _DURATION.search(info_text)
    tags = parse_ffmetadata(metadata)
    return TrackInfo(
        path=path, codec=codec, rate=int(m["rate"]), channels=_channels(m["layout"]), bits=bits if lossless else 0,
        float_samples=is_float and lossless, lossless=lossless,
        duration_ms=(int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3])) * 1000 if d else None,
        title=tags.get("title", ""), artist=tags.get("artist") or tags.get("album_artist", ""), album=tags.get("album", ""),
        track_no=_number(tags.get("track") or tags.get("tracknumber")), disc_no=_number(tags.get("disc") or tags.get("discnumber")),
        has_cover=bool(re.search(r"Video: .*\(attached pic\)", info_text)),
    )


def probe_track(path: str | Path) -> TrackInfo:
    p = Path(path).resolve()
    try:
        r = run_ffmpeg(["-hide_banner", "-nostdin", "-i", str(p), "-f", "ffmetadata", "-"], timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise AlbumError(t("errors.album.probeFailed", name=p.name)) from e
    info = parse_track_info(p, r.stderr.decode("utf-8", "replace"), r.stdout.decode("utf-8", "replace"))
    if info is None:
        raise AlbumError(t("errors.album.probeFailed", name=p.name))
    return info


def extract_cover(path: str | Path) -> bytes | None:
    """The embedded cover art as PNG, or None."""
    try:
        r = run_ffmpeg(["-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(Path(path).resolve()), "-map", "0:v:0", "-frames:v", "1",
                        "-c:v", "png", "-f", "image2pipe", "-"], timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 and r.stdout[:4] == b"\x89PNG" else None


# ---- planning ----
def plan_format(infos: list[TrackInfo]) -> AlbumFormat:
    """The most common (rate, channels) wins; the bit depth is 24 when any lossless source needs more than 16 (16 -> 24 is exact)."""
    pairs = Counter((i.rate, i.channels) for i in infos)
    rate, channels = max(pairs, key=lambda p: (pairs[p], p))
    deep = any(i.lossless and (i.float_samples or i.bits > 16) for i in infos)
    return AlbumFormat(rate, channels, 24 if deep else 16)


def plan_warnings(infos: list[TrackInfo], fmt: AlbumFormat) -> list[AlbumWarning]:
    out = []
    for i, info in enumerate(infos):
        name = info.name
        if not info.lossless:
            out.append(AlbumWarning("lossy", i, t("album.warn.lossy", name=name, codec=info.codec)))
        if info.rate != fmt.rate:
            out.append(AlbumWarning("resampled", i, t("album.warn.resampled", name=name, rate=info.rate, album_rate=fmt.rate)))
        if info.channels != fmt.channels:
            out.append(AlbumWarning("channels", i, t("album.warn.channels", name=name, channels=info.channels, album_channels=fmt.channels)))
        if info.lossless and (info.float_samples or info.bits > 24):
            out.append(AlbumWarning("depth", i, t("album.warn.depth", name=name, codec=info.codec)))
    return out + order_warnings(infos)


def order_warnings(infos: list[TrackInfo]) -> list[AlbumWarning]:
    """Tags that disagree with the order the user gave. Only reported: the order is never changed."""
    out, prev = [], None
    for i, info in enumerate(infos):
        if info.track_no is None:
            continue
        key = (info.disc_no or 1, info.track_no)
        if prev is not None and key <= prev:
            out.append(AlbumWarning("order", i, t("album.warn.order", name=info.name, track=info.track_no)))
        prev = key
    return out


# ---- building ----
def _decode_cmd(info: TrackInfo, fmt: AlbumFormat) -> list[str]:
    cmd = [find_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(info.path), "-vn", "-map", "0:a:0"]
    if info.rate != fmt.rate:
        cmd += ["-af", f"aresample=resampler=soxr:precision=28:out_sample_rate={fmt.rate}"]
    if info.channels != fmt.channels:
        cmd += ["-ac", str(fmt.channels)]
    return cmd + ["-f", fmt.raw, "-"]


def _writer_cmd(fmt: AlbumFormat, container: str, part: Path) -> list[str]:
    cmd = [find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-f", fmt.raw, "-ar", str(fmt.rate), "-ac", str(fmt.channels), "-i", "-"]
    if container == "flac":
        cmd += ["-c:a", "flac", "-sample_fmt", "s16" if fmt.bits == 16 else "s32"] + ([] if fmt.bits == 16 else ["-bits_per_raw_sample", "24"])
    else:
        cmd += ["-c:a", "pcm_s16le" if fmt.bits == 16 else "pcm_s24le", "-rf64", "auto"]
    return cmd + ["-f", container, str(part)]


def _stderr_text(f) -> str:
    f.seek(0)
    return f.read().decode("utf-8", "replace").strip()[-400:]


def build_album_audio(infos: list[TrackInfo], out: str | Path | None, container: str = "wav", *,
                      progress: Callable[[int, int, float], None] | None = None,
                      cancel: Callable[[], bool] | None = None) -> AlbumAudio:
    """Join `infos`, in the given order, into `out` (wav or flac). `progress(track, n_tracks, fraction_of_track)`; `cancel()` aborts.
    With `out=None` nothing is written: the tracks are only decoded and counted, which gives the same timing table (chapters, markers).

    The result's timing table counts the samples each decoder actually produced, which is the only length that stays in sync
    with the audio (a lossy file's metadata duration can be a few samples off)."""
    if not infos:
        raise AlbumError(t("errors.album.noTracks"))
    if container not in ("wav", "flac"):
        raise ValueError(container)
    fmt = plan_format(infos)
    warnings = plan_warnings(infos, fmt)
    out = Path(out) if out is not None else None
    part = out.with_name(out.name + ".part") if out is not None else None
    lengths: list[int] = []
    procs: list[subprocess.Popen] = []
    with tempfile.TemporaryFile() as werr, tempfile.TemporaryFile() as derr:
        try:
            writer = None
            if part is not None:
                writer = subprocess.Popen(_writer_cmd(fmt, container, part), stdin=subprocess.PIPE, stderr=werr, creationflags=NO_WINDOW)
                procs.append(writer)
            for index, info in enumerate(infos):
                derr.seek(0)
                derr.truncate()
                dec = subprocess.Popen(_decode_cmd(info, fmt), stdout=subprocess.PIPE, stderr=derr, creationflags=NO_WINDOW)
                procs.append(dec)
                expected = (info.duration_ms or 0) * fmt.rate / 1000 * fmt.frame_bytes
                done, samples, tail = 0, 0, b""
                while True:
                    if cancel and cancel():
                        raise AlbumCancelled()
                    chunk = dec.stdout.read(CHUNK)
                    if not chunk:
                        break
                    data = tail + chunk
                    cut = len(data) // fmt.frame_bytes * fmt.frame_bytes  # a decoder never splits a frame, but never trust that
                    tail = data[cut:]
                    if writer is not None:
                        try:
                            writer.stdin.write(data[:cut])
                        except (BrokenPipeError, OSError) as e:
                            raise AlbumError(t("errors.album.writeFailed", detail=_stderr_text(werr))) from e
                    samples += cut // fmt.frame_bytes
                    done += len(chunk)
                    if progress:
                        progress(index, len(infos), min(1.0, done / expected) if expected else 0.0)
                if dec.wait() != 0 or samples == 0:
                    raise AlbumError(t("errors.album.decodeFailed", name=info.path.name, detail=_stderr_text(derr)))
                lengths.append(samples)
            if writer is not None:
                writer.stdin.close()
                if writer.wait() != 0:
                    raise AlbumError(t("errors.album.writeFailed", detail=_stderr_text(werr)))
                os.replace(part, out)
        except BaseException:
            for p in procs:
                if p.poll() is None:
                    kill_tree(p.pid)
                    p.wait()
            if part is not None:
                part.unlink(missing_ok=True)
            raise
    if progress:
        progress(len(infos), len(infos), 1.0)
    return AlbumAudio(out, AlbumTiming(fmt.rate, tuple(lengths)), fmt, tuple(warnings))
