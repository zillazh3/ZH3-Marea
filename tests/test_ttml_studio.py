"""TTML Studio: page flow with a fake worker and player, timeline gestures, tags, user stems and role suggestions."""
import json
import re
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QObject, QPoint, Qt, Signal
from PySide6.QtTest import QTest
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QLineEdit

from marea.lab.align_job import TAGS, format_draft_line, tag_of, text_request_lines
from marea.lab.alignment import Alignment, Line, Word
from marea.lab.ttml_out import export_ttml
from marea.model.lyrics import parse_ttml
from marea.project import project_from_ttml
from marea.ui import sidebar
from marea.ui.ttml_studio import StudioPage
from marea.ui.ttml_studio.timeline import HEAD_W, RULER_H, WAVE_H, line_tag
from tests.test_lab_align_job import DEMO, fake_sidecar

ROOT = Path(__file__).resolve().parents[1]


class FakeRunner(QObject):
    stage = Signal(str)
    done = Signal(str, dict)
    failed = Signal(str, str)
    cancelled = Signal()

    def __init__(self):
        super().__init__()
        self.calls = []

    def ask(self, cmd, **params):
        self.calls.append((cmd, params))

    def cancel(self):
        self.calls.append(("cancel", {}))

    def close(self):
        pass

    def deliver(self, cmd, data):
        self.done.emit(cmd, data)


class FakeAudio:
    """The slice of PreviewAudioPlayer the page uses, with a clock the test moves by hand."""

    def __init__(self):
        self.pos, self.playing, self.plays = 0.0, False, []

    def set_samples(self, samples, offset_ms=None):
        pass

    def play(self, song_ms, range_ms, offset_ms):
        self.pos, self.playing = song_ms, True
        self.plays.append((song_ms, range_ms))
        return True

    def pause(self):
        self.playing = False

    stop = pause

    @property
    def is_playing(self):
        return self.playing

    def current_song_ms(self):
        return self.pos if self.playing else None


def studio_page(make_window, tmp_path, monkeypatch=None):
    """A main window with the demo TTML loaded and a Studio page wired to a fake worker and a fake audio device."""
    ttml = tmp_path / "cancion.ttml"
    ttml.write_bytes(DEMO.read_bytes())
    win = make_window()
    project = project_from_ttml(ttml)
    project.audio_file = tmp_path / "audio.wav"
    project.audio_file.write_bytes(b"x")
    project.audio_samples = (0.3 * np.sin(np.arange(48000 * 60) / 20.0)).astype(np.float32).repeat(2).reshape(-1, 2)
    win.load_project(project)
    from marea.ui.ttml_studio import page as page_mod
    page_mod.prerequisites = lambda *a, **k: None  # the prerequisites have their own test
    page_mod.run_async = lambda fn, ok, err: ok(fn())  # the worker thread is exercised in the app; tests want it deterministic
    runner = FakeRunner()
    page = StudioPage(win.editor, runner=runner, player=FakeAudio())
    page.resize(1200, 800)
    page.show()
    return win, page, runner


@pytest.fixture
def studio(make_window, tmp_path):
    from marea.ui.ttml_studio import page as page_mod
    real = page_mod.prerequisites, page_mod.run_async
    win, page, runner = studio_page(make_window, tmp_path)
    yield page, runner, page.player, win
    page_mod.prerequisites, page_mod.run_async = real
    page.close()


def synced(page, runner, conf=0.9):
    page.prepare.set_lang("es")
    page.prepare.btn_sync.click()
    cmd, params = runner.calls[-1]
    assert cmd == "align"
    runner.deliver("align", fake_sidecar(page.skeleton, lambda i: 0, conf=conf))
    return params


def click_clip(page, line, zone="body"):
    tl = page.timeline
    r = tl._clip_rect(line)
    x = {"body": r.center().x(), "start": r.left() + 1, "end": r.right() - 1}[zone]
    return QPoint(int(x), int(r.center().y()))


# ---------------- wiring ----------------

def test_the_sidebar_has_a_studio_page_that_is_built_on_the_first_visit(make_window):
    win = make_window()
    assert win._studio is None
    assert win.sidebar.buttons[4].label == "TTML Studio" and win.pages.widget(4) is win.page_studio
    win.sidebar.buttons[4].click()
    assert isinstance(win._studio, StudioPage) and win.pages.currentWidget() is win.page_studio
    assert win._studio.stack.currentIndex() == 0  # no song yet: an empty state, not a broken form
    assert sidebar.OLEAJE == 5 and win.pages.widget(sidebar.OLEAJE) is win.page_oleaje


def test_every_studio_icon_is_a_valid_original_svg_and_no_emoji_reach_the_ui():
    icons = sorted((ROOT / "assets" / "icons").glob("studio-*.svg"))
    assert len(icons) >= 23
    for f in icons:
        data = f.read_bytes()
        assert QSvgRenderer(data).isValid(), f.name
        assert b"currentColor" in data and b"<text" not in data
    emoji = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50\u2705]")
    for lang in ("en", "es"):
        strings = json.dumps(json.load(open(ROOT / "assets" / "i18n" / f"{lang}.json", encoding="utf-8"))["studio"], ensure_ascii=False)
        assert not emoji.search(strings), lang


def test_every_i18n_key_the_studio_uses_exists_in_both_languages():
    en, es = (json.load(open(ROOT / "assets" / "i18n" / f"{l}.json", encoding="utf-8")) for l in ("en", "es"))

    def has(d, key):
        for part in key.split("."):
            d = d.get(part) if isinstance(d, dict) else None
        return d is not None

    used = set()
    for f in (ROOT / "marea" / "ui" / "ttml_studio").glob("*.py"):
        used |= set(re.findall(r'"((?:studio|lab)\.[A-Za-z0-9_.]+|nav\.ttmlStudio)"', f.read_text(encoding="utf-8")))
    used |= {f"studio.stems.{k}" for k in ("lead", "backing", "vocals")} | {f"studio.stems.pick.{k}" for k in ("lead", "backing", "vocals")}
    used |= {f"studio.tag.{t}" for t in TAGS}
    used |= {f"studio.issue.{k}" for k in ("block", "warn", "pending", "zero_len", "role", "approx", "low_conf", "overlap")}
    missing = sorted(k for k in used if not (has(en, k) and has(es, k)))
    assert not missing, missing


# ---------------- tags ----------------

def test_tags_parse_to_roles_and_feat_means_the_second_agent():
    lines = text_request_lines(["(lead) uno", "dos", "(backing) tres", "(Harmony) cuatro", "(feat) cinco"])
    assert [(l["text"], l.get("role"), l.get("agent"), l.get("bg")) for l in lines] == [
        ("uno", "lead", "v1", False), ("dos", None, None, None), ("tres", "backing", None, True),
        ("cuatro", "harmony", None, True), ("cinco", "duet", "v2", False)]


def test_a_parenthesized_lyric_or_an_old_bracket_tag_stays_plain_text():
    lines = text_request_lines(["(oh oh) it goes", "[backing] old", "(feat)", "(unknown) x"])
    assert [l["text"] for l in lines] == ["(oh oh) it goes", "[backing] old", "(feat)", "(unknown) x"]
    assert all("role" not in l for l in lines)


def test_draft_lines_are_written_back_with_the_same_tags():
    assert [format_draft_line(e) for e in (
        {"text": "a", "role": "lead", "agent": "v1"}, {"text": "b", "role": "backing", "bg": True}, {"text": "c", "role": "adlib", "bg": True},
        {"text": "d", "role": "duet", "agent": "v2"}, {"text": "e", "role": "harmony"}, {"text": "f", "role": "uncertain"})] == [
        "a", "(backing) b", "(backing) c", "(feat) d", "(harmony) e", "f"]
    assert tag_of({"role": "lead", "agent": "v2"}) == "feat"


def test_removing_a_tag_from_a_draft_line_is_a_decision_not_a_typo():
    draft = [{"text": "oh", "role": "backing", "bg": True, "start": 100, "end": 500, "role_confidence": 0.5}]
    kept = text_request_lines(["(backing) oh"], draft)[0]
    assert kept["hint"] == [100, 500] and kept["role_confidence"] == 0.5
    assert "hint" not in text_request_lines(["oh"], draft)[0]


def test_a_feat_line_exports_as_agent_v2_and_the_player_draws_it_on_the_right():
    left = Line(1000, 2000, [Word("hola", 1000, 2000)], id="L0")
    right = Line(2500, 3500, [Word("hey", 2500, 3500)], id="L1", role="duet", agent="v2")
    parsed = parse_ttml(export_ttml(Alignment(5000, [left, right])))
    assert [l.agent for l in parsed.lines] == ["v1", "v2"]


# ---------------- sync flow ----------------

def test_a_ttml_project_syncs_and_opens_the_editor_with_every_clip(studio):
    page, runner, _, _ = studio
    assert page.mode == "ttml" and page.stack.currentIndex() == 1
    p = page.prepare
    assert p.ed_text.isReadOnly() and not p.chips.isVisibleTo(page) and p.ed_text.toPlainText().splitlines()[0] == "Camino solo por la ciudad"
    assert "(backing)" in p.ed_text.toPlainText() and "(backing)" in p.lb_count.text()  # the lines are shown with their tags before they are aligned
    params = synced(page, runner)
    assert params["lang"] == "es" and "stems" not in params
    assert page.stack.currentIndex() == 2 and page.session is page.timeline.session
    assert len(page.session.alignment.lines) == len(page.timeline._layer) > 5
    assert page.btn_prepare.isVisibleTo(page)


def test_user_stems_travel_with_the_request_and_the_pipeline_remembers_them(studio):
    page, runner, _, _ = studio
    p = page.prepare
    p.set_mode("split")
    assert not p.cb_layers.isVisibleTo(p) and p.stems_mode == "split" and not p.want_sep() and not p.want_layers()
    p.btn_sync.click()
    assert runner.calls == [] and "Elige primero" in page.lb_progress.text()  # a half-filled mode is refused before any work
    p.set_file("lead", "C:/x/lead.wav")
    p.set_file("backing", "C:/x/backing.wav")
    p.set_lang("es")
    p.btn_sync.click()
    cmd, params = runner.calls[-1]
    assert params["stems"] == {"lead": "C:/x/lead.wav", "backing": "C:/x/backing.wav"} and params["separate"] == "" and params["karaoke"] == ""
    data = fake_sidecar(page.skeleton, lambda i: 0)
    runner.deliver("align", {**data, "stems": params["stems"]})
    assert page.session.alignment.pipeline["stems"] == params["stems"]
    assert [c.itemData(i) for c in (page.cb_source,) for i in range(c.count())] == ["mix", "lead", "backing"]


def test_vocals_mode_keeps_the_lead_backing_option_and_hides_separation(studio):
    p = studio[0].prepare
    p.set_mode("vocals")
    assert p.cb_layers.isVisibleTo(p) and p.stems() == {"vocals": ""} and not p.want_layers()
    p.cb_layers.setChecked(True)
    assert p.want_layers()  # splitting lead from backing is an extra step on top of the person's all-vocals file


# ---------------- editing gestures ----------------

def test_dragging_a_clip_edge_trims_it_and_undo_restores_it(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    tl, session = page.timeline, page.session
    line = session.alignment.lines[1]
    start, end = line.start, line.end
    tl._set_view(max(0, start - 2000), 12000)
    p = click_clip(page, line, "end")
    QTest.mousePress(tl, Qt.LeftButton, Qt.NoModifier, p)
    QTest.mouseMove(tl, QPoint(p.x() - 40, p.y()))
    QTest.mouseRelease(tl, Qt.LeftButton, Qt.NoModifier, QPoint(p.x() - 40, p.y()))
    after = session.find(line.id)[1]
    assert after.start == start and after.end < end and after.end % 10 == 0 and after.leaves[-1].manual_override
    assert page.btn_undo.isEnabled()
    page._undo()
    assert session.find(line.id)[1].end == end


def test_dragging_a_clip_body_moves_the_whole_line_with_its_words(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    tl, session = page.timeline, page.session
    line = session.alignment.lines[2]
    words = [(w.start, w.end) for w in line.words]
    start = line.start
    tl._set_view(max(0, start - 2000), 12000)
    p = click_clip(page, line)
    QTest.mousePress(tl, Qt.LeftButton, Qt.NoModifier, p)
    QTest.mouseMove(tl, QPoint(p.x() + 30, p.y()))
    QTest.mouseRelease(tl, Qt.LeftButton, Qt.NoModifier, QPoint(p.x() + 30, p.y()))
    moved = session.find(line.id)[1]
    delta = moved.start - start
    assert delta > 0 and [(w.start - delta, w.end - delta) for w in moved.words] == words


def test_nudge_keys_and_the_song_edges(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    line = page.session.alignment.lines[0]
    page._select(line.id)
    start = line.start
    page._nudge(100)
    assert page.session.find(line.id)[1].start == start + 100
    page._nudge(-10_000_000)
    assert page.session.find(line.id)[1].start == 0 and "no se aplic" not in page.lb_progress.text().lower()  # it stops at the edge, no warning


def test_retagging_a_clip_to_feat_moves_it_to_the_feat_lane_as_agent_v2(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    line = page.session.alignment.lines[0]
    page._select(line.id)
    page._retag("feat")
    moved = page.session.find(line.id)[1]
    assert (moved.role, moved.agent, line_tag(moved)) == ("duet", "v2", "feat")
    page.timeline.refresh()
    assert page.timeline._lane_top("feat") > page.timeline._lane_top("lead")


def test_splitting_at_the_playhead_cuts_between_words(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    line = page.session.alignment.lines[0]
    page._select(line.id)
    cut = line.words[2].start
    page._seek(cut + 5)
    before = len(page.session.alignment.lines)
    page._split_here()
    assert len(page.session.alignment.lines) == before + 1
    assert page.session.find(line.id)[1].end <= cut


def test_dragging_in_the_wave_selects_a_range_and_a_click_only_seeks(studio):
    page, runner, audio, _ = studio
    synced(page, runner)
    tl = page.timeline
    tl._set_view(0, 10000)
    y = RULER_H + WAVE_H // 2
    a, b = QPoint(HEAD_W + 100, y), QPoint(HEAD_W + 300, y)
    QTest.mousePress(tl, Qt.LeftButton, Qt.NoModifier, a)
    QTest.mouseMove(tl, b)
    QTest.mouseRelease(tl, Qt.LeftButton, Qt.NoModifier, b)
    assert tl.selection and tl.selection[0] < tl.selection[1]
    page._toggle_play()
    assert audio.plays[-1] == (tl.selection[0], (0.0, tl.selection[1])) and audio.playing
    page._toggle_play()
    QTest.mouseClick(tl, Qt.LeftButton, Qt.NoModifier, a)
    assert tl.selection is None and abs(page._cursor - tl._ms(a.x())) < 20


def test_wheel_zoom_keeps_the_time_under_the_cursor(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    tl = page.timeline
    tl._set_view(0, 20000)
    anchor = tl._ms(HEAD_W + 200)
    tl.zoom(0.5, anchor)
    assert abs(tl._ms(HEAD_W + 200) - anchor) < 5 and tl.view[1] - tl.view[0] == pytest.approx(10000)
    tl.fit()
    assert tl.view[0] == 0 and tl.view[1] == pytest.approx(tl._duration)


def test_playback_stops_at_the_end_and_playing_a_clip_adds_a_little_context(studio):
    page, runner, audio, _ = studio
    synced(page, runner)
    line = page.session.alignment.lines[3]
    page._play_clip(line.id)
    start, (lo, hi) = audio.plays[-1]
    assert start == max(0, line.start - 300) and hi == min(page._duration(), line.end + 500)
    audio.pos = hi + 1
    page._tick()
    assert not audio.playing and not page.timer.isActive()


def test_export_waits_until_every_pending_candidate_is_decided(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    assert page.btn_export.isEnabled()
    page.session.alignment.lines[0].review_state = "pending"
    page._after_edit()
    assert not page.btn_export.isEnabled()


def test_preview_sends_lyrics_to_the_editor_without_losing_the_session(studio):
    page, runner, _, win = studio
    synced(page, runner)
    page._preview()
    assert win.editor.project.lyrics.manual_override and page.session is not None
    page._sync_project()  # the Editor now holds our preview: it must not reset the work in progress
    assert page.session is not None and page.stack.currentIndex() == 2
    page._back()
    assert win.editor.project is page._orig_project


# ---------------- user stems in the worker ----------------

def test_user_stems_are_padded_within_tolerance_and_refused_beyond_it(tmp_path, monkeypatch):
    from sidecar import stages
    ctx = stages.Ctx("r", lambda **kw: None, tmp_path / "cache", set())
    n = 16000 * 10
    lengths = {"a.wav": n - 160, "b.wav": n + 400, "c.wav": n - 4000}
    monkeypatch.setattr(stages, "ffmpeg_pcm", lambda ctx, path, ff: np.ones(lengths[Path(path).name], np.float32))
    for name in lengths:
        (tmp_path / name).write_bytes(name.encode())
    out = stages.user_stems(ctx, "sha", {"vocals": str(tmp_path / "a.wav")}, "ffmpeg", n)
    pcm = np.load(out["vocals"])
    assert len(pcm) == n and pcm[-1] == 0 and pcm[0] == 1  # padded with silence at the end, never shifted
    assert len(np.load(stages.user_stems(ctx, "sha", {"vocals": str(tmp_path / "b.wav")}, "ffmpeg", n)["vocals"])) == n
    with pytest.raises(stages.StageError, match="same start"):
        stages.user_stems(ctx, "sha", {"vocals": str(tmp_path / "c.wav")}, "ffmpeg", n)
    with pytest.raises(stages.StageError, match="together"):
        stages.user_stems(ctx, "sha", {"lead": str(tmp_path / "a.wav")}, "ffmpeg", n)
    assert stages.user_stems(ctx, "sha", None, "ffmpeg", n) == {}


def test_lead_and_backing_files_skip_both_separation_models(tmp_path, monkeypatch):
    from sidecar import models, stages
    from tests.test_lab_pipeline import VOCAB, emissions
    ctx = stages.Ctx("r", lambda **kw: None, tmp_path / "cache", set())
    n = 16000 * 6
    pcm = tmp_path / "pcm.npy"
    np.save(pcm, np.zeros(n, np.float32))
    lp, eg = tmp_path / "lp.npy", tmp_path / "eg.npy"
    np.save(lp, emissions(300, [((50, 55), "a"), ((80, 85), "b")]))
    np.save(eg, np.ones(300))
    seen = []
    monkeypatch.setattr(stages, "decode", lambda *a: {"audio_sha256": "abc", "pcm_path": str(pcm), "samples": n, "duration_ms": 6000})
    monkeypatch.setattr(stages, "emissions", lambda *a: (seen.append(a[-1]), lp)[1])
    monkeypatch.setattr(stages, "energy", lambda *a: eg)
    monkeypatch.setattr(stages, "ffmpeg_pcm", lambda *a: np.zeros(n, np.float32))
    monkeypatch.setattr(stages, "separate_lead_backing", lambda *a, **k: pytest.fail("the user's stems replace the separator"))
    monkeypatch.setattr(models, "load_vocab", lambda *a: (VOCAB, 0))
    for name in ("lead.wav", "back.wav"):
        (tmp_path / name).write_bytes(name.encode())
    stems = {"lead": str(tmp_path / "lead.wav"), "backing": str(tmp_path / "back.wav")}
    line = {"id": "B", "words": [["b"]], "hint": [1600, 2400], "role": "backing", "bg": True, "source_stem": "backing"}
    result = stages.align(ctx, "", "", "es", [line], device="cpu", stems=stems)
    assert any(s.startswith("backing:user:") for s in seen) and result["stems"] == stems
    assert result["lines"][0]["source_stem"] == "backing"


# ---------------- detection without separated vocals ----------------

def tone(f0, ms, rate=16000):
    t = np.arange(int(rate * ms / 1000)) / rate
    return sum(np.sin(2 * np.pi * f0 * k * t) / k for k in (1, 2, 3)).astype(np.float32) * 0.15


def test_two_registers_a_fifth_apart_are_suggested_as_a_featured_singer():
    from sidecar.layers import suggest_roles
    pieces, lines, at = [], [], 0
    for i in range(8):
        f0 = 130.0 if i not in (2, 5, 6) else 330.0
        pieces.append(tone(f0, 900))
        lines.append({"text": f"l{i}", "start": at, "end": at + 900, "role": "uncertain"})
        at += 900
    found = suggest_roles(np.concatenate(pieces), lines)
    assert sorted(found) == [2, 5, 6]
    assert all(v["agent"] == "v2" and v["role"] == "duet" and v["role_confidence"] < 0.6 for v in found.values())


def test_a_melody_inside_one_voice_is_never_split_into_two_singers():
    from sidecar.layers import suggest_roles
    freqs = [196, 220, 233, 262, 247, 220, 196, 175]
    pcm = np.concatenate([tone(f, 900) for f in freqs])
    lines = [{"text": "x", "start": i * 900, "end": (i + 1) * 900, "role": "uncertain"} for i in range(len(freqs))]
    assert suggest_roles(pcm, lines) == {}


def test_whisper_parentheses_and_echoes_become_low_confidence_backing():
    from sidecar.layers import suggest_backing
    lines = [{"text": "I will always love you", "role": "uncertain"}, {"text": "love you", "role": "uncertain"},
             {"text": "(ooh)", "role": "uncertain"}, {"text": "Something else entirely", "role": "uncertain"}]
    found = suggest_backing(lines)
    assert sorted(found) == [1, 2] and found[2]["text"] == "ooh" and all(v["role_confidence"] < 0.6 for v in found.values())


# ---------------- critique fixes: progress, safety, keyboard ----------------

def test_a_running_job_shows_a_bar_the_stage_and_the_elapsed_time_and_clears_with_the_view(studio):
    page, runner, _, _ = studio
    page.prepare.set_lang("es")
    page.prepare.btn_sync.click()
    assert page.bar.isVisibleTo(page) and not page.prepare.btn_sync.isEnabled()
    runner.stage.emit("Decodificando…")
    assert page.lb_progress.text().startswith("Decodificando… · 0:0")
    assert page.lb_progress.objectName() == "Muted"  # the faint caption was unreadable for a minute-long wait
    runner.deliver("align", fake_sidecar(page.skeleton, lambda i: 0))
    assert not page.bar.isVisibleTo(page) and page.stack.currentIndex() == 2 and "Sincronizado" in page.lb_progress.text()
    page._to_prepare()
    assert page.lb_progress.text() == ""


def test_replacing_edited_work_asks_first_and_cancel_keeps_everything(studio, monkeypatch):
    page, runner, _, _ = studio
    synced(page, runner)
    session = page.session
    page._select(session.alignment.lines[0].id)
    page._nudge(100)
    asked = []
    monkeypatch.setattr(page, "_ask_discard", lambda: (asked.append(1), "cancel")[1])
    n = len(runner.calls)
    page.prepare.btn_sync.click()
    assert asked and len(runner.calls) == n and page.session is session  # nothing was sent, nothing was lost
    monkeypatch.setattr(page, "_ask_discard", lambda: "discard")
    page.prepare.btn_sync.click()
    assert len(runner.calls) == n + 1


def test_an_unedited_session_is_replaced_without_asking(studio, monkeypatch):
    page, runner, _, _ = studio
    synced(page, runner)
    monkeypatch.setattr(page, "_ask_discard", lambda: pytest.fail("no edits, no question"))
    page.prepare.btn_sync.click()


def test_every_edit_is_autosaved_and_the_autosave_reopens(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    path = page._autosave_path()
    path.unlink(missing_ok=True)  # other tests share this folder
    assert not path.exists()
    line = page.session.alignment.lines[0]
    start = line.start
    page._select(line.id)
    page._nudge(100)
    page._nudge(0)
    assert not path.exists() and page.autosave_timer.isActive()  # debounced: a burst of edits is one write
    page._write_autosave()
    assert path.exists()
    page.load_alignment(path)
    assert page.session.find(line.id)[1].start == start + 100  # the saved copy holds the moved clip


def test_first_export_asks_where_and_the_next_one_reuses_it(studio, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    page, runner, _, _ = studio
    synced(page, runner)
    asked = []
    target = tmp_path / "out" / "mine.ttml"
    target.parent.mkdir()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (asked.append(a[2]), (str(target), ""))[1])
    page._approve()
    assert len(asked) == 1 and (tmp_path / "out" / "mine.ttml").exists()
    page._approve()
    assert len(asked) == 1 and len(list((tmp_path / "out").glob("mine*.ttml"))) == 2  # never overwrites: a second file with a new name
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: ("", ""))
    page._export_path = None
    page._approve()  # cancelling the dialog exports nothing
    assert len(list((tmp_path / "out").glob("*.ttml"))) == 2


def test_trimming_over_a_neighbour_applies_without_any_warning(studio):
    page, runner, _, win = studio
    synced(page, runner)
    first, second = page.session.alignment.lines[:2]
    shown = []
    page.notify = lambda *a, **k: shown.append(a)
    page._trimmed(first.id, first.start, second.end)  # grown right over the next clip
    page._trimmed(second.id, second.start + 10, second.start + 60)  # and cut to a sliver
    assert shown == [] and page.session.find(second.id)[1].end == second.start + 60


def test_undo_and_redo_walk_the_same_history(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    line = page.session.alignment.lines[0]
    start = line.start
    page._select(line.id)
    page._nudge(100)
    page._nudge(100)
    page._undo()
    assert page.session.find(line.id)[1].start == start + 100 and page.btn_redo.isEnabled()
    page._redo()
    assert page.session.find(line.id)[1].start == start + 200 and not page.btn_redo.isEnabled()
    page._undo()
    page._nudge(10)  # a new edit ends the redo branch
    assert not page.btn_redo.isEnabled()


def test_tab_walks_the_clips_in_time_order_and_escape_backs_out_one_level(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    tl = page.timeline
    order = [l.id for l in tl._ordered()]
    assert tl.step_clip(1) and tl.selected == order[0]
    assert tl.step_clip(1) and tl.selected == order[1]
    assert tl.step_clip(-1) and tl.selected == order[0] and not tl.step_clip(-1)
    assert "from" in tl.accessibleDescription() or "de " in tl.accessibleDescription()
    tl.set_range((1000, 2000))
    page._escape()
    assert tl.selection is None and tl.selected == order[0]
    page._escape()
    assert tl.selected == ""


def test_clicking_a_clip_drops_the_time_range_so_only_one_selection_shows(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    tl = page.timeline
    line = page.session.alignment.lines[1]
    tl._set_view(max(0, line.start - 2000), 12000)
    tl.set_range((0, 1000))
    p = click_clip(page, line)
    QTest.mousePress(tl, Qt.LeftButton, Qt.NoModifier, p)
    QTest.mouseRelease(tl, Qt.LeftButton, Qt.NoModifier, p)
    assert tl.selection is None and tl.selected == line.id


def test_the_clock_shows_position_and_total_and_follows_the_playhead(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    assert page.lb_time.text() == "0:00.00 / 0:54.00"
    page._seek(12340)
    assert page.lb_time.text().startswith("0:12.34 /")


def test_ruler_labels_drop_fractions_for_whole_second_steps():
    from marea.ui.ttml_studio.timeline import fmt_ruler
    assert fmt_ruler(65000, 5000) == "1:05" and fmt_ruler(65500, 100) == "1:05.50"


def test_clip_text_is_readable_on_every_lane_color_in_both_themes():
    from PySide6.QtGui import QColor
    from marea.ui import theme
    from marea.ui.ttml_studio.timeline import _ink, _luminance, lane_color
    try:
        for name in ("dark", "light"):
            theme.current = theme.THEMES[name]
            for tag in TAGS:
                fill = QColor(lane_color(tag))
                ink = _ink(fill)
                hi, lo = sorted((_luminance(fill), _luminance(ink)), reverse=True)
                assert (hi + 0.05) / (lo + 0.05) >= 4.5, (name, tag)
    finally:
        theme.current = theme.THEMES["dark"]


def test_session_redo_and_line_moves_stop_at_the_song_edges():
    from marea.lab.ttml_in import from_ttml
    from marea.lab.align_job import apply_result
    from marea.lab.session import Session
    raw = DEMO.read_bytes()
    out = apply_result(from_ttml(raw, 54000), fake_sidecar(from_ttml(raw, 54000), lambda i: 0))
    s = Session(out, raw)
    line = s.alignment.lines[0]
    words = [(w.start, w.end) for w in line.words]
    assert s.shift(line.id, 100) == [] and s.find(line.id)[1].words[0].start == words[0][0] + 100
    assert s.undo() and s.redo() and s.find(line.id)[1].words[0].start == words[0][0] + 100
    assert s.shift(line.id, -10_000_000) == [] and s.find(line.id)[1].start == 0  # a move stops at the song's edge instead of refusing
    assert s.undo()
    before = len(s._undo)
    assert s.trim(line.id, line.start + 20, line.end - 20) == [] and len(s._undo) == before + 1  # both edges are one undo step


def test_the_header_offers_the_way_to_the_other_view_only_when_there_is_one(studio):
    page, runner, _, _ = studio
    assert not page.btn_edit.isVisibleTo(page) and not page.btn_prepare.isVisibleTo(page)  # no session yet: one view, nothing to go back to
    synced(page, runner)
    assert page.btn_prepare.isVisibleTo(page) and not page.btn_edit.isVisibleTo(page)
    page.btn_prepare.click()
    assert page.stack.currentIndex() == 1 and page.btn_edit.isVisibleTo(page) and not page.btn_prepare.isVisibleTo(page)
    page.btn_edit.click()
    assert page.stack.currentIndex() == 2


def test_playback_repaints_only_the_cursor_not_the_waveform(studio, monkeypatch):
    """The cursor moved 30 times a second and each move redrew the waveform pixel by pixel: ~100 ms per frame, which starved the audio."""
    page, runner, _, _ = studio
    synced(page, runner)
    tl = page.timeline
    tl.grab()
    built = []
    monkeypatch.setattr(tl, "_paint_static", lambda *a: built.append(1))
    for ms in range(1000, 3000, 33):
        tl.set_playhead(float(ms))
        tl.grab()
    assert built == []  # the cached layer was reused for every cursor move
    tl.zoom(0.5)
    tl.grab()
    assert built == [1]  # a view change does redraw it, once


def test_a_whole_song_of_peaks_is_cheap_to_draw():
    import time
    from PySide6.QtWidgets import QWidget
    from marea.lab.session import Session
    from marea.ui.ttml_studio.timeline import StudioTimeline, compute_peaks
    peaks, rms = compute_peaks((0.3 * np.random.default_rng(1).standard_normal((48000 * 60, 2))).astype(np.float32))
    assert len(peaks) == len(rms) == 6000 and (rms <= peaks + 1e-6).all()
    tl = StudioTimeline()
    tl.resize(1400, 520)
    tl.set_session(Session(Alignment(60000, [])))
    tl.set_peaks(peaks, rms, 60000.0)
    t0 = time.perf_counter()
    tl.grab()
    assert time.perf_counter() - t0 < 0.25  # was ~0.1 s per frame at 30 fps before the cache; one rebuild now stays well under this


def test_a_trim_or_move_is_never_refused_and_the_alignment_stays_exportable():
    from marea.lab import alignment as A
    from marea.lab.ttml_in import from_ttml
    from marea.lab.align_job import apply_result
    from marea.lab.session import Session
    raw = DEMO.read_bytes()
    out = apply_result(from_ttml(raw, 54000), fake_sidecar(from_ttml(raw, 54000), lambda i: 0))
    s = Session(out, raw)
    first, second = s.alignment.lines[0], s.alignment.lines[1]
    ids = [first.id, second.id]
    clean = A.validate(s.alignment)
    for uid in ids:  # cut deep past the first words, past the last ones, and down to the smallest clip
        line = s.find(uid)[1]
        assert s.trim(uid, line.start + (line.end - line.start) * 3 // 4, line.end) == []
        line = s.find(uid)[1]
        assert s.trim(uid, line.start, line.start + 50) == [] and s.find(uid)[1].end - s.find(uid)[1].start == 50
        assert s.trim(uid, 0, 54000) == []  # and grown over every neighbour
    assert s.shift(ids[1], first.start - second.start) == [] and s.shift(ids[0], 5000) == []  # clips may sit on top of each other
    assert A.validate(s.alignment) == clean and s.undo()


def test_a_backing_line_tied_to_a_far_main_line_is_relinked_and_never_stretches_it():
    import re
    from marea.lab.align_job import apply_result
    from marea.lab.session import Session
    from marea.lab.ttml_in import from_ttml
    from marea.lab.ttml_out import export_ttml
    raw = DEMO.read_bytes()
    out = apply_result(from_ttml(raw, 54000), fake_sidecar(from_ttml(raw, 54000), lambda i: 0))
    s = Session(out, raw)
    mains = [l for l in s.alignment.lines if not l.bg]
    echo, far = mains[1], mains[-1]
    assert s.set_identity(echo.id, "backing", "v1") == []
    s.find(echo.id)[1].ref = {"parent": far.id}  # a stale link, like the one an old session or a renumbering leaves behind
    s = Session(s.alignment)  # loading heals it
    assert s.find(echo.id)[1].ref.get("parent") != far.id
    s.find(echo.id)[1].ref = {"parent": far.id}
    assert s.shift(echo.id, 0) == [] and s.trim(echo.id, echo.start, echo.end - 10) == []  # an edit heals it too
    assert s.find(echo.id)[1].ref.get("parent") != far.id
    spans = re.findall(rb'<p begin="([^"]+)" end="([^"]+)"', export_ttml(s.alignment, None, allow_pending=True))
    assert max(_ms(e) - _ms(b) for b, e in spans) < 15_000  # no paragraph swallows half the song



def _ms(clock: bytes) -> int:
    m, sec = clock.decode().split(":")[-2:]
    return int((int(m) * 60 + float(sec)) * 1000)


# ---------------- lyric sheet, alerts, clipboard, gutter ----------------

def test_the_sheet_and_the_timeline_share_one_selection(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    lines = page.session.alignment.lines
    page.sheet.setCurrentItem(page.sheet.item_for(lines[2].id), 1)
    assert page.timeline.selected == lines[2].id and page.ed_line.text() == lines[2].text
    QTest.mouseClick(page.timeline, Qt.LeftButton, Qt.NoModifier, click_clip(page, lines[0]))
    assert page.sheet.currentItem() is page.sheet.item_for(lines[0].id)
    echo = next(l for l in lines if l.bg)
    assert page.sheet.item_for(echo.id).parent() is page.sheet.item_for(echo.ref["parent"])


def test_copy_paste_at_the_playhead_takes_the_backing_voices_along(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    echo = next(l for l in page.session.alignment.lines if l.bg)
    host = page.session.find(echo.ref["parent"])[1]
    before = len(page.session.alignment.lines)
    page._select(host.id)
    active(page, page.timeline)
    QTest.keyClick(page.timeline, Qt.Key_C, Qt.ControlModifier)
    page._cursor = 44000.0
    QTest.keyClick(page.timeline, Qt.Key_V, Qt.ControlModifier)
    made = [page.session.find(i)[1] for i in page.timeline.selected_ids]
    assert len(page.session.alignment.lines) == before + 2 and sorted(m.start for m in made)[0] == 44000
    page._undo()
    assert len(page.session.alignment.lines) == before


def test_insert_adds_a_line_at_the_playhead_and_opens_its_text(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    page._cursor = 50000.0
    page._insert()
    line = page.session.find(page.timeline.selected)[1]
    assert (line.start, line.end) == (50000, 52000) and page.sheet.state() == page.sheet.State.EditingState


def test_an_alert_marker_selects_its_line_and_says_why(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    page.session.alignment.lines[2].review_state = "pending"
    page._after_edit()
    page.timeline.fit()
    uid = page.session.alignment.lines[2].id
    x = next(x for x, i in page.timeline._markers() if i == uid)
    QTest.mouseClick(page.timeline, Qt.LeftButton, Qt.NoModifier, QPoint(int(x) + 5, RULER_H + 6))
    assert page.timeline.selected == uid and not page.btn_export.isEnabled() and "3" in page.btn_export.toolTip()
    assert "Bloquea" in page.lb_context.text() and "Bloquea" in page.sheet.item_for(uid).toolTip(1)


def active(page, widget):
    """Qt shortcuts only fire in the active window."""
    page.activateWindow()
    widget.setFocus()
    QTest.qWait(20)


def test_typing_in_a_sheet_cell_is_typing_not_shortcuts(studio):
    page, runner, player, _ = studio
    synced(page, runner)
    page._cursor = 50000.0
    active(page, page.timeline)
    page._insert()
    uid = page.timeline.selected
    editor = QApplication.focusWidget()
    assert isinstance(editor, QLineEdit)
    editor.selectAll()
    QTest.keyClicks(editor, "uno 2 s")
    QTest.keyClick(editor, Qt.Key_Return)
    for _ in range(100):  # Qt queues the commit, and the sheet defers its report one more turn
        if page.session.find(uid)[1].text != "Nueva línea":
            break
        QTest.qWait(10)
    line = page.session.find(uid)[1]
    assert line.text == "uno 2 s" and line_tag(line) == "lead" and not player.plays
    active(page, page.sheet)
    QTest.keyClick(page.sheet, Qt.Key_2)
    assert line_tag(page.session.find(uid)[1]) == "backing"
    QTest.keyClick(page.sheet, Qt.Key_Space)
    assert player.plays


def test_the_lyrics_gutter_numbers_verses_and_points_at_odd_tags():
    from marea.ui.ttml_studio.lyric_editor import gutter_rows
    rows = gutter_rows(["(backing) oh", "uno", "(backing) uno", "", "(backin) dos", "tres (yeah)"])
    assert [r[0] for r in rows] == ["–", "1", "1a", "", "2", "3"]
    assert [bool(r[2]) for r in rows] == [True, False, False, False, True, True]


def test_an_edit_updates_the_sheet_in_place_and_rebuilds_it_only_when_the_rows_change(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    sheet, uid = page.sheet, page.session.alignment.lines[0].id
    page._select(uid)
    row, text = sheet.item_for(uid), page.session.find(uid)[1].text
    page._nudge(100)
    assert sheet.item_for(uid) is row and sheet.currentItem() is row
    row.setText(1, "   ")  # refused by the session: the cell must go back to the real text
    page._after_edit()
    assert sheet.item_for(uid) is row and row.text(1) == text
    page._delete()
    page._undo()
    assert sheet.item_for(uid) is not row and sheet.item_for(uid).text(1) == text


def test_reloading_the_sources_forgets_decoded_stems_but_keeps_the_mix(studio):
    page, runner, _, _ = studio
    synced(page, runner)
    mix = page._samples["mix"]
    page._samples["vocals"], page._peaks["vocals"] = object(), object()
    page._load_sources()
    assert "vocals" not in page._samples and "vocals" not in page._peaks
    assert page._samples["mix"] is mix


def test_back_to_the_editor_reloads_the_sources_only_when_a_stem_file_changed(studio, monkeypatch):
    page, runner, _, _ = studio
    synced(page, runner)
    page._samples["vocals"] = old = object()
    page.btn_edit.click()
    assert page._samples["vocals"] is old
    monkeypatch.setattr(page.prepare, "stems", lambda: {"vocals": "other.wav"})
    page.btn_edit.click()
    assert "vocals" not in page._samples


def test_dragging_a_clip_does_not_redraw_the_waveform(studio, monkeypatch):
    page, runner, _, _ = studio
    synced(page, runner)
    tl, line = page.timeline, page.session.alignment.lines[1]
    tl._set_view(max(0, line.start - 2000), 12000)
    tl.grab()
    drawn = []
    monkeypatch.setattr(tl, "_paint_wave", lambda *a: drawn.append(1))
    p = click_clip(page, line)
    QTest.mousePress(tl, Qt.LeftButton, Qt.NoModifier, p)
    QTest.mouseMove(tl, QPoint(p.x() + 30, p.y()))
    tl.grab()
    assert drawn == []
    QTest.mouseRelease(tl, Qt.LeftButton, Qt.NoModifier, QPoint(p.x() + 30, p.y()))
    tl.grab()  # the drop may add an overlap lane, which resizes the wave: a redraw is right there
    drawn.clear()
    tl.zoom(0.5)
    tl.grab()
    assert drawn == [1]
