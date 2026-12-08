"""Results kept on disk between runs: the helper, and each thing it remembers."""
import os
from dataclasses import fields
from types import SimpleNamespace

import numpy as np
import pytest

from marea import diskcache
from marea.album import moments as album_moments
from marea.audio import analysis, local
from marea.wordfx import audiofeat


def keep(compute, name="n", cap=1000):
    return diskcache.remembered("k", name, compute, lambda f: f.read_text(encoding="utf-8"), lambda h, v: h.write(v.encode()), cap)


def never(*a, **k):
    pytest.fail("computed again")


def test_a_value_is_computed_once_and_a_damaged_file_again():
    assert keep(lambda: "one") == "one" and keep(never) == "one"
    file = diskcache.root() / "k" / "n"
    file.write_bytes(b"\xff\xfe\xff")  # not text
    assert keep(lambda: "two") == "two" and keep(never) == "two"
    assert [f.name for f in file.parent.iterdir()] == ["n"]  # no leftover of the writing
    assert keep(lambda: None, "blank") is None and not (file.parent / "blank").exists()


def test_a_folder_that_cannot_be_written_still_gives_the_value(monkeypatch, tmp_path):
    (tmp_path / "taken").write_text("a file where the folder should be")
    monkeypatch.setattr(diskcache, "root", lambda: tmp_path / "taken")
    assert keep(lambda: "one") == "one"


def test_the_longest_unused_files_go_past_the_cap(tmp_path):
    for i, name in enumerate(("old", "mid", "new")):
        (tmp_path / name).write_bytes(b"x" * 400)
        os.utime(tmp_path / name, (1000 + i, 1000 + i))
    diskcache._prune(tmp_path, 900)
    assert sorted(f.name for f in tmp_path.iterdir()) == ["mid", "new"]


def same(a, b):
    for f in fields(a):
        x, y = getattr(a, f.name), getattr(b, f.name)
        if isinstance(x, np.ndarray):
            assert x.dtype == y.dtype and np.array_equal(x, y), f.name
        else:
            assert type(x) is type(y) or isinstance(x, float), f.name
            assert x == y, f.name


def song(seconds=12):
    t = np.arange(48000 * seconds) / 48000
    beat = (t * 2) % 1.0
    mono = np.sin(2 * np.pi * 70 * t) * np.exp(-beat * 12) * (t % 6 < 4) + 0.05 * np.random.default_rng(3).standard_normal(len(t))
    return np.stack([mono, mono], axis=1).astype(np.float32)


def test_audio_analysis_and_features_come_back_as_they_were_computed(monkeypatch):
    samples = song()
    first = analysis.analyze_audio(samples)
    stem = samples[::3, 0].copy()
    plain, voiced = audiofeat.analyze(samples, 48000, analysis=first), audiofeat.analyze(samples, 48000, stem=stem, analysis=first)
    assert voiced.from_stem and not plain.from_stem and first.beats_ms and first.accents_ms
    monkeypatch.setattr(analysis, "_compute_analysis", never)
    monkeypatch.setattr(audiofeat, "_measure", never)
    again = samples.copy()  # another array with the same audio, as after reopening the song
    same(first, analysis.analyze_audio(again))
    for stats, vocal in ((plain, None), (voiced, stem)):
        stored = audiofeat.analyze(again, 48000, stem=vocal, analysis=first)
        same(stats, stored)
        assert np.array_equal(stats.strain_curve, stored.strain_curve)


def test_a_stored_album_track_is_not_decoded_again(monkeypatch, tmp_path):
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"only its identity matters here")
    monkeypatch.setattr(local, "decode", lambda path: song(6))
    monkeypatch.setattr(audiofeat, "find_cached_stem", lambda path: None)
    info = SimpleNamespace(path=audio)
    album_moments._ANALYSES.clear()
    first, stats = album_moments.track_audio(info, stats=True)
    album_moments._ANALYSES.clear()  # as in a new run of the app
    monkeypatch.setattr(local, "decode", never)
    stored, stored_stats = album_moments.track_audio(info, stats=True)
    album_moments._ANALYSES.clear()
    same(first, stored)
    same(stats, stored_stats)
