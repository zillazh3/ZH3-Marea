"""Gameplay overlay: the lyric strip (off by default) and the green-screen background."""
import numpy as np
import pytest
import skia

from marea.engine.engine import Params
from marea.model import background as bg
from marea.presets import schema
from marea.render.profile import WM_BASELINE, profile_for
from marea.render.scene import Scene, Style

SIZES = ((1920, 1080), (1080, 1080), (1080, 1920))


def test_key_source_round_trips_and_counts_as_transparent():
    cfg = bg.from_dict(bg.to_dict(bg.BackgroundConfig(source="key")))
    assert cfg.source == "key" and cfg.keyed and cfg.transparent
    assert bg.BackgroundConfig(source="nope").clamped().source == "cover"


@pytest.mark.parametrize("w,h", SIZES)
@pytest.mark.parametrize("side", ("bottom", "top"))
def test_strip_stays_inside_the_frame_and_away_from_the_watermark(w, h, side):
    p = profile_for(w, h, side)
    x, y, sw, sh = p.stage
    assert x >= 0 and y >= 0 and x + sw <= w and y + sh <= h and sh < 0.3 * h
    assert p.header == "none" and not y <= p.wm_base <= y + sh
    if h > w and side == "bottom":
        assert y + sh <= WM_BASELINE * h
    assert profile_for(w, h).name != "band"


def test_strip_is_off_unless_asked_and_travels_with_presets():
    assert not Style().band
    look = schema.capture(Style(band=True, band_side="top"), Params(), bg.BackgroundConfig(source="key"), schema.FxSettings())
    style, _, back, _ = schema.apply(look, Style(), Params(), bg.BackgroundConfig(), schema.FxSettings())
    assert style.band and style.band_side == "top" and back.source == "key"


def _frame(source, style):
    from marea.demo_cover import demo_cover
    from marea.project import demo_project

    project = demo_project()
    w, h = 640, 360
    scene = Scene(project.lyrics, demo_cover(), (w, h), Params(), style, background=bg.BackgroundConfig(source=source))
    surface = skia.Surface(w, h)
    scene.engine.start(project.lyrics.lines[1].start)
    for _ in range(60):
        scene.engine.advance(1 / 60)
    scene.render(surface.getCanvas())
    out = surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType, alphaType=skia.kUnpremul_AlphaType)
    scene.close()
    return out.astype(float)


def test_green_frame_keeps_the_strip_and_makes_faint_words_solid():
    style = Style(band=True)
    alpha, keyed = _frame("transparent", style), _frame("key", style)
    assert tuple(keyed[0, 0]) == (*bg.KEY_RGB, 255) and (keyed[..., 3] == 255).all()
    assert (alpha[:240, 100:, 3] == 0).all()  # the play area above the strip is untouched
    assert alpha[250:, :, 3].max() > 200  # and the lyrics are in it
    faint = (alpha[..., 3] > 100) & (alpha[..., 3] < 180)  # unsung words: translucent in the alpha export
    solid = keyed[faint][:, :3]
    assert faint.sum() > 100 and np.median(solid[:, 0]) > 90  # over green they are opaque grey, not a tint a keyer eats


def test_editor_switch_turns_the_strip_on_and_off_and_green_exports_as_mp4(make_window, qapp):
    win = make_window()
    win.show()
    win.load_demo()
    qapp.processEvents()
    e = win.editor
    normal = e.preview.scene.profile
    assert not e.cb_band.isChecked() and not e.cmb_band_side.isVisibleTo(e.cb_band.parentWidget())
    e.cb_band.setChecked(True)
    e.cmb_band_side.setCurrentIndex(e.cmb_band_side.findData("top"))
    e.cmb_bgsrc.setCurrentIndex(e.cmb_bgsrc.findData("key"))
    qapp.processEvents()
    assert e.preview.scene.profile.name == "band"
    job = e.build_job()
    assert job.target == "mp4" and job.background.keyed and job.style.band and job.style.band_side == "top"
    e.cb_band.setChecked(False)
    qapp.processEvents()
    assert e.preview.scene.profile == normal
