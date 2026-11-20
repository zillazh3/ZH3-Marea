"""Oleaje studio logic without Qt: what is previewed, the plan it uses, the tween and where assignments are saved."""
import json

import pytest

from marea.demo_song import exact_lyrics
from marea.kinetic import KineticParams
from marea.kinetic.presets import NONE, BUILTIN, PresetError, Store, load_store
from marea.kinetic.studio import STUDIO_ID, AssignModel, Tween, free_lyrics, line_lyrics, plan_for, sung_lines
from marea.wordfx import library, rules as rules_mod, songs

LIB, RULES = library.load(library.BUNDLED), rules_mod.load(rules_mod.BUNDLED)


def test_free_text_gets_even_timing_and_a_bounded_word_count():
    ly, (lo, hi) = free_lyrics("la marea sube despacio")
    sy = ly.lines[0].syllables
    assert [s.text for s in sy] == ["la", "marea", "sube", "despacio"]
    assert [s.end - s.begin for s in sy] == [450] * 4 and sy[0].begin == 1500 and lo == 0 and hi > sy[-1].end
    assert len(free_lyrics("palabra " * 50)[0].lines[0].syllables) == 12
    assert free_lyrics("   ")[0].lines[0].text  # empty text falls back to the sample


def test_a_selected_line_keeps_its_real_timing():
    src = exact_lyrics()
    i = sung_lines(src)[1]
    ly, (lo, hi) = line_lyrics(src, i)
    line = src.lines[i]
    assert len(ly.lines) == 1 and ly.lines[0] is line and lo == max(0, line.start - 1500) and hi == line.end + 2500
    assert line_lyrics(src, 9999) is None


def test_the_plan_moves_every_word_of_the_line_with_the_edited_params():
    ly, _ = free_lyrics("la marea sube despacio")
    params = KineticParams(behavior="wave", amp=0.9)
    plan = plan_for(ly, params, LIB, RULES)
    assert sorted(plan.kinetic) == [(0, 0), (0, 1), (0, 2), (0, 3)]
    assert {k.preset_id for k in plan.kinetic.values()} == {STUDIO_ID}
    assert all(k.params.behavior == "wave" and k.params.amp == 0.9 for k in plan.kinetic.values())


def test_a_tween_glides_numbers_jumps_switches_and_is_instant_when_reduced():
    a, b = KineticParams(behavior="wave", amp=0.2, trails=False), KineticParams(behavior="wave", amp=1.0, trails=True)
    tw = Tween(a, 1.0)
    tw.to(b, 10.0)
    mid = tw.at(10.5)
    assert mid.amp == pytest.approx(0.6) and mid.trails is True
    assert not tw.done(10.5) and tw.at(11.0) == b and tw.done(11.0)
    tw.to(a, 20.0, duration=0.0)  # reduced motion
    assert tw.done(20.0) and tw.at(20.0) == a
    tw.to(b, 30.0, duration=1.0)
    tw.to(a, 30.5)  # retargeting mid-way starts from where it was
    assert tw.at(30.5).amp == pytest.approx(0.6)


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.setattr(songs, "path_for", lambda tid: tmp_path / f"{tid}.json")
    return AssignModel(Store(), "song", exact_lyrics(), tmp_path / "presets.json"), tmp_path


def test_assignments_are_saved_to_the_presets_and_the_song_files(model):
    m, tmp = model
    m.set_category("water", BUILTIN[0].id)
    m.set_category("love", NONE)
    assert load_store(tmp / "presets.json").assignments == {"water": BUILTIN[0].id, "love": NONE}
    m.set_category("water", None)
    assert "water" not in load_store(tmp / "presets.json").assignments
    line = m.lines()[1]
    m.set_line(line.index, "bass-drop")
    m.set_word(line.index, 0, NONE)
    again = AssignModel(Store(), "song", exact_lyrics(), tmp / "presets.json")
    assert again.assigned(line.index) == "bass-drop" and again.assigned(line.index, 0) == NONE
    again.set_line(line.index, None)
    assert [(o.line, o.word) for o in songs.load("song") if o.kinetic] == [(line.index, 0)]


def test_lemma_entries_and_hand_written_overrides_survive_edits(model):
    m, tmp = model
    (tmp / "song.json").write_text(json.dumps({"overrides": [{"lemma": "mar", "kinetic": "heartbeat"}, {"lemma": "luz", "disable": True}]}))
    m = AssignModel(Store(), "song", exact_lyrics(), tmp / "presets.json")
    m.set_line(0, "bass-drop")
    raw = json.loads((tmp / "song.json").read_text())["overrides"]
    assert {"lemma": "mar", "kinetic": "heartbeat"} in raw and {"lemma": "luz", "disable": True} in raw and {"line": 0, "kinetic": "bass-drop"} in raw


def test_failures_leave_state_and_files_alone(model):
    m, tmp = model
    with pytest.raises(songs.SongError):
        m.set_line(0, "no-such-preset")
    assert m.entries == {} and not (tmp / "song.json").exists()
    with pytest.raises(PresetError):
        m.set_category("water", "no-such-preset")
    assert m.store.assignments == {}
    nosong = AssignModel(Store())
    assert not nosong.has_song and nosong.lines() == []
    with pytest.raises(songs.SongError):
        nosong.set_line(0, "heartbeat")
