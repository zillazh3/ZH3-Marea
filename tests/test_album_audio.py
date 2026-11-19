"""Gapless album audio: bit-exact joins, formats, warnings, tags, cancel; the timing table; markers; the album project file."""
import hashlib
import wave
from fractions import Fraction

import numpy as np
import pytest

from marea.album import audio as A
from marea.album.markers import chapters_problems, chapters_txt, resolve_edl
from marea.album.model import AlbumProject, AlbumTrack, load_album, save_album
from marea.album.timing import AlbumTiming, local_ms_at_frame, shift_lyrics
from marea.model.lyrics import BgVocal, Line, Lyrics, Syllable
from marea.project import ProjectError, demo_project
from marea.sysutil import run_ffmpeg

RNG = np.random.default_rng(2026)


def noise(n, channels=2, bits=16):
    """Full-scale-ish random audio, so any change (gain, dither, resampling, a dropped sample) shows up."""
    return RNG.integers(-(1 << (bits - 1)) // 2, (1 << (bits - 1)) // 2, size=(n, channels), dtype=np.int32)


def write_source(path, pcm, rate=44100, bits=16, codec="flac", tags=None, cover=None):
    """Encode `pcm` ((n, ch) ints at `bits`) losslessly into `path`; 24-bit travels left-justified in 32 bits like the album engine."""
    ch = pcm.shape[1]
    raw = (pcm.astype("<i2") if bits == 16 else (pcm.astype(np.int64) << 8).astype("<i4")).tobytes()
    enc = {"flac": ["-c:a", "flac"], "wav": ["-c:a", "pcm_s16le" if bits == 16 else "pcm_s24le"], "alac": ["-c:a", "alac"],
           "mp3": ["-c:a", "libmp3lame", "-b:a", "320k"]}[codec]
    if codec == "flac":
        enc += ["-sample_fmt", "s16" if bits == 16 else "s32"] + ([] if bits == 16 else ["-bits_per_raw_sample", "24"])
    if codec == "alac":
        enc += ["-sample_fmt", "s16p" if bits == 16 else "s32p"] + ([] if bits == 16 else ["-bits_per_raw_sample", "24"])
    meta = [x for k, v in (tags or {}).items() for x in ("-metadata", f"{k}={v}")]
    r = run_ffmpeg(["-y", "-hide_banner", "-loglevel", "error", "-f", "s16le" if bits == 16 else "s32le", "-ar", str(rate), "-ac", str(ch), "-i", "-",
                    *enc, *meta, str(path)], input=raw, timeout=120)
    assert r.returncode == 0, r.stderr.decode()
    return path


def decode(path, fmt="s16le", channels=2):
    r = run_ffmpeg(["-v", "error", "-i", str(path), "-f", fmt, "-ac", str(channels), "-"], timeout=120)
    assert r.returncode == 0, r.stderr.decode()
    return np.frombuffer(r.stdout, dtype="<i2" if fmt == "s16le" else "<i4").reshape(-1, channels)


def build(tmp_path, paths, container="wav", **kw):
    infos = [A.probe_track(p) for p in paths]
    return build_infos(tmp_path, infos, container, **kw)


def build_infos(tmp_path, infos, container="wav", **kw):
    return A.build_album_audio(infos, tmp_path / f"album.{container}", container, **kw)


# ---- bit-exact join ----
def test_lossless_16_bit_join_is_bit_identical_to_the_sources_even_with_unicode_paths(tmp_path):
    folder = tmp_path / "Álbum [Deluxe] Ñ"
    folder.mkdir()
    parts = [noise(44100 + 123), noise(30011), noise(2 * 44100 + 1)]  # odd lengths: nothing lines up with a codec frame
    paths = [write_source(folder / "01 Ñandú [Live] á.flac", parts[0]),
             write_source(folder / "02 (wav).wav", parts[1], codec="wav"),
             write_source(folder / "03 ‘alac’.m4a", parts[2], codec="alac")]
    before = {p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) for p in paths}
    res = build(tmp_path, paths)
    assert res.format == A.AlbumFormat(44100, 2, 16) and not res.warnings
    assert res.timing.lengths == tuple(len(p) for p in parts)
    assert res.timing.starts == (0, len(parts[0]), len(parts[0]) + len(parts[1]))
    with wave.open(str(res.path)) as w:  # independent of ffmpeg: read the RIFF with the standard library
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (44100, 2, 2)
        got = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").reshape(-1, 2)
    assert np.array_equal(got, np.concatenate(parts).astype("<i2"))
    assert before == {p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) for p in paths}  # sources untouched
    assert not list(tmp_path.glob("*.part"))


def test_flac_album_decodes_to_exactly_the_concatenated_sources(tmp_path):
    parts = [noise(50001), noise(40003)]
    res = build(tmp_path, [write_source(tmp_path / "a.flac", parts[0]), write_source(tmp_path / "b.flac", parts[1])], "flac")
    assert np.array_equal(decode(res.path), np.concatenate(parts))


def test_mixed_16_and_24_bit_sources_make_a_24_bit_album_without_changing_any_sample(tmp_path):
    a, b = noise(30000, bits=24), noise(20000, bits=16)
    res = build(tmp_path, [write_source(tmp_path / "hi.flac", a, bits=24), write_source(tmp_path / "cd.flac", b)])
    assert res.format.bits == 24 and not res.warnings
    expect = np.concatenate([a.astype(np.int64) << 8, b.astype(np.int64) << 16]).astype("<i4")  # left-justified in 32 bits: 16-bit audio is << 16
    assert np.array_equal(decode(res.path, "s32le"), expect)


def test_albums_keep_each_tracks_own_silence_and_never_normalise_or_pad(tmp_path):
    quiet = np.zeros((20000, 2), dtype=np.int32)
    loud = noise(20000)
    res = build(tmp_path, [write_source(tmp_path / "s.flac", quiet), write_source(tmp_path / "l.flac", loud)])
    got = decode(res.path)
    assert len(got) == 40000 and not got[:20000].any() and np.array_equal(got[20000:], loud)


# ---- formats and warnings ----
def test_other_sample_rate_is_resampled_with_soxr_and_warned(tmp_path):
    a, b = noise(44100), noise(48000)
    res = build(tmp_path, [write_source(tmp_path / "a.flac", a), write_source(tmp_path / "b.flac", a), write_source(tmp_path / "c.flac", b, rate=48000)])
    assert res.format.rate == 44100  # the majority rate wins
    assert [(w.code, w.index) for w in res.warnings] == [("resampled", 2)]
    assert abs(res.timing.lengths[2] - 44100) <= 4 and res.timing.lengths[:2] == (44100, 44100)


def test_mono_track_is_converted_to_the_album_channel_count_and_warned(tmp_path):
    res = build(tmp_path, [write_source(tmp_path / "a.flac", noise(20000)), write_source(tmp_path / "b.flac", noise(20000)),
                           write_source(tmp_path / "m.flac", noise(20000, channels=1))])
    assert res.format.channels == 2 and [(w.code, w.index) for w in res.warnings] == [("channels", 2)]
    assert res.timing.lengths == (20000,) * 3


def test_lossy_sources_are_warned_and_their_length_comes_from_the_decoder(tmp_path):
    res = build(tmp_path, [write_source(tmp_path / "a.flac", noise(30000)), write_source(tmp_path / "b.mp3", noise(60000), codec="mp3")])
    assert [(w.code, w.index) for w in res.warnings] == [("lossy", 1)]
    assert abs(res.timing.lengths[1] - 60000) < 2500  # the encoder's delay/padding is handled by ffmpeg, never guessed
    assert len(decode(res.path)) == res.timing.total_samples


def test_tag_order_mismatch_warns_but_never_reorders(tmp_path):
    p2 = write_source(tmp_path / "x.flac", noise(20000), tags={"track": "2"})
    p1 = write_source(tmp_path / "y.flac", noise(20000), tags={"track": "1"})
    infos = [A.probe_track(p2), A.probe_track(p1)]
    res = build_infos(tmp_path, infos)
    assert [(w.code, w.index) for w in res.warnings] == [("order", 1)]
    assert [i.path for i in infos] == [p2.resolve(), p1.resolve()]


# ---- probing ----
def test_probe_reads_unicode_tags_numbers_and_embedded_cover(tmp_path):
    cover = tmp_path / "c.png"
    run_ffmpeg(["-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=32x32:d=1", "-frames:v", "1", str(cover)])
    base = write_source(tmp_path / "base.flac", noise(30000), bits=24,
                        tags={"title": "Ñandú [Live]", "artist": "Café Tacvba", "album": "Re", "track": "3/12", "disc": "1/2"})
    out = tmp_path / "Ñandú [Live].flac"
    r = run_ffmpeg(["-y", "-v", "error", "-i", str(base), "-i", str(cover), "-map", "0:a", "-map", "1:v", "-c", "copy", "-disposition:v", "attached_pic", str(out)])
    assert r.returncode == 0, r.stderr.decode()
    i = A.probe_track(out)
    assert (i.title, i.artist, i.album, i.track_no, i.disc_no) == ("Ñandú [Live]", "Café Tacvba", "Re", 3, 1)
    assert (i.codec, i.rate, i.channels, i.bits, i.lossless, i.float_samples, i.has_cover) == ("flac", 44100, 2, 24, True, False, True)
    assert A.extract_cover(out)[:4] == b"\x89PNG" and A.extract_cover(base) is None


def test_probe_rejects_files_that_are_not_audio(tmp_path):
    bad = tmp_path / "notes.flac"
    bad.write_text("not audio")
    with pytest.raises(A.AlbumError):
        A.probe_track(bad)


def test_parsers_handle_real_ffmpeg_output_shapes():
    assert A.parse_ffmetadata(";FFMETADATA1\ntitle=A\\=B\\; C\nTRACKNUMBER=4\nlyrics=one\\\ntwo\n[STREAM]\ntitle=ignored\n") == {
        "title": "A=B; C", "tracknumber": "4", "lyrics": "one\ntwo"}
    from pathlib import Path
    for line, expect in [
        ("Stream #0:0: Audio: flac, 44100 Hz, stereo, s32 (24 bit)", ("flac", 44100, 2, 24, True)),
        ("Stream #0:0: Audio: flac, 96000 Hz, stereo, s16", ("flac", 96000, 2, 16, True)),
        ("Stream #0:0[0x1](und): Audio: alac (alac / 0x63616C61), 48000 Hz, stereo, s32p (24 bit)", ("alac", 48000, 2, 24, True)),
        ("Stream #0:0: Audio: pcm_s24le ([1][0][0][0] / 0x0001), 48000 Hz, stereo, s32, 4608 kb/s", ("pcm_s24le", 48000, 2, 24, True)),
        ("Stream #0:0: Audio: mp3 (mp3float), 48000 Hz, mono, fltp, 320 kb/s", ("mp3", 48000, 1, 0, False)),
        ("Stream #0:0[0x1](und): Audio: aac (LC) (mp4a / 0x6134706D), 44100 Hz, 5.1(side), fltp, 256 kb/s", ("aac", 44100, 6, 0, False)),
    ]:
        i = A.parse_track_info(Path("x"), f"  Duration: 00:03:20.50, start: 0\n  {line}\n", "")
        assert (i.codec, i.rate, i.channels, i.bits, i.lossless) == expect
        assert i.duration_ms == 200500
    assert A.parse_track_info(Path("x"), "Stream #0:0: Video: png, 64x64", "") is None


# ---- cancel / failure ----
def test_cancel_leaves_no_partial_album(tmp_path):
    paths = [write_source(tmp_path / f"{i}.flac", noise(200000)) for i in range(2)]
    infos = [A.probe_track(p) for p in paths]
    calls = []
    with pytest.raises(A.AlbumCancelled):
        build_infos(tmp_path, infos, cancel=lambda: calls.append(1) or len(calls) > 2)
    assert not list(tmp_path.glob("album.*"))


def test_a_track_that_cannot_decode_fails_cleanly(tmp_path):
    good = A.probe_track(write_source(tmp_path / "g.flac", noise(20000)))
    broken = tmp_path / "b.flac"
    broken.write_bytes(b"fLaC" + b"\x00" * 64)
    bad = A.TrackInfo(broken, "flac", 44100, 2, 16, False, True, 1000.0)
    with pytest.raises(A.AlbumError):
        build_infos(tmp_path, [good, bad])
    assert not list(tmp_path.glob("album.*"))


def test_empty_album_is_an_error(tmp_path):
    with pytest.raises(A.AlbumError):
        A.build_album_audio([], tmp_path / "x.wav")


# ---- timing table ----
def test_frame_to_local_time_is_exact_and_does_not_drift_over_an_hour():
    rate, fps = 44100, 60
    lengths = tuple(rate * 200 + 7 * i + 3 for i in range(18))  # ~60 min, every track a few stray samples long
    timing = AlbumTiming(rate, lengths)
    last = len(lengths) - 1
    for frame in (0, 1, 12345, int(timing.total_samples * fps / rate) - 1):
        i = timing.track_at(round(frame * rate / fps))
        got = local_ms_at_frame(frame, fps, rate, timing.start_sample(i))
        exact = (Fraction(frame, fps) - Fraction(timing.start_sample(i), rate)) * 1000
        assert abs(got - float(exact)) < 1e-9
    # a click lyric placed at the exact last sample of the last track stays on that sample after shifting
    start = timing.start_sample(last)
    lyr = Lyrics([Line(0, 100, syllables=[Syllable("x", 0, 100)])])
    shifted = shift_lyrics(lyr, timing.start_ms(last))
    assert abs(shifted.lines[0].start - start * 1000 / rate) <= 0.5 and shifted.lines[0].start != 0


def test_timing_lookup_and_validation():
    t = AlbumTiming(48000, (100, 50, 25))
    assert t.starts == (0, 100, 150) and t.total_samples == 175
    assert [t.track_at(s) for s in (0, 99, 100, 149, 150, 174, 9999, -5)] == [0, 0, 1, 1, 2, 2, 2, 0]
    assert AlbumTiming.from_dict(t.to_dict()) == t
    for bad in ({"rate": 0, "lengths": [1]}, {"rate": 44100, "lengths": [0]}, {"rate": 44100, "lengths": "x"}, {}):
        with pytest.raises(ValueError):
            AlbumTiming.from_dict(bad)


def test_shift_lyrics_moves_every_time_and_leaves_the_original_alone():
    lyr = Lyrics([Line(1000, 3000, syllables=[Syllable("a", 1000, 1500), Syllable("b", 1500, 3000)],
                       bg=[BgVocal(2000, 2500, [Syllable("c", 2000, 2500)])])], credit="X", writers=["W"])
    out = shift_lyrics(lyr, 10_000.4)
    line, bg = out.lines[0], out.lines[0].bg[0]
    assert (line.start, line.end, [(s.begin, s.end) for s in line.syllables]) == (11000, 13000, [(11000, 11500), (11500, 13000)])
    assert (bg.start, bg.end, bg.syllables[0].begin, bg.syllables[0].end) == (12000, 12500, 12000, 12500)
    assert (out.credit, out.writers) == ("X", ["W"]) and lyr.lines[0].start == 1000 and lyr.lines[0].bg[0].syllables[0].begin == 2000


# ---- markers ----
def test_chapters_and_their_problems():
    assert chapters_txt(["One", "  Two  ", ""], [0, 185_000, 4_000_000]) == "0:00 One\n3:05 Two\n1:06:40 Track 3\n"
    assert chapters_problems([0, 185_000, 400_000], 600_000) == []
    assert chapters_problems([0, 5_000], 20_000) == [("tooFew", None), ("tooShort", 0)]


def test_resolve_edl_has_one_frame_markers_on_a_one_hour_timeline():
    edl = resolve_edl("Re", ["Uno", "Dos | live"], [0, 44100 * 10], 44100, fps=60)
    assert edl == ("TITLE: Re\nFCM: NON-DROP FRAME\n\n"
                   "001  001      V     C        01:00:00:00 01:00:00:01 01:00:00:00 01:00:00:01  \n |C:ResolveColorBlue |M:Uno |D:1\n\n"
                   "002  001      V     C        01:00:10:00 01:00:10:01 01:00:10:00 01:00:10:01  \n |C:ResolveColorBlue |M:Dos / live |D:1\n")


# ---- project file ----
def test_album_project_roundtrip_reorder_and_safety(tmp_path):
    infos = [A.probe_track(write_source(tmp_path / f"{n}.flac", noise(20000), tags={"title": n, "track": str(k)})) for k, n in enumerate("abc", 1)]
    album = AlbumProject("Re", "Café", [AlbumTrack.from_info(i) for i in infos], AlbumTiming(44100, (20000,) * 3))
    album.tracks[1].clip = demo_project()  # only a track with lyrics (a clip) can be cinematic or have an audio offset
    album.tracks[1].cinematic, album.tracks[1].lyrics_link, album.tracks[1].clip.audio_offset_ms = True, "https://open.spotify.com/track/x", 12.5
    album.tracks[0].cinematic = True  # no clip: ignored
    assert not album.tracks[0].cinematic and album.tracks[0].lyrics_status == "missing" and album.tracks[1].lyrics_status == "word"
    path = save_album(album, tmp_path / "re.marea-album.json")
    back = load_album(path)
    assert [t.title for t in back.tracks] == ["a", "b", "c"] and back.timing == album.timing and back.tracks[1].cinematic
    assert back.tracks[1].info == infos[1] and (back.tracks[1].lyrics_link, back.tracks[1].offset_ms) == ("https://open.spotify.com/track/x", 12.5)
    assert back.tracks[0].clip is None and back.tracks[1].clip.audio_file == infos[1].path and back.tracks[1].clip.title == "Marea de luz"
    assert back.lyric_shift_ms(1) == 20000 * 1000 / 44100 + 12.5
    back.move(0, 2)
    assert [t.title for t in back.tracks] == ["b", "c", "a"] and back.timing is None  # reordered by hand only; the table is stale
    raw = path.read_text(encoding="utf-8").replace(str(infos[0].path).replace("\\", "\\\\"), "\\\\\\\\server\\\\share\\\\x.flac")
    bad = tmp_path / "unc.json"
    bad.write_text(raw, encoding="utf-8")
    with pytest.raises(ProjectError):
        load_album(bad)
    for junk in ("{", '{"schema": "other"}', '{"schema": "marea.album", "version": 9, "tracks": []}'):
        (tmp_path / "j.json").write_text(junk, encoding="utf-8")
        with pytest.raises(ProjectError):
            load_album(tmp_path / "j.json")
