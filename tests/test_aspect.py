"""Aspect ratios (9:16, 16:9, 1:1): per-ratio layout profile, deterministic frames, safe areas and the live preview switcher."""
import pytest
import skia

from marea.demo_cover import demo_cover
from marea.demo_song import exact_lyrics
from marea.export.job import PRESETS
from marea.render.profile import profile_for
from marea.render.scene import Scene, Style
from marea.ui.preview import proxy_size

RATIOS = {"portrait": (270, 480), "square": (360, 360), "wide": (480, 270)}


def scene(size, **style):
    return Scene(exact_lyrics(), demo_cover(), size, style=Style(**{"title": "Marea de luz", "artist": "Demo", **style}))


def frame(sc, t_ms):
    sc.engine.warmup(t_ms)
    s = skia.Surface(sc.w, sc.h)
    sc.render(s.getCanvas())
    return s.makeImageSnapshot().toarray()


@pytest.mark.parametrize("name,size", RATIOS.items())
def test_profile_matches_the_ratio_and_keeps_everything_on_the_canvas(name, size):
    w, h = size
    p = profile_for(w, h)
    assert p.name == name
    x, y, sw, sh = p.stage
    assert 0 <= x and x + sw <= w and 0 <= y and y + sh <= h
    cx, cy, cs = p.cover
    assert 0 <= cx and cx + cs <= w and 0 <= cy and cy + cs <= h
    assert 0 < p.wm_left < p.wm_right <= w and 0 < p.wm_base <= h


def test_portrait_keeps_the_original_tiktok_geometry():
    w, h = 1080, 1920
    p = profile_for(w, h)
    ref = min(w, 0.8 * h)
    assert p.stage == ((w - min(0.94 * w, 1.2 * h)) / 2, 0.16 * h, min(0.94 * w, 1.2 * h), 0.72 * h)
    assert p.wm_base == 0.835 * h and p.wm_right == w - 0.17 * ref and p.probe == (32, 56)


def test_wide_is_a_split_layout_cover_left_lyrics_right():
    p = profile_for(1920, 1080)
    cx, _, cs = p.cover
    assert p.header == "stack" and cx + cs < p.stage[0]  # the cover never overlaps the lyric block
    assert p.align == 0.5


@pytest.mark.parametrize("name,size", RATIOS.items())
def test_frames_are_deterministic_and_change_over_time(name, size):
    a, b, c = frame(scene(size), 17000), frame(scene(size), 17000), frame(scene(size), 18500)
    assert (a == b).all() and not (a == c).all()


@pytest.mark.parametrize("name,size", RATIOS.items())
@pytest.mark.parametrize("side", ["left", "right"])
def test_watermark_box_is_inside_the_canvas_with_a_ratio_specific_safe_zone(name, size, side):
    sc = scene(size, wm_side=side, wm_glyph=True)
    box = sc._watermark_box(0.022 * sc.h)
    assert box.left() >= 0 and box.right() <= sc.w and box.top() >= 0 and box.bottom() <= sc.h
    if name == "portrait":
        assert box.bottom() <= 0.86 * sc.h  # TikTok's bottom 15 %
        if side == "right":
            assert box.right() <= sc.w - 0.17 * sc.ref + 1  # TikTok's button column
    else:
        assert box.bottom() <= 0.96 * sc.h  # no platform interface: it may sit lower


def test_wide_header_title_is_drawn_below_the_cover_and_stays_inside_it():
    sc = scene((480, 270), title="A very very very very very long song title that cannot fit", artist="Artist")
    cx, cy, cs = sc.profile.cover
    tx, avail, rows = sc._hdr_geom
    assert tx == cx and avail == cs and all(base > cy + cs for _, base, _, _ in rows)
    frame(sc, 17000)  # the header cache is built on the first render
    (title, x, _, font, _), _artist = sc._hdr_cache[1]
    assert title.endswith("…") and x == cx and font.measureText(title) <= cs


def test_proxy_size_keeps_the_proportion_at_about_half_a_megapixel():
    assert proxy_size((1080, 1920), True) == (540, 960)
    assert proxy_size((1920, 1080), True) == (960, 540)
    assert proxy_size((1080, 1080), True) == (720, 720)
    assert proxy_size((1920, 1080), False) == (480, 270)


def test_preview_follows_the_chosen_ratio(make_window, qapp):
    w = make_window()
    w.show()
    w.load_demo()
    qapp.processEvents()
    pv = w.editor.preview
    for preset, (_, cw, ch) in PRESETS.items():
        w.editor.preset_actions[preset].trigger()
        qapp.processEvents()
        assert pv._canvas == (cw, ch)
        assert pv.scene.w / pv.scene.h == pytest.approx(cw / ch, abs=0.01)
        assert pv._image.width() / pv._image.height() == pytest.approx(cw / ch, abs=0.01)
    chips = {c.text(): c for c in w.editor.findChildren(type(w.editor.mode_chips["lyrics"])) if c.text() in ("9:16", "16:9", "1:1")}
    assert set(chips) == {"9:16", "16:9", "1:1"}
    chips["9:16"].click()
    qapp.processEvents()
    assert pv._canvas == (1080, 1920) and w.editor.settings.value("export/preset") == "tiktok"
