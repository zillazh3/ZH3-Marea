"""SpanTimeline: add / move / resize / delete spans with real mouse and key events, snapping, zoom and signals."""
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from marea.ui.editor.span_timeline import SpanTimeline

Y = 40  # inside the track
DUR = 44.8  # 448 px wide -> exactly 10 px per second at zoom 1


def px(t):
    return QPoint(round(t * 10), Y)


@pytest.fixture
def tl(qapp):
    w = SpanTimeline()
    w.resize(448, 84)
    w.set_duration(DUR)
    w.show()
    log = {"spans": [], "seek": [], "sel": []}
    w.spans_changed.connect(log["spans"].append)
    w.seek_requested.connect(log["seek"].append)
    w.selection_changed.connect(log["sel"].append)
    w.log = log
    yield w
    w.close()


def drag(w, a, b, button=Qt.LeftButton):
    QTest.mousePress(w, button, Qt.NoModifier, px(a))
    QTest.mouseMove(w, px((a + b) / 2))
    QTest.mouseMove(w, px(b))
    QTest.mouseRelease(w, button, Qt.NoModifier, px(b))


def wheel(w, x, delta, mods=Qt.NoModifier):
    pos = QPointF(x, Y)
    QApplication.sendEvent(w, QWheelEvent(pos, w.mapToGlobal(pos), QPoint(), QPoint(0, delta), Qt.NoButton, mods, Qt.NoScrollPhase, False))


def test_double_click_adds_snapped_four_second_span(tl):
    QTest.mouseDClick(tl, Qt.LeftButton, Qt.NoModifier, QPoint(103, Y))  # 10.3 s
    assert tl.spans() == ((10.3, 14.3, 0.6),)
    assert tl.selected() == 0
    assert tl.log["spans"][-1] == tl.spans()
    assert tl.log["sel"] == [0]


def test_double_click_near_end_is_clamped(tl):
    QTest.mouseDClick(tl, Qt.LeftButton, Qt.NoModifier, px(44))
    assert tl.spans() == ((40.8, 44.8, 0.6),)


def test_body_drag_moves_and_keeps_length(tl):
    tl.add_span(10)
    drag(tl, 12, 17)
    assert tl.spans() == ((15.0, 19.0, 0.6),)
    assert tl.log["spans"][-1] == tl.spans()
    drag(tl, 17, 100)  # clamped to the end of the song
    assert tl.spans()[0][1] == DUR


def test_resize_right_and_left_edges(tl):
    tl.add_span(10)
    drag(tl, 14, 19)
    assert tl.spans() == ((10.0, 19.0, 0.6),)
    drag(tl, 10, 6)
    assert tl.spans() == ((6.0, 19.0, 0.6),)


def test_edge_hover_changes_cursor(tl):
    tl.add_span(10)
    QTest.mouseMove(tl, px(14))
    assert tl.cursor().shape() == Qt.SizeHorCursor
    QTest.mouseMove(tl, px(12))
    assert tl.cursor().shape() == Qt.ArrowCursor


def test_min_length_and_clamp_to_zero(tl):
    tl.add_span(10)
    drag(tl, 14, 2)  # right edge dragged past the start
    assert tl.spans() == ((10.0, 10.2, 0.6),)
    drag(tl, 10, 40)  # left edge dragged past the end
    assert tl.spans() == ((10.0, 10.2, 0.6),)
    tl.update_selected(start=10, end=14)
    drag(tl, 10, -5)
    assert tl.spans()[0][0] == 0.0


def test_delete_key_and_right_click_remove(tl):
    tl.add_span(10)
    QTest.keyClick(tl, Qt.Key_Delete)
    assert tl.spans() == () and tl.selected() == -1 and tl.log["spans"][-1] == ()
    tl.add_span(10)
    tl.select(-1)
    QTest.mouseClick(tl, Qt.RightButton, Qt.NoModifier, px(12))
    assert tl.spans() == () and tl.log["spans"][-1] == ()


def test_click_selects_and_empty_click_seeks(tl):
    tl.add_span(10)
    tl.select(-1)
    tl.log["seek"].clear()
    QTest.mouseClick(tl, Qt.LeftButton, Qt.NoModifier, px(12))
    assert tl.selected() == 0 and tl.log["seek"] == []
    QTest.mouseClick(tl, Qt.LeftButton, Qt.NoModifier, px(30))
    assert tl.selected() == -1 and tl.log["seek"] == [pytest.approx(30.0)]


def test_set_spans_is_silent_and_edits_are_sorted(tl):
    tl.set_spans([(20, 22, 0.5), (3, 5, 0.2)])
    assert tl.log["spans"] == [] and tl.spans() == ((3.0, 5.0, 0.2), (20.0, 22.0, 0.5))
    tl.add_span(10, 2)
    assert [s[0] for s in tl.spans()] == [3.0, 10.0, 20.0] and tl.selected() == 1
    tl.update_selected(start=30, end=33, amount=0.9)
    assert tl.spans() == ((3.0, 5.0, 0.2), (20.0, 22.0, 0.5), (30.0, 33.0, 0.9))
    assert tl.selected() == 2 and tl.log["spans"][-1] == tl.spans()
    tl.update_selected(end=30.05)  # below min length: pushed to 0.2 s
    assert tl.spans()[2][:2] == (30.0, 30.2)


def test_add_span_limits(tl):
    assert tl.add_span(5, length=0.01) == 0 and tl.spans()[0][:2] == (5.0, 5.2)
    assert SpanTimeline().add_span(1) == -1  # no duration yet


def test_not_editable_blocks_user_edits(tl):
    tl.add_span(10)
    tl.set_editable(False)
    n = len(tl.log["spans"])
    QTest.mouseDClick(tl, Qt.LeftButton, Qt.NoModifier, px(30))
    drag(tl, 12, 20)
    QTest.mouseClick(tl, Qt.RightButton, Qt.NoModifier, px(12))
    QTest.keyClick(tl, Qt.Key_Delete)
    assert tl.spans() == ((10.0, 14.0, 0.6),) and len(tl.log["spans"]) == n


def test_zoom_keeps_second_under_cursor(tl):
    before = tl._t(224)
    wheel(tl, 224, 120, Qt.ControlModifier)
    assert tl._zoom > 1 and tl._t(224) == pytest.approx(before)
    for _ in range(40):
        wheel(tl, 100, 120, Qt.ControlModifier)
    assert tl._zoom == 20.0
    t = tl._t(300)
    wheel(tl, 300, -120, Qt.ControlModifier)
    assert tl._t(300) == pytest.approx(t)
    for _ in range(60):
        wheel(tl, 0, -120, Qt.ControlModifier)
    assert tl._zoom == 1.0 and tl._t0 == 0.0


def test_plain_wheel_pans_inside_bounds(tl):
    wheel(tl, 100, 120)
    assert tl._t0 == 0.0  # zoom 1: nothing to pan
    for _ in range(4):
        wheel(tl, 100, 120, Qt.ControlModifier)
    t0 = tl._t0
    wheel(tl, 100, -120)
    assert tl._t0 > t0
    for _ in range(200):
        wheel(tl, 100, -120)
    assert tl._t0 == pytest.approx(DUR - tl._span_len())


def test_paints_curve_spans_and_playhead_without_errors(tl):
    tl.set_curve([0, 0.5, 1, 0.2] * 50, 5)
    tl.set_auto_spans([(2, 6)])
    tl.add_span(10)
    tl.set_playhead(11)
    wheel(tl, 100, 120, Qt.ControlModifier)
    tl.setEnabled(False)
    assert not tl.grab().isNull()
