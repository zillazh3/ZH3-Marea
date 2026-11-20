"""Which words move and with which preset: resolution order, song overrides, intensity, seeds and picklability."""
import pickle

import pytest

from marea.kinetic.presets import BUILTIN, Store
from marea.wordfx import songs
from marea.wordfx.composer import seed_for
from marea.wordfx.songs import Override, SongError, kinetic_map
from tests.wordfx_baseline import make_plan

# (line, word) of the demo song's FX words and their categories: 1.3 derriten fire, 1.6 mar water, 2.2 voz growth, 3.2 eco memory,
# 4.2 pierdo loss, 6.0 Marea water, 6.2 luz light, 8.2 marea water, 8.5 corazón love
DEFAULTS = {(1, 6): "liquid-motion", (4, 2): "falling-apart", (6, 0): "liquid-motion", (8, 2): "liquid-motion", (8, 5): "heartbeat"}


def ids(plan):
    return {k: w.preset_id for k, w in plan.kinetic.items()}


def test_off_without_a_store():
    assert make_plan().kinetic == {}


def test_default_category_assignments_only_reach_fx_words():
    plan = make_plan(kinetic_store=Store())
    assert ids(plan) == DEFAULTS
    assert all(k in plan.words for k in plan.kinetic)  # nothing outside the words WordFX picked


def test_user_assignment_beats_the_default_and_unassign_restores_it():
    st = Store()
    mine = st.add("Mine", BUILTIN[2].params)
    st.assign("water", mine.id)
    assert ids(make_plan(kinetic_store=st))[(1, 6)] == mine.id
    st.assign("water", None)
    assert ids(make_plan(kinetic_store=st))[(1, 6)] == "liquid-motion"


def test_a_semantic_preset_is_never_a_categorys_and_a_deleted_one_is_ignored():
    st = Store()
    st.assignments["water"] = "lyric-semantics"
    assert (1, 6) not in make_plan(kinetic_store=st).kinetic
    st.assignments["love"] = "u-gone"
    assert ids(make_plan(kinetic_store=st))[(8, 5)] == "heartbeat"


def test_precedence_word_over_line_over_lemma_over_category():
    ov = [Override(lemma="mar", kinetic="bass-drop"),
          Override(line=1, kinetic="heartbeat"),
          Override(line=1, word=6, kinetic="shape-shift")]
    got = ids(make_plan(overrides=ov, kinetic_store=Store()))
    assert got[(1, 6)] == "shape-shift"  # word wins
    assert got[(1, 0)] == got[(1, 3)] == "heartbeat"  # the whole line moves, FX word or not
    only_lemma = ids(make_plan(overrides=[ov[0]], kinetic_store=Store()))
    assert only_lemma[(1, 6)] == "bass-drop"  # lemma beats the category default (liquid-motion)


def test_none_switches_a_word_off_and_semantic_resolves_by_category():
    got = ids(make_plan(overrides=[Override(line=8, word=5, kinetic="none")], kinetic_store=Store()))
    assert (8, 5) not in got and (8, 2) in got
    got = ids(make_plan(overrides=[Override(line=8, kinetic="lyric-semantics")], kinetic_store=Store()))
    assert got[(8, 2)] == "liquid-motion" and got[(8, 5)] == "heartbeat" and (8, 0) not in got  # plain words stay plain


def test_intensity_scales_with_the_fx_slider_and_the_word_multiplier():
    base = make_plan(kinetic_store=Store()).kinetic[(8, 5)].params.intensity
    assert base == pytest.approx(BUILTIN[2].params.intensity)
    assert make_plan(kinetic_store=Store(), intensity=0.5).kinetic[(8, 5)].params.intensity == pytest.approx(base * 0.5)
    boosted = make_plan(overrides=[Override(line=8, word=5, intensity=2.0)], kinetic_store=Store()).kinetic[(8, 5)].params.intensity
    assert boosted == pytest.approx(min(1.5, base * 2.0))
    assert make_plan(kinetic_store=Store(), intensity=0.0).kinetic == {}


def test_seed_comes_from_the_line_text_so_a_chorus_repeats_and_the_plan_pickles():
    plan = make_plan(kinetic_store=Store())
    a, b = plan.kinetic[(8, 2)], plan.kinetic[(8, 5)]
    assert a.line_seed == b.line_seed and a.line_seed != plan.kinetic[(6, 0)].line_seed
    from marea.demo_song import exact_lyrics
    from marea.wordfx.plan import _line_key
    assert a.line_seed == seed_for("baseline", _line_key(exact_lyrics().lines[8].text), 0)
    again = pickle.loads(pickle.dumps(plan))
    assert again.kinetic == plan.kinetic


# ---- songs.py -----------------------------------------------------------------------------------------------------------------
def test_parse_accepts_whole_line_and_lemma_overrides():
    (a, b, c) = songs.parse({"overrides": [{"line": 3, "kinetic": "heartbeat"}, {"lemma": "mar", "kinetic": "none"},
                                            {"line": 3, "word": 1, "kinetic": "bass-drop", "intensity": 1.2}]})
    assert (a.line, a.word, a.kinetic) == (3, None, "heartbeat") and b.lemma == "mar" and (c.word, c.intensity) == (1, 1.2)


@pytest.mark.parametrize("bad", [{"line": 3}, {"line": 3, "kinetic": 5}, {"line": -1, "kinetic": "x"}, {"kinetic": "x"},
                                 {"line": 3, "word": 1, "kinetic": "x" * 81}])
def test_parse_rejects_bad_kinetic_entries(bad):
    with pytest.raises(SongError):
        songs.parse({"overrides": [bad]})


def test_whole_line_override_does_not_disturb_the_matches():
    from marea.demo_song import exact_lyrics
    from marea.wordfx import library
    from marea.wordfx.matcher import match_lyrics

    ly, lib = exact_lyrics(), library.load(library.BUNDLED)
    raw = match_lyrics(ly, lib)
    out, vec, mult = songs.apply(raw, ly, lib, [Override(line=1, kinetic="heartbeat")])
    assert out == raw and not vec and not mult
    km = kinetic_map([Override(line=1, kinetic="heartbeat"), Override(line=1, word=2, kinetic="x"), Override(lemma="mar", kinetic="y")], ly, raw)
    assert km[(1, 2)] == "x" and km[(1, 0)] == "heartbeat" and km[(1, 6)] == "heartbeat"  # the line beats the lemma
    assert kinetic_map([Override(line=999, kinetic="x")], ly, raw) == {}


def test_save_kinetic_replaces_only_pure_kinetic_entries_and_round_trips(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(songs, "path_for", lambda tid: tmp_path / f"{tid}.json")
    hand = {"line": 1, "word": 0, "categories": ["sadness"], "kinetic": "heartbeat"}  # hand-written: also carries a category
    (tmp_path / "t.json").write_text(json.dumps({"profile": {"x": 1}, "overrides": [
        {"lemma": "tiempo", "disable": True}, hand, {"line": 2, "kinetic": "old"}, {"lemma": "mar", "kinetic": "none"}]}), encoding="utf-8")
    new = [Override(line=3, kinetic="bass-drop"), Override(line=4, word=1, kinetic="none"), Override(lemma="luz", kinetic="heartbeat")]
    songs.save_kinetic("t", new)
    raw = json.loads((tmp_path / "t.json").read_text(encoding="utf-8"))
    assert raw["profile"] == {"x": 1} and {"lemma": "tiempo", "disable": True} in raw["overrides"] and hand in raw["overrides"]
    assert {"line": 2, "kinetic": "old"} not in raw["overrides"]
    got = [(o.line, o.word, o.lemma, o.kinetic) for o in songs.load("t") if not o.categories and not o.disable]
    assert got == [(3, None, "", "bass-drop"), (4, 1, "", "none"), (None, None, "luz", "heartbeat")]
    songs.save_kinetic("t", [])  # clearing leaves the hand-written ones alone
    assert hand in json.loads((tmp_path / "t.json").read_text(encoding="utf-8"))["overrides"]


def test_save_kinetic_never_overwrites_a_broken_file_or_writes_something_unreadable(tmp_path, monkeypatch):
    monkeypatch.setattr(songs, "path_for", lambda tid: tmp_path / f"{tid}.json")
    (tmp_path / "bad.json").write_text("{nope", encoding="utf-8")
    with pytest.raises(SongError):
        songs.save_kinetic("bad", [Override(line=0, kinetic="x")])
    assert (tmp_path / "bad.json").read_text(encoding="utf-8") == "{nope"
    with pytest.raises(SongError):
        songs.save_kinetic("fresh", [Override(line=-1, kinetic="x")])
    assert not (tmp_path / "fresh.json").exists()


def test_on_start_reaches_every_kinetic_word_and_defaults_to_off():
    assert not any(k.on_start for k in make_plan(kinetic_store=Store()).kinetic.values())
    plan = make_plan(kinetic_store=Store(), kinetic_on_start=True)
    assert plan.kinetic and all(k.on_start for k in plan.kinetic.values())
    assert pickle.loads(pickle.dumps(plan)).kinetic == plan.kinetic
