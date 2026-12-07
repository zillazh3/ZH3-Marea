"""TTML Studio editing logic (no Qt): review reasons, verse numbers, insert/copy/paste, backing links, repeats and export."""
from marea.lab import alignment as A
from marea.lab.align_job import (format_draft_line, link_secondary_lines, needs_review, review_issues, split_inline_backing,
                                 verse_labels)
from marea.lab.session import Session
from marea.lab.ttml_in import from_ttml
from marea.lab.ttml_out import export_ttml
from marea.model.lyrics import parse_ttml
from sidecar.layers import suggest_backing


def line(uid, text, start, end, **kw):
    words = text.split()
    step = (end - start) // len(words)
    return A.Line(start, end, [A.Word(w, start + i * step, end if i == len(words) - 1 else start + (i + 1) * step, id=f"{uid}.W{i}")
                               for i, w in enumerate(words)], id=uid, **kw)


def song():
    """A verse with an echo, then the same two lines again without it and with sloppy timing."""
    return Session(A.Alignment(60000, [
        line("a", "marea de luz", 1000, 4000), line("a2", "marea", 3500, 4500, bg=True, ref={"parent": "a"}),
        line("b", "que no se apaga", 5000, 8000),
        line("c", "Marea de luz,", 20000, 21000), line("d", "que no se apaga", 22000, 23000),
    ]))


def test_verse_numbers_follow_time_and_backing_voices_hang_from_their_line():
    assert verse_labels(song().alignment.lines) == {"a": "1", "a2": "1a", "b": "2", "c": "3", "d": "4"}


def test_each_warning_has_a_reason_and_accepting_a_line_answers_it():
    al = A.Alignment(9000, [
        line("p", "uno", 0, 1000, bg=True, review_state="pending", ref={"standalone": True}),
        line("lead", "dos", 2000, 3000, role="lead", role_confidence=0.0),  # a lead with stems: nothing to classify
        line("q", "tres", 4000, 5000),
    ])
    al.lines[2].words[0].approximate = True
    sess = Session(al)
    assert sess.review_issues() == {"p": [("pending", "block")], "q": [("approx", "warn")]}
    assert not sess.accept("q") and "q" not in sess.review_issues() and "q.W0" not in needs_review(sess.alignment)


def test_two_voices_heard_with_one_lyric_is_a_warning_on_that_line():
    al = A.Alignment(9000, [line("a", "uno dos", 1000, 3000)], source_lyrics={"overlaps": [{"start": 1500, "end": 2500}]})
    assert review_issues(al) == {"a": [("overlap", "warn")]}


def test_a_new_line_is_sorted_into_place_and_backing_links_to_it():
    sess = song()
    errors, uid = sess.insert_line("oh", 5500, 6500, "backing")
    assert not errors and [l.id for l in sess.alignment.lines].index(uid) == 3
    assert sess.find(uid)[1].ref["parent"] == "b" and sess.undo() and sess.find(uid) is None


def test_pasting_keeps_relative_timing_and_the_backing_follows_its_copy():
    sess = song()
    errors, made = sess.paste_lines(sess.copy_lines(["a", "a2"]), 30000)
    assert not errors
    main, echo = (sess.find(i)[1] for i in made)
    assert (main.start, echo.start, echo.ref["parent"]) == (30000, 32500, main.id)
    assert sess.paste_lines(sess.copy_lines(["a"]), 59000)[0]  # past the end of the song: refused
    errors, twin = sess.duplicate(["b"])
    assert not errors and sess.find(twin[0])[1].start == 8000


def test_a_backing_voice_can_be_tied_to_another_line_in_reach():
    sess = song()
    assert not sess.set_parent("a2", "b") and sess.find("a2")[1].ref["parent"] == "b"
    assert sess.set_parent("a2", "d")


def test_an_echo_links_to_the_line_that_has_its_words():
    lines = [line("x", "otra cosa", 1000, 3000), line("y", "la marea sube", 3200, 5000), line("e", "marea", 2900, 3100, bg=True)]
    link_secondary_lines(lines)
    assert lines[2].ref["parent"] == "y"


def test_the_repeated_chorus_gets_the_timing_and_the_echo_in_one_step():
    sess = song()
    assert sess.repeat_matches(["a", "b"]) == [["c", "d"]]
    assert not sess.apply_timing(["a", "b"], [["c", "d"]])
    c, d = sess.find("c")[1], sess.find("d")[1]
    assert (c.start, c.end, d.end - d.start, c.text) == (20000, 23000, 3000, "Marea de luz,")
    echo = [l for l in sess.alignment.lines if l.bg and l.ref.get("parent") == "c"]
    assert [(l.text, l.start) for l in echo] == [("marea", 22500)]
    assert sess.undo() and len(sess.alignment.lines) == 5


def test_a_pasted_chorus_exports_into_an_existing_ttml():
    source = export_ttml(A.Alignment(60000, [line("L0", "marea de luz", 1000, 4000)]))
    sess = Session(from_ttml(source, 60000), source)
    assert not sess.insert_line("marea", 3000, 4500, "backing")[0]  # a backing added to an original paragraph
    assert not sess.duplicate([l.id for l in sess.alignment.lines])[0]  # and a whole new line with its own backing
    out = parse_ttml(sess.alignment and export_ttml(sess.alignment, source))
    assert [(l.text, len(l.bg)) for l in out.lines] == [("marea de luz", 1), ("marea de luz", 1)]


def test_relinking_an_imported_backing_moves_its_span():
    source = export_ttml(A.Alignment(60000, [line("L0", "uno", 1000, 2000), line("v", "eco", 1500, 2500, bg=True, ref={"parent": "L0"}),
                                             line("L1", "dos", 3000, 4000)]))
    al = from_ttml(source, 60000)
    sess = Session(al, source)
    echo, second = next(l for l in al.lines if l.bg), next(l for l in al.lines if l.text == "dos")
    assert not sess.set_parent(echo.id, second.id)
    assert [(l.text, len(l.bg)) for l in parse_ttml(export_ttml(sess.alignment, source)).lines] == [("uno", 0), ("dos", 1)]


def test_an_echo_is_whole_words_and_inline_parentheses_are_a_second_voice():
    assert suggest_backing([{"text": "toco el piano", "role": "uncertain"}, {"text": "no", "role": "uncertain"}]) == {}
    parts = split_inline_backing([{"text": "te quiero (te quiero)", "start": 0, "end": 2000, "role": "uncertain"}])
    assert [(p["text"], p.get("bg", False), p["start"], p["end"]) for p in parts] == [
        ("te quiero", False, 0, 1000), ("te quiero", True, 1000, 2000)]
    assert [format_draft_line(p) for p in parts] == ["te quiero", "(backing) te quiero"]
    assert format_draft_line({"text": "oh", "role": "uncertain", "bg": True}) == "(backing) oh"


def test_matching_repeats_on_an_imported_ttml_still_exports():
    al = song().alignment
    source = export_ttml(al)
    sess = Session(from_ttml(source, 60000), source)
    mains = [l.id for l in sess.alignment.lines if not l.bg]
    runs = sess.repeat_matches(mains[:2])
    assert runs == [mains[2:]] and not sess.apply_timing(mains[:2], runs)
    out = parse_ttml(export_ttml(sess.alignment, source))
    assert [(l.text, len(l.bg)) for l in out.lines] == [("marea de luz", 1), ("que no se apaga", 0), ("Marea de luz,", 1),
                                                       ("que no se apaga", 0)]
