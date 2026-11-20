"""Shared scenario of the frozen WordFX frames: the demo song rendered on the CPU raster path with a plan built from the bundled
library. `tools/gen_kinetic_baseline.py` writes the hashes; `tests/test_kinetic_render.py` checks them."""
import hashlib

import skia

from marea.demo_cover import demo_cover
from marea.demo_song import exact_lyrics
from marea.engine.engine import Params
from marea.render.scene import Scene, Style
from marea.wordfx import library, rules
from marea.wordfx.plan import build_plan

SIZE = (270, 480)
STYLE = Style(title="Marea de luz", artist="Demo")
# before a word, while it is sung, just after it, and plain moments (the plan's FX words are derriten, mar, voz, eco, pierdo, Marea, luz, corazón)
TIMES_MS = (5000, 9500, 10300, 10900, 11500, 12500, 13300, 14300, 19200, 19800, 22400, 22900, 30000, 34000, 35400, 36400, 44500, 45300)
REDUCED_MS = (10900, 12500, 35400)


def make_plan(overrides=None, **kw):
    """Plan from the bundled library and rules only (never the user's copies); `overrides` are the song's (none by default)."""
    return build_plan(exact_lyrics(), library.load(library.BUNDLED), track_id="baseline", overrides=overrides or [],
                      rules=rules.load(rules.BUNDLED), **kw)


def frame_hash(plan, t_ms: int, reduce: bool = False) -> str:
    scene = Scene(exact_lyrics(), demo_cover(), SIZE, style=STYLE, wordfx=plan, params=Params(reduce=reduce))
    px = scene.snapshot(t_ms).toarray(colorType=skia.kRGBA_8888_ColorType)
    return hashlib.sha256(px.tobytes()).hexdigest()


def all_hashes(plan) -> dict[str, str]:
    out = {str(t): frame_hash(plan, t) for t in TIMES_MS}
    out.update({f"reduced:{t}": frame_hash(plan, t, True) for t in REDUCED_MS})
    return out
