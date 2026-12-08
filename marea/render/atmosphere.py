"""Chroma-only background atmosphere: a constellation that grows with the lyrics, mood effects that follow the song's intensity, and a VHS overlay.

Everything is a pure function of (seed, lyrics, options, timestamp): geometry is generated once from a seeded numpy generator, every frame
value is a closed form of `t` (sines and counter hashes), so seeking, the preview and the export draw identical frames. The background
color is never replaced: this layer only adds light on top of it.
"""
import bisect
import hashlib
import math
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import skia

from marea import diskcache
from marea.model.chroma import FX_IDS, MOODS
from marea.wordfx._math import lerp_rgb
from marea.wordfx.anim import hash01
from marea.wordfx.composer import seed_for
from marea.wordfx.contrast import contrast

TAU = math.tau
STATIC_T = 7.3  # reduced motion draws this one moment of the sky
_SAMPLING = skia.SamplingOptions(skia.FilterMode.kLinear)

# library category (the part before the first dot) -> mood
_CATEGORY_MOODS = {
    "love": "love", "desire": "love", "tenderness": "love", "longing": "love", "healing": "love", "whisper": "love",
    "fire": "fire", "anger": "fire", "scream": "fire", "electric": "fire", "summer": "fire",
    "sadness": "rain", "loss": "rain", "anguish": "rain", "water": "rain", "winter": "rain", "cold": "rain", "broken": "rain",
    "loneliness": "void", "numbness": "void", "shadow": "void", "death": "void", "fear": "void", "dryness": "void",
    "time": "memory", "memory": "memory", "photo": "memory", "autumn": "memory",
    "january": "memory", "february": "memory", "march": "memory", "april": "memory", "may": "memory", "june": "memory",
    "july": "memory", "august": "memory", "september": "memory", "october": "memory", "november": "memory", "december": "memory",
    "freedom": "freedom", "air": "freedom", "hope": "freedom", "breath": "freedom", "cloud": "freedom", "spring": "freedom",
    "growth": "freedom", "earth": "freedom",
    "joy": "euphoria", "intoxication": "euphoria",
    "celestial": "stellar", "light": "stellar", "dream": "stellar", "calm": "stellar",
}


@dataclass(frozen=True)
class MoodReading:
    top: str
    scores: dict  # mood -> share of the lyrics' semantic weight, descending, sums to 1


def detect_mood(plan) -> MoodReading:
    """The song's dominant mood from the categories WordFX matched in its lyrics (offline, deterministic). `stellar` when there is nothing."""
    weight = dict.fromkeys(MOODS, 0.0)
    for fx in (plan.words.values() if plan is not None else ()):
        match = fx.match
        for rank, category in enumerate(match.categories[:2]):
            mood = _CATEGORY_MOODS.get(category.split(".")[0])
            if mood:
                weight[mood] += max(0.05, float(match.score)) * (1.0 if rank == 0 else 0.5)
    total = sum(weight.values())
    if total <= 0:
        return MoodReading("stellar", {"stellar": 1.0})
    ranked = sorted(((m, v / total) for m, v in weight.items() if v > 0), key=lambda kv: (-kv[1], MOODS.index(kv[0])))
    return MoodReading(ranked[0][0], dict(ranked))


def auto_seed(lyrics) -> int:
    """A stable per-song seed, so every song gets its own sky without the user choosing one."""
    return seed_for("atmosphere", " ".join(line.text for line in lyrics.lines), 0) % 999_999 + 1


@dataclass(frozen=True)
class Preset:
    stars: float  # star count factor
    links: float  # constellation count factor
    twinkle: float
    drift: float
    fx: tuple
    tint: tuple  # default FX color


PRESETS = {
    "stellar": Preset(1.0, 1.0, 1.0, 1.0, ("sparkles", "shooting", "dust"), (190, 215, 255)),
    "love": Preset(0.8, 0.8, 0.7, 0.6, ("hearts", "bokeh", "pulse", "sparkles"), (255, 140, 185)),
    "fire": Preset(0.7, 0.5, 1.8, 1.0, ("embers", "sparkles"), (255, 150, 70)),
    "rain": Preset(0.6, 0.6, 0.6, 0.5, ("rain", "dust"), (150, 195, 255)),
    "void": Preset(0.35, 0.5, 0.4, 0.3, ("dust", "orbits"), (175, 170, 215)),
    "memory": Preset(0.7, 0.7, 0.5, 0.4, ("orbits", "dust", "bokeh"), (240, 195, 140)),
    "freedom": Preset(0.8, 0.9, 1.0, 1.4, ("wind", "aurora", "shooting"), (140, 235, 205)),
    "euphoria": Preset(1.1, 1.0, 2.0, 1.2, ("sparkles", "shooting", "bokeh", "pulse"), (255, 215, 110)),
}
assert set(PRESETS) == set(MOODS) and all(f in FX_IDS for p in PRESETS.values() for f in p.fx)


def resolve_colors(options, mood, background, ink):
    """(star color, FX color) readable on `background`: custom colors are honoured unless they would vanish into it."""
    star = options.star_color or ink
    if contrast(star, background) < 1.5:
        star = ink
    fx = options.fx_color or lerp_rgb(PRESETS[mood].tint, ink, 0.0 if mood in ("fire", "love") else 0.25)  # those two stay saturated
    if options.fx_color is None and contrast(fx, background) < 2.0:
        fx = lerp_rgb(fx, ink, 0.6)
    if contrast(fx, background) < 1.5:
        fx = ink
    return star, fx


def _argb(rgb, alpha):
    return skia.ColorSetARGB(round(255 * max(0.0, min(1.0, alpha))), *rgb)


def _smooth(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


@lru_cache(maxsize=1)
def _sprite():
    """A soft white disc; tinted and scaled per use instead of blurring every frame."""
    surface = skia.Surface(64, 64)
    stops = [skia.ColorSetARGB(255, 255, 255, 255), skia.ColorSetARGB(110, 255, 255, 255), skia.ColorSetARGB(0, 255, 255, 255)]
    surface.getCanvas().drawPaint(skia.Paint(Shader=skia.GradientShader.MakeRadial((32, 32), 32, stops, [0.0, 0.35, 1.0])))
    return surface.makeImageSnapshot()


@lru_cache(maxsize=64)
def _tinted_sprite(rgb):
    """The soft disc already in `rgb`: drawing it is a plain alpha blit (a per-draw color filter is several times slower on CPU)."""
    surface = skia.Surface(64, 64)
    surface.getCanvas().drawImage(_sprite(), 0, 0, _SAMPLING, skia.Paint(ColorFilter=skia.ColorFilters.Blend(skia.ColorSetRGB(*rgb), skia.BlendMode.kSrcIn)))
    return surface.makeImageSnapshot()


class Glint:
    """A star glint: a soft core and thin tapered spikes (a long cross and a short, fainter diagonal one), not a solid symbol."""

    def __init__(self):
        self._fill = skia.Paint(AntiAlias=True)
        self._glow = skia.Paint(AntiAlias=True)
        self._bloom = skia.Paint(AntiAlias=True, BlendMode=skia.BlendMode.kPlus)  # light adds up, as it does in a lens
        self._path = skia.Path()

    def glow(self, canvas, x, y, r, rgb, a, bloom=False):
        if a < 0.01 or r <= 0:
            return
        paint = self._bloom if bloom else self._glow
        paint.setAlphaf(min(1.0, a))
        canvas.drawImageRect(_tinted_sprite(tuple(rgb)), skia.Rect.MakeXYWH(x - r, y - r, 2 * r, 2 * r), _SAMPLING, paint)

    def bokeh(self, canvas, x, y, r, rgb, a):
        """An ember close to the lens: a wide out-of-focus disc of light."""
        self.glow(canvas, x, y, r * 1.9, rgb, a * 0.55, bloom=True)
        self.glow(canvas, x, y, r, rgb, a * 0.7, bloom=True)

    def blaze(self, canvas, loop, x, y, sx, sy, index, a, near=0.0):
        """One frame of a fire loop at (x, y), `sx`/`sy` px per fire unit, with its bloom. `near` 0..1: how close to the
        viewer, losing the sharp flames to the blurred ones."""
        if a < 0.02:
            return
        x0, y0, x1, y1 = loop.box
        i = index % len(loop.frames)
        if near < 1.0:
            self._glow.setAlphaf(min(1.0, a * (1.0 - 0.85 * near)))
            canvas.drawImageRect(loop.frames[i], skia.Rect.MakeLTRB(x + x0 * sx, y + y0 * sy, x + x1 * sx, y + y1 * sy), _SAMPLING,
                                 self._glow)
        p = loop.pad
        self._bloom.setAlphaf(min(1.0, a * (0.5 + 0.4 * near)))
        canvas.drawImageRect(loop.bloom[i], skia.Rect.MakeLTRB(x + (x0 - p) * sx, y + (y0 - p) * sy, x + (x1 + p) * sx,
                                                               y + (y1 + p) * sy), _SAMPLING, self._bloom)

    def spike(self, canvas, x, y, length, width, angle, rgb, a):
        """A kite-shaped needle: widest in the middle, a point at both ends."""
        c, s = math.cos(angle), math.sin(angle)
        path = self._path
        path.rewind()
        path.moveTo(x - c * length, y - s * length)
        path.lineTo(x - s * width, y + c * width)
        path.lineTo(x + c * length, y + s * length)
        path.lineTo(x + s * width, y - c * width)
        path.close()
        self._fill.setColor(_argb(rgb, a))
        canvas.drawPath(path, self._fill)

    def draw(self, canvas, x, y, r, rgb, a, angle=0.0):
        if a < 0.02 or r < 0.5:
            return
        self.glow(canvas, x, y, r * 1.1, rgb, a * 0.55)
        width = max(0.6, r * 0.07)
        self.spike(canvas, x, y, r, width, angle, rgb, a)
        self.spike(canvas, x, y, r, width, angle + math.pi / 2, rgb, a)
        self.spike(canvas, x, y, r * 0.5, width * 0.8, angle + math.pi / 4, rgb, a * 0.45)
        self.spike(canvas, x, y, r * 0.5, width * 0.8, angle - math.pi / 4, rgb, a * 0.45)
        self.glow(canvas, x, y, r * 0.3, (255, 255, 255) if sum(rgb) < 600 else rgb, a * 0.9)

    def spark(self, canvas, x, y, vx, vy, length, width, rgb, a):
        """A flying ember: a glowing needle trailing along its velocity, white hot at the head."""
        if a < 0.03:
            return
        speed = math.hypot(vx, vy) or 1.0
        ux, uy = vx / speed, vy / speed
        self.glow(canvas, x, y, width * 8, rgb, a * 0.55, bloom=True)
        self.spike(canvas, x - ux * length / 2, y - uy * length / 2, length / 2, width, math.atan2(uy, ux), rgb, a)
        self.glow(canvas, x, y, width * 1.8, (255, 244, 210), a)

    def meteor(self, canvas, x, y, dx, dy, length, width, rgb, a):
        """A shooting star: a tapered tail dissolving behind a flaring head. (dx, dy) is its unit direction."""
        if a < 0.03 or length < 1.0:
            return
        tx, ty = x - dx * length, y - dy * length
        path = self._path
        path.rewind()
        path.moveTo(x - dy * width, y + dx * width)
        path.lineTo(tx, ty)
        path.lineTo(x + dy * width, y - dx * width)
        path.close()
        shader = skia.GradientShader.MakeLinear([(x, y), (tx, ty)], [_argb(lerp_rgb(rgb, (255, 255, 255), 0.7), a), _argb(rgb, 0.7 * a),
                                                                     _argb(rgb, 0.0)], [0.0, 0.3, 1.0])
        self.glow(canvas, x, y, width * 9, rgb, a * 0.6)
        canvas.drawPath(path, skia.Paint(AntiAlias=True, Shader=shader))
        self.draw(canvas, x, y, width * 7, rgb, a)

    def burning_heart(self, canvas, x, y, r, a, turn, t, seed, near=0.0, style="fire"):
        """The ring of fire (or golden plasma), upright because flames always climb, each heart at its own point of the loop,
        with sparks tearing loose."""
        self.blaze(canvas, heart_loop(style), x, y, r * turn, r, int(t * FIRE_FPS) + seed * 7, a, near)
        for k in range(5):
            h = hash01(seed, 1400, k)
            f = (t * (0.7 + 0.6 * h) + hash01(seed, 1401, k)) % 1.0
            sx = x + (hash01(seed, 1402, k) - 0.5) * 1.9 * r * turn + math.sin(6.0 * f + 6.28 * h) * 0.2 * r
            sy = y - r * (0.5 + 2.0 * f)
            color = (_LOVE_SPARKS if style == "fire" else _GOLD_SPARKS)[int(f * 5)]
            self.spark(canvas, sx, sy, math.cos(6.0 * f + 6.28 * h) * 0.4, -1.0, r * 0.24 * (1.0 - f), r * 0.04, color,
                       a * math.sin(math.pi * f))

    def heart(self, canvas, x, y, r, style, rgb, a, angle=0.0, turn=1.0, t=0.0, seed=0, near=0.0):
        """A heart of light: "neon" tubes, a "fire" outline that burns, or the "soft" one of golden plasma and golden fire.
        `turn` < 1 shows it spinning sideways."""
        if a < 0.03 or r < 1.0:
            return
        if style != "neon":
            self.burning_heart(canvas, x, y, r, a, turn, t, seed, near, style)
            return
        path = _heart_path()
        stroke = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeJoin=skia.Paint.kRound_Join)

        def line(width, color, alpha):
            stroke.setColor(_argb(color, alpha * a))
            stroke.setStrokeWidth(width)
            canvas.drawPath(path, stroke)

        canvas.save()
        canvas.translate(x, y)
        canvas.rotate(math.degrees(angle))
        canvas.scale(r * turn, r)
        # stacked strokes fake the tube's bloom without a per-frame blur
        line(0.75, rgb, 0.13)
        line(0.42, rgb, 0.3)
        canvas.translate(0.07, 0.03)
        line(0.07, (80, 130, 255), 0.7)  # the colored fringe of a lens
        canvas.translate(-0.07, -0.03)
        line(0.2, rgb, 1.0)
        line(0.065, (255, 235, 245), 0.95)
        canvas.restore()


# love-family category -> how its hearts look: lust burns, tenderness glows softly, love is neon
HEART_STYLES = {"love": "neon", "desire": "fire", "tenderness": "soft", "longing": "soft", "healing": "soft", "whisper": "soft"}
NEON = ((255, 50, 95), (255, 70, 190), (170, 90, 255), (255, 60, 60), (255, 195, 60))
SOFT_GOLD = (255, 214, 150)
_HEAT = ((255, 232, 160), (255, 190, 80), (255, 140, 40), (255, 95, 20), (225, 55, 12), (165, 30, 8))


def heat(u):
    """A spark's color as it cools (u 0..1), in steps so the tinted sprite cache holds."""
    return _HEAT[max(0, min(len(_HEAT) - 1, int(u * len(_HEAT))))]


def style_of(categories):
    """The heart style a word's categories ask for, or None for a word with no love in it. Desire or fire beside the love makes
    the heart burn: "deseo" and a figurative "fuego" are filed under love first."""
    heads = [category.split(".")[0] for category in categories]
    style = next((HEART_STYLES[head] for head in heads if head in HEART_STYLES), None)
    return "fire" if style and ("desire" in heads or "fire" in heads) else style


def heart_style(plan):
    """The heart look of the whole song: the one most of its love words ask for."""
    weight = {"neon": 0.0, "fire": 0.0, "soft": 0.0}
    for fx in (plan.words.values() if plan is not None else ()):
        style = style_of(fx.match.categories)
        if style:
            weight[style] += max(0.05, float(fx.match.score))
    return max(weight, key=weight.get)


@lru_cache(maxsize=1)
def _heart_path():
    path = skia.Path()
    path.moveTo(0, 0.9)
    path.cubicTo(-0.35, 0.6, -1.05, 0.2, -1.05, -0.3)
    path.cubicTo(-1.05, -0.95, -0.2, -1.05, 0, -0.45)
    path.cubicTo(0.2, -1.05, 1.05, -0.95, 1.05, -0.3)
    path.cubicTo(1.05, 0.2, 0.35, 0.6, 0, 0.9)
    path.close()
    return path


_FIRE_BOX = (-1.75, -2.2, 1.75, 1.59)  # heart units covered by a flame frame: most of the room is above, where fire goes
FIRE_FPS = 26
LETTER_UNIT = 0.43  # em per fire unit: a letter is then about as big, in fire units, as the heart
_BLOOM_SIGMA = 0.17  # fire units: how far the glow spills toward the viewer


@dataclass(frozen=True)
class Flame:
    """How a loop burns: (colors by heat, alpha by heat, halo color, tongue height, strength of the line on the outline)."""
    colors: tuple
    alphas: tuple
    halo: tuple
    reach: float
    core: float


FIRE = Flame(((90, 0, 0), (170, 22, 0), (240, 70, 0), (255, 140, 15), (255, 215, 80), (255, 250, 215)),
             (0.0, 0.28, 0.72, 0.95, 1.0, 1.0), (255, 80, 10), 1.0, 1.0)
# love's aura: a short, gentle pink fire that hugs the letters
AURA = Flame(((90, 0, 60), (175, 20, 110), (240, 50, 150), (255, 105, 185), (255, 170, 220), (255, 225, 242)),
             (0.0, 0.16, 0.45, 0.62, 0.7, 0.72), (255, 70, 165), 0.34, 0.75)


# the burning heart is love's: the aura's pink, as tall and fierce as real fire
_LOVE_FIRE = Flame(AURA.colors, FIRE.alphas, AURA.halo, FIRE.reach, FIRE.core)
_LOVE_SPARKS = ((255, 235, 246), (255, 180, 224), (255, 120, 194), (248, 70, 164), (200, 35, 130))


@dataclass(frozen=True)
class FireLoop:
    box: tuple  # (left, top, right, bottom) in fire units around the shape's origin
    frames: tuple  # sharp flames
    bloom: tuple  # the same frames out of focus, `pad` fire units wider on every side
    pad: float


# tenderness: a golden fire, yellow gold all the way, never orange
GOLD = Flame(((90, 55, 0), (145, 94, 3), (200, 139, 15), (236, 174, 34), (255, 207, 84), (255, 242, 198)),
             (0.0, 0.22, 0.6, 0.86, 0.95, 1.0), (232, 170, 32), 0.75, 0.85)
# behind the plasma the fire is thinner and draws no line of its own, so the filaments stand out
_GOLD_RING = Flame(GOLD.colors, (0.0, 0.16, 0.45, 0.62, 0.7, 0.75), GOLD.halo, 0.9, 0.0)
_GOLD_SPARKS = ((255, 250, 215), (255, 232, 135), (255, 210, 70), (232, 178, 35), (190, 138, 15))


def _noise(lattice, x, y):
    """Smooth value noise that repeats with the lattice, so scrolling a whole number of heights loops."""
    h, w = lattice.shape
    xi, yi = np.floor(x).astype(int), np.floor(y).astype(int)
    fx, fy = x - xi, y - yi
    fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    top = lattice[yi % h, xi % w] + (lattice[yi % h, (xi + 1) % w] - lattice[yi % h, xi % w]) * fx
    low = lattice[(yi + 1) % h, xi % w] + (lattice[(yi + 1) % h, (xi + 1) % w] - lattice[(yi + 1) % h, xi % w]) * fx
    return top + (low - top) * fy


def _burn(path, box, per_unit, count, flame_style=FIRE, over=None):
    """A seamless loop of the outline of `path` on fire. A pixel burns when the outline lies below it within a reach that
    scrolling noise stretches into tongues; inside the shape the fire stays close to the line."""
    x0, y0, x1, y1 = box
    width, height = round((x1 - x0) * per_unit), round((y1 - y0) * per_unit)
    xs, ys = np.meshgrid(np.linspace(x0, x1, width), np.linspace(y0, y1, height))
    mask = skia.Surface(width, height)
    canvas = mask.getCanvas()
    canvas.scale(width / (x1 - x0), height / (y1 - y0))
    canvas.translate(-x0, -y0)
    canvas.drawPath(path, skia.Paint(AntiAlias=True, Color=skia.ColorWHITE))
    inside = mask.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)[..., 3] > 127
    dist = np.full(xs.shape, np.inf)
    measure = skia.PathMeasure(path, False)
    while True:
        length = measure.getLength()
        for k in range(max(1, int(length / 0.035))):
            point = measure.getPosTan(k * 0.035)[0]
            dist = np.minimum(dist, (xs - point.x()) ** 2 + (ys - point.y()) ** 2)
        if not measure.nextContour():
            break
    dist = np.sqrt(dist)
    hollow = np.where(inside, np.exp(-(dist / 0.13) ** 2), 1.0)
    core = np.exp(-(dist / 0.055) ** 2) * flame_style.core
    # reaches zero 0.55 units out, inside every frame's margin, so the frame never shows an edge
    halo = np.clip(np.exp(-(dist / 0.42) ** 2) - 0.18, 0, 1) / 0.82 * 0.22 * hollow
    stops = (0.0, 0.18, 0.38, 0.6, 0.82, 1.0)
    colors, alphas = flame_style.colors, flame_style.alphas
    rng = np.random.default_rng(7)
    coarse, fine, grain = rng.random((8, 16)), rng.random((16, 32)), rng.random((16, 32))
    sigma = _BLOOM_SIGMA * per_unit
    pad = math.ceil(2.5 * sigma)
    blur = skia.Paint(ImageFilter=skia.ImageFilters.Blur(sigma, sigma))
    frames, bloom = [], []
    for f in range(count):
        u = f / count
        mid = _noise(fine, xs * 7.5, ys * 3.8 + u * 16)
        flick = _noise(grain, xs * 5.0 + 7.3, ys * 5.0 + u * 32)
        turb = 0.55 * _noise(coarse, xs * 3.6, ys * 2.0 + u * 8) + 0.3 * mid + 0.15 * flick
        sway = (_noise(fine, xs * 3.0 + 3.1, ys * 3.0 + u * 16) - 0.5) * 0.34
        reach = (0.1 + 3.0 * np.clip(turb - 0.3, 0, 1) ** 1.35) * flame_style.reach
        flame = np.zeros_like(xs)
        for k in range(18):
            s = k / 17
            i = np.clip(((xs + sway * s * 1.4 - x0) / (x1 - x0) * (width - 1)).round().astype(int), 0, width - 1)
            j = np.clip(((ys + reach * s - y0) / (y1 - y0) * (height - 1)).round().astype(int), 0, height - 1)
            flame = np.maximum(flame, np.exp(-(dist[j, i] / (0.14 * (1 - 0.6 * s))) ** 2) * (1 - s) ** 0.4)
        heat_map = np.clip(np.maximum(flame * (0.2 + 1.15 * (0.5 * turb + 0.5 * mid)) * hollow, core * (0.82 + 0.3 * flick)), 0, 1)
        a = np.interp(heat_map, stops, alphas)
        glow = (halo * (1 - a))[..., None]
        rgb = np.stack([np.interp(heat_map, stops, [color[c] for color in colors]) for c in range(3)], axis=-1)
        pre = rgb * a[..., None] + np.array(flame_style.halo) * glow  # premultiplied
        bgra = np.dstack([pre[..., ::-1], (a + glow[..., 0]) * 255]).clip(0, 255).astype(np.uint8)
        image = skia.Image.fromarray(bgra, colorType=skia.ColorType.kBGRA_8888_ColorType,
                                     alphaType=skia.AlphaType.kPremul_AlphaType, copy=True)
        if over is not None:  # more light drawn on the flames, in fire units, before the bloom is taken from both
            lit = skia.Surface(width, height)
            canvas = lit.getCanvas()
            canvas.drawImage(image, 0, 0)
            canvas.scale(width / (x1 - x0), height / (y1 - y0))
            canvas.translate(-x0, -y0)
            over(canvas, f, count)
            image = lit.makeImageSnapshot()
        wide, tall = width + 2 * pad, height + 2 * pad
        soft = skia.Surface(wide // 2, tall // 2)  # it is out of focus: half the pixels look the same
        soft.getCanvas().scale((wide // 2) / wide, (tall // 2) / tall)
        soft.getCanvas().drawImage(image, pad, pad, _SAMPLING, blur)
        frames.append(image)
        bloom.append(soft.makeImageSnapshot())
    return FireLoop(box, tuple(frames), tuple(bloom), pad / per_unit)


def _plasma():
    """The painter of a golden plasma along the heart's line, for `_burn`'s `over`: three filaments that writhe against each
    other and short discharges that leap outward. Whole wave counts and speeds close both the outline and the loop."""
    measure = skia.PathMeasure(_heart_path(), False)
    length = measure.getLength()
    hits = [measure.getPosTan(length * k / 120) for k in range(120)]
    ring = [(p.x(), p.y(), t.y(), -t.x()) for p, t in hits]  # point and its normal
    outward = 1.0 if ring[0][2] * ring[0][0] + ring[0][3] * (ring[0][1] + 0.1) >= 0 else -1.0
    stroke = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeCap=skia.Paint.kRound_Cap,
                        StrokeJoin=skia.Paint.kRound_Join, BlendMode=skia.BlendMode.kPlus)
    halo = skia.Paint(stroke)
    halo.setMaskFilter(skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, 0.06))

    def filament(canvas, path, scale, alpha):
        for paint, width, color, strength in ((halo, 0.11, (210, 122, 0), 0.45), (stroke, 0.036, (255, 168, 30), 0.85),
                                              (stroke, 0.013, (255, 244, 205), 0.9)):
            paint.setStrokeWidth(width * scale)
            paint.setColor(_argb(color, strength * alpha))
            canvas.drawPath(path, paint)

    def draw(canvas, f, count):
        u = f / count
        for waves, amp, speed, phase in ((5, 0.19, 1, 0.0), (7, 0.15, -2, 2.1), (13, 0.08, 3, 4.2)):
            path = skia.Path()
            for k, (px, py, nx, ny) in enumerate(ring):
                s = k / len(ring)
                off = amp * math.sin(TAU * (waves * s + speed * u) + phase) * (0.55 + 0.45 * math.sin(TAU * (3 * s - u) + phase))
                (path.lineTo if k else path.moveTo)(px + nx * off, py + ny * off)
            path.close()
            filament(canvas, path, 1.0 if waves == 5 else 0.7, 0.9)
        step = f // 2  # a discharge holds for two frames, then jumps somewhere else
        for i in range(7):
            if hash01(910, i, step) < 0.3:
                continue
            px, py, nx, ny = ring[int(hash01(911, i, step) * len(ring))]
            reach = 0.24 + 0.34 * hash01(912, i, step)  # inside the frame's box
            path = skia.Path()
            path.moveTo(px, py)
            for j in range(1, 6):
                side = (hash01(913 + j, i, step) - 0.5) * 0.17
                path.lineTo(px + outward * nx * reach * j / 5 - ny * side, py + outward * ny * reach * j / 5 + nx * side)
            filament(canvas, path, 0.6, 0.85)

    return draw


_DISK_REV = 1  # bump when a change to _burn or _plasma alters the pixels, so the files of the old look are left unused
_DISK_MAX_BYTES = 200 * 2 ** 20


def _images(stack):
    return tuple(skia.Image.fromarray(pixels, colorType=skia.ColorType.kBGRA_8888_ColorType,
                                      alphaType=skia.AlphaType.kPremul_AlphaType, copy=True) for pixels in stack)


def _pixels(images):
    return np.stack([image.toarray(colorType=skia.ColorType.kBGRA_8888_ColorType, alphaType=skia.AlphaType.kPremul_AlphaType)
                     for image in images])


def _read_loop(file, box):
    with np.load(file) as stored:
        return FireLoop(box, _images(stored["frames"]), _images(stored["bloom"]), float(stored["pad"]))


def _write_loop(handle, loop):
    np.savez_compressed(handle, frames=_pixels(loop.frames), bloom=_pixels(loop.bloom), pad=loop.pad)


def _stored_burn(path, box, per_unit, count, flame_style, over=None):
    """`_burn`, kept on disk: a flame is computed the first time it is ever needed. The file name covers every input."""
    digest = hashlib.sha1(repr((box, per_unit, count, flame_style, over is not None)).encode() + bytes(path.serialize()))
    return diskcache.remembered("fire", f"{_DISK_REV}-{digest.hexdigest()}.npz",
                                lambda: _burn(path, box, per_unit, count, flame_style, over),
                                lambda file: _read_loop(file, box), _write_loop, _DISK_MAX_BYTES)


_BUILDER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fire")  # loops are computed while the song is already open
_LOOPS = {}  # key -> (Future of a FireLoop, how to build it); a song uses a few dozen at most


def _loop(key, build, wait):
    """The loop under `key`. Without `wait` it is only queued; with it, a loop the builder has not reached is built right here,
    so a frame never depends on how far the builder got."""
    entry = _LOOPS.get(key)
    if entry is None:
        if len(_LOOPS) >= 160:
            _LOOPS.clear()
        entry = _LOOPS[key] = _BUILDER.submit(build), build
    if not wait:
        return None
    future, build = entry
    if future.cancel():  # still queued: do not wait behind the others
        future = Future()
        future.set_result(build())
        _LOOPS[key] = future, build
    return future.result()


def heart_loop(style, wait=True):
    """The heart rings on fire, computed once each: drawing one is then two image blits. "fire" burns pink; "soft" is golden
    plasma wrapped in golden fire."""
    def build():
        if style == "fire":
            return _stored_burn(_heart_path(), _FIRE_BOX, 46, 32, _LOVE_FIRE)
        return _stored_burn(_heart_path(), _FIRE_BOX, 60, 32, _GOLD_RING, _plasma())

    return _loop(style, build, wait)


def letter_fire(font, ch, flame_style=FIRE, wait=True):
    """The burning outline of one letter of `font`'s face, in fire units from its origin on the baseline; None for a blank."""
    face = font.getTypeface()  # keyed by name: every renderer loads its own copy of the face
    key = face.getFamilyName(), face.fontStyle().weight(), flame_style, ch

    def build():
        path = font.getPath(font.textToGlyphs(ch)[0]) if ch.strip() else None
        if path is None or path.isEmpty():
            return None
        matrix = skia.Matrix()
        matrix.setScale(1 / (font.getSize() * LETTER_UNIT), 1 / (font.getSize() * LETTER_UNIT))
        path.transform(matrix)
        ink = path.getBounds()
        above = 0.6 + 0.85 * flame_style.reach  # room for the tongues: a short aura needs a much smaller frame
        box = ink.left() - 0.7, ink.top() - above, ink.right() + 0.7, ink.bottom() + 0.55
        return _stored_burn(path, box, 24, 18, flame_style)

    return _loop(key, build, wait)


def _line_key(text):
    return "".join(ch for ch in text.lower() if ch.isalnum())


class Atmosphere:
    """The constellation and its mood effects. `draw` only reads `t`; nothing is kept between frames."""

    def __init__(self, options, size, seed, mood, reduced=False, lyrics=None, intensity=None, hearts="neon"):
        self.w, self.h = map(int, size)
        self.s = min(self.w, self.h) / 1080.0
        self.options, self.seed, self.mood, self.reduced = options, seed, mood, reduced
        self.preset = PRESETS[mood]
        self.amp = 0.5 + 0.5 * (0.25 + 0.75 * options.intensity)  # global alpha strength
        chosen = options.fx if options.fx is not None else self.preset.fx
        self.fx = tuple(f for f in FX_IDS if f in chosen)
        self._fill = skia.Paint(AntiAlias=True)
        self._stroke = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style)
        self._glow_paint = skia.Paint(AntiAlias=True)
        self._path = skia.Path()
        self._aurora = None
        self._glint = Glint()
        self.intensity = intensity
        self.hearts = hearts
        if hearts != "neon" and "hearts" in self.fx:
            heart_loop(hearts, wait=False)  # start on it now, not on the first frame that needs it
        rng = np.random.default_rng(seed)
        self._build_stars(rng)
        self._build_sky(rng, lyrics)
        self._build_fx(rng)

    # ---- generation (once) --------------------------------------------------------------------------------------------------
    def _build_stars(self, rng):
        w, h, s, o, preset = self.w, self.h, self.s, self.options, self.preset
        area = min(1.6, max(0.5, w * h / (1080 * 1350)))
        n = max(12, int((36 + 90 * o.density) * preset.stars * area))
        min_d, pts, m = 0.62 * math.sqrt(w * h / n), np.zeros((n, 2)), 0
        for _ in range(n * 30):
            if m == n:
                break
            p = (0.02 + 0.96 * rng.random(2)) * (w, h)
            if m == 0 or np.min(np.hypot(pts[:m, 0] - p[0], pts[:m, 1] - p[1])) >= min_d:
                pts[m], m = p, m + 1
        pts, n = pts[:m], m
        self.n, self.x, self.y = n, pts[:, 0].copy(), pts[:, 1].copy()
        self.r = (0.7 + 1.9 * rng.random(n) ** 2.2) * s * 1.15
        self.depth = rng.random(n)
        self.phase = rng.random(n) * TAU
        self.tw = (0.35 + 0.9 * rng.random(n)) * preset.twinkle
        self.flare_per = 5 + 7 * rng.random(n)
        self.flare_ph = rng.random(n)
        self.flares = (self.r > np.quantile(self.r, 0.82)) if n else np.zeros(0, bool)
        self.bright = self.r > np.quantile(self.r, 0.7) if n else np.zeros(0, bool)
        self.theta = np.maximum(0.0, 0.75 * rng.random(n) ** 1.5 - 0.15)  # intensity at which this ambient star lights up (a quarter always shine)

    def _build_sky(self, rng, lyrics):
        """One star per sung line, on a meandering walk so the whole song draws a single constellation. A repeated line (a chorus)
        sits beside the star of its first occurrence and is linked to it, which makes that star brighter: choruses form dense clusters."""
        w, h = self.w, self.h
        self.births, self.line_end, self.sx, self.sy, self.reps = [], [], [], [], []
        self.edges = []  # (from star, to star), the target's birth decides when it draws
        first = {}
        if lyrics is None or not self.options.links:
            lines = []
        else:
            lines = [line for line in lyrics.lines if line.syllables and _line_key(line.text)]
        step = 0.11 * min(w, h)
        x, y, heading = w * (0.3 + 0.4 * rng.random()), h * (0.3 + 0.4 * rng.random()), rng.random() * TAU
        previous = -1
        for line in lines:
            key = _line_key(line.text)
            index = len(self.births)
            if key in first:
                home = first[key]
                ang = rng.random() * TAU
                self.sx.append(self.sx[home] + math.cos(ang) * step * 0.55)
                self.sy.append(self.sy[home] + math.sin(ang) * step * 0.55)
                self.edges.append((home, index))
                self.reps.append(0)
                self.reps[home] = min(3, self.reps[home] + 1)
            else:
                heading += math.radians(rng.uniform(-70, 70))
                nx, ny = x + math.cos(heading) * step * rng.uniform(0.7, 1.3), y + math.sin(heading) * step * rng.uniform(0.7, 1.3)
                if not (0.06 * w < nx < 0.94 * w and 0.08 * h < ny < 0.92 * h):  # turn back toward the middle
                    heading = math.atan2(h * 0.5 - y, w * 0.5 - x) + math.radians(rng.uniform(-40, 40))
                    nx, ny = x + math.cos(heading) * step, y + math.sin(heading) * step
                x, y = min(0.94 * w, max(0.06 * w, nx)), min(0.92 * h, max(0.08 * h, ny))
                self.sx.append(x)
                self.sy.append(y)
                self.reps.append(0)
                first[key] = index
                if previous >= 0:
                    self.edges.append((previous, index))
                previous = index
            self.births.append(line.start / 1000.0 - 0.15)
            self.line_end.append(line.end / 1000.0)
        self.births = np.array(self.births)
        self.line_end = np.array(self.line_end)
        self.sx, self.sy = np.array(self.sx), np.array(self.sy)
        self.rise_times = tuple(self.intensity.rises()) if self.intensity is not None else ()

    def _build_fx(self, rng):
        w, h, s = self.w, self.h, self.s
        r = lambda n: rng.random(n)  # noqa: E731
        self.p = {}
        for name in self.fx:
            if name == "sparkles":
                n = 44 if self.mood == "stellar" else 26
                self.p[name] = (r(n) * w, r(n) * h, 4 + 8 * r(n), r(n), (8 + 18 * r(n) ** 2) * s * (1.5 if self.mood == "stellar" else 1.0))
            elif name == "shooting":
                self.p[name] = (2.6 + 4.0 * r(7), r(7) * 13)
            elif name == "embers":
                n = 220
                side = np.where(r(n) < 0.5, -1.0, 1.0)  # thicker toward the sides, where the lyrics are not
                self.p[name] = (0.5 + 0.52 * side * r(n) ** 0.6, r(n), 0.18 + 0.4 * r(n), 0.18 + 0.95 * r(n) ** 2.2, r(n) * TAU,
                                1.2 + 3.0 * r(n), (2.4 + 4.6 * r(n) ** 2) * s, r(n))
            elif name == "hearts":
                n = 18
                self.p[name] = ((np.arange(n) + r(n)) / n, r(n), 0.035 + 0.055 * r(n), (22 + 70 * r(n) ** 2) * s, r(n) * TAU,
                                0.4 + 0.9 * r(n))
            elif name == "rain":
                self.p[name] = (r(70), r(70), 0.55 + 0.5 * r(70), 0.03 + 0.05 * r(70), 0.22 + 0.3 * r(70))
            elif name == "bokeh":
                self.p[name] = (r(10), r(10), (0.035 + 0.05 * r(10)) * min(w, h), 0.02 + 0.05 * r(10), 0.02 + 0.04 * r(10),
                                0.15 + 0.3 * r(10), r(10) * TAU, 0.09 + 0.09 * r(10))
            elif name == "aurora":
                self.p[name] = (0.18 + 0.4 * r(3), 0.03 + 0.05 * r(3), 0.7 + 1.1 * r(3), 0.12 + 0.2 * r(3), r(3) * TAU, 0.22 + 0.15 * r(3),
                                0.06 + 0.05 * r(3))
            elif name == "orbits":
                self.p[name] = (0.2 + 0.6 * r(3), 0.25 + 0.5 * r(3), (0.18 + 0.2 * r(3)) * min(w, h), (0.07 + 0.1 * r(3)) * min(w, h),
                                r(3) * 180, (r(3) - 0.5) * 6, 0.25 + 0.4 * r(3), r(3) * TAU)
            elif name == "wind":
                self.p[name] = (0.1 + 0.8 * r(9), 0.012 + 0.03 * r(9), 0.6 + 1.2 * r(9), 0.05 + 0.1 * r(9), r(9) * TAU, 0.18 + 0.2 * r(9),
                                0.16 + 0.18 * r(9))
            elif name == "dust":
                self.p[name] = (r(48), r(48), (0.01 + 0.03 * r(48)) * w, r(48) * TAU, 0.2 + 0.5 * r(48), (1.0 + 1.4 * r(48)) * s,
                                0.25 + 0.4 * r(48), r(48) * TAU)

    # ---- drawing --------------------------------------------------------------------------------------------------------------
    def draw(self, canvas, t, star_rgb, fx_rgb, energy=0.5):
        """`energy` is the song's intensity (0..1) now: stars, effects and the constellation's brightness follow it."""
        en = 0.5 if self.reduced else max(0.0, min(1.0, energy))
        t_fx = STATIC_T if self.reduced else t
        for name in self.fx:
            getattr(self, "_fx_" + name)(canvas, t_fx, fx_rgb, en)
        self._stars(canvas, t_fx, star_rgb, en)
        self._constellation(canvas, math.inf if self.reduced else t, star_rgb, en)
        if not self.reduced:
            self._shockwaves(canvas, t, star_rgb, fx_rgb)

    def _glow(self, canvas, x, y, r, rgb, a):
        if a < 0.01:
            return
        p = self._glow_paint
        p.setAlphaf(min(1.0, a))
        canvas.drawImageRect(_tinted_sprite(tuple(rgb)), skia.Rect.MakeXYWH(x - r, y - r, 2 * r, 2 * r), _SAMPLING, p)

    def _flare(self, canvas, x, y, r, rgb, a):
        self._glint.draw(canvas, x, y, r, rgb, a)

    def _line(self, canvas, x0, y0, x1, y1, rgb, a, width):
        self._stroke.setColor(_argb(rgb, a))
        self._stroke.setStrokeWidth(width)
        canvas.drawLine(x0, y0, x1, y1, self._stroke)

    def _tail(self, canvas, hx, hy, dx, dy, length, rgb, a, width):
        """A streak whose brightness fades away behind its head."""
        for j in range(8):
            f0, f1 = j / 8, (j + 1) / 8
            self._line(canvas, hx - dx * length * f0, hy - dy * length * f0, hx - dx * length * f1, hy - dy * length * f1, rgb,
                       a * (1 - f0) ** 2, width * (1 - 0.6 * f0))

    def _stars(self, canvas, t, rgb, en):
        """The ambient field: every star has a threshold and lights up once the song's intensity passes it."""
        s, preset = self.s, self.preset
        move = 0.0 if self.reduced else 1.0
        drift = 0.018 * min(self.w, self.h) * preset.drift * move
        px = self.x + self.depth * drift * np.sin(TAU * t / 83 + self.phase)
        py = self.y + self.depth * drift * 0.7 * np.cos(TAU * t / 131 + self.phase)
        twinkle = 0.85 if self.reduced else (0.65 + 0.35 * np.sin(t * self.tw * (1.0 + 0.8 * en) * 2 + self.phase))
        visible = np.clip((en * 1.15 + 0.05 - self.theta) / 0.3, 0.0, 1.0)
        visible = visible * visible * (3 - 2 * visible)
        alpha = (0.35 + 0.35 * np.minimum(1.0, self.r / (2.6 * s)) + 0.15 * self.depth) * twinkle * self.amp * visible
        for i in np.nonzero(alpha >= 0.02)[0]:
            a, r = float(alpha[i]), float(self.r[i])
            self._fill.setColor(_argb(rgb, a))
            canvas.drawCircle(float(px[i]), float(py[i]), r, self._fill)
            if self.bright[i]:
                self._glow(canvas, float(px[i]), float(py[i]), r * 5, rgb, a * 0.35)
            if self.flares[i] and not self.reduced:
                f = max(0.0, math.sin(TAU * (t / self.flare_per[i] + self.flare_ph[i]))) ** 14 * (0.6 + 0.8 * en) * float(visible[i])
                if f > 0.05:
                    self._flare(canvas, float(px[i]), float(py[i]), r * (4 + 9 * f), rgb, min(1.0, f) * self.amp)

    def _constellation(self, canvas, t, rgb, en):
        """One star per sung line, born as the line starts, joined to the one before it (or to the first time the line was sung)."""
        n = len(self.births)
        if not n:
            return
        s = self.s
        age = t - self.births
        alive = np.nonzero(age >= 0)[0]
        if not len(alive):
            return
        grow = np.clip(age / 0.5, 0.0, 1.0)
        grow = grow * grow * (3 - 2 * grow)
        up = np.clip((age - 0.15) / 0.2, 0.0, 1.0)
        down = np.clip((t - self.line_end) / 0.6, 0.0, 1.0)
        act = up * up * (3 - 2 * up) * (1 - down * down * (3 - 2 * down))
        light = (0.7 + 0.3 * en) * self.amp
        for ea, eb in self.edges:
            p = _smooth((t - self.births[eb]) / 0.9)
            if p <= 0:
                continue
            x0, y0, x1, y1 = self.sx[ea], self.sy[ea], self.sx[eb], self.sy[eb]
            strength = 0.34 + 0.3 * max(act[ea], act[eb])
            self._line(canvas, x0, y0, x0 + (x1 - x0) * p, y0 + (y1 - y0) * p, rgb, strength * light, max(1.0, 1.1 * s))
            if p < 1.0:
                self._glow(canvas, x0 + (x1 - x0) * p, y0 + (y1 - y0) * p, 7 * s, rgb, 0.8 * light)
        for i in alive:
            x, y, g, a = float(self.sx[i]), float(self.sy[i]), float(grow[i]), float(act[i])
            r = (1.7 + 0.55 * self.reps[i]) * s * 1.15 * (0.5 + 0.5 * g) * (1 + 0.5 * a)
            alpha = min(1.0, (0.55 + 0.12 * self.reps[i] + 0.4 * a) * g * light)
            self._fill.setColor(_argb(rgb, alpha))
            canvas.drawCircle(x, y, r, self._fill)
            self._glow(canvas, x, y, r * (4 + 5 * a + self.reps[i]), rgb, alpha * (0.3 + 0.4 * a))
            flare = math.exp(-(float(age[i]) / 0.45) ** 2) if age[i] < 1.4 else 0.0
            if flare > 0.05:  # the birth of a star is a visible event
                self._glint.draw(canvas, x, y, (9 + 13 * flare) * s, rgb, min(1.0, flare) * self.amp)

    def _shockwaves(self, canvas, t, star_rgb, fx_rgb):
        """When the song jumps up, a ring leaves the middle of the frame and each constellation star flares as it passes."""
        times = self.rise_times
        if not times:
            return
        w, h, s = self.w, self.h, self.s
        reach = 0.75 * max(w, h)
        cx, cy = w * 0.5, h * 0.46
        for r in times[bisect.bisect_left(times, t - 2.2):bisect.bisect_right(times, t)]:
            u = (t - r) / 2.0
            if u < 1.0:
                self._stroke.setColor(_argb(fx_rgb, (1 - u) ** 2 * 0.4 * self.amp))
                self._stroke.setStrokeWidth(max(1.0, 3.0 * s * (1 - u)))
                canvas.drawCircle(cx, cy, 12 * s + reach * u, self._stroke)
            for i in range(len(self.births)):
                if self.births[i] > t:
                    break
                arrival = r + 2.0 * math.hypot(self.sx[i] - cx, self.sy[i] - cy) / reach
                f = math.exp(-((t - arrival) / 0.3) ** 2)
                if f > 0.1:
                    self._glint.draw(canvas, float(self.sx[i]), float(self.sy[i]), (10 + 16 * f) * s, star_rgb, min(1.0, f) * self.amp)

    # ---- mood effects (each: closed form of t over seeded arrays) ------------------------------------------------------------
    def _fx_sparkles(self, canvas, t, rgb, en):
        x, y, per, ph, size = self.p["sparkles"]
        steady = 0.45 if self.mood == "stellar" else 0.0  # a starry sky keeps its stars lit between flares
        for i in range(len(x)):
            wave = math.sin(TAU * (t / per[i] + ph[i]))
            f = max(0.0, wave) ** 12 * (0.6 + 0.8 * en) + steady * (0.7 + 0.3 * wave)
            if f > 0.04:
                self._flare(canvas, float(x[i]), float(y[i]), float(size[i]) * (0.4 + 0.6 * f), rgb, min(1.0, f) * self.amp)

    def _fx_shooting(self, canvas, t, rgb, en):
        """A meteor shower: they all fall the same way, as seen from one place, and come more often as the song rises."""
        w, h, s = self.w, self.h, self.s
        per, ph = self.p["shooting"]
        sign = 1.0 if hash01(self.seed, 131) > 0.5 else -1.0
        for slot in range(len(per)):
            tt = t + ph[slot]
            idx = int(tt // per[slot])
            q = (tt - idx * per[slot]) / (0.9 + 0.5 * hash01(self.seed, 151 + slot, idx))
            if q >= 1.0:
                continue
            birth = idx * per[slot] - ph[slot]
            energy = self.intensity.at(birth) if self.intensity is not None and not self.reduced else en
            if hash01(self.seed, 141 + slot, idx) > 0.25 + 0.9 * energy:
                continue
            near = hash01(self.seed, 161 + slot, idx)  # nearer ones are longer, thicker and brighter
            ang = math.radians(27 + 9 * hash01(self.seed, 121 + slot, idx))
            dx, dy = math.cos(ang) * sign, math.sin(ang)
            run = (0.35 + 0.4 * near) * max(w, h) * q
            sx = (hash01(self.seed, 101 + slot, idx) * 0.9 + (0.0 if sign > 0 else 0.1)) * w
            hx, hy = sx + dx * run, (-0.05 + 0.55 * hash01(self.seed, 111 + slot, idx)) * h + dy * run
            a = math.sin(math.pi * q) ** 0.7 * self.amp * (0.6 + 0.4 * near)
            length = min(run, (0.12 + 0.2 * near) * max(w, h))
            self._glint.meteor(canvas, hx, hy, dx, dy, length, (3.0 + 3.5 * near) * s, rgb, a)
            for k in range(4):  # crumbs left along the tail
                f = (k + hash01(self.seed, 171 + k, idx)) / 4
                off = (hash01(self.seed, 181 + k, idx) - 0.5) * 22 * s
                self._glow(canvas, hx - dx * length * f - dy * off, hy - dy * length * f + dx * off, 5 * s, rgb, a * (1 - f))

    def _fx_embers(self, canvas, t, rgb, en):
        """Sparks blown up from a fire below the frame, cooling as they climb, over its warm haze."""
        w, h, s = self.w, self.h, self.s
        x0, y0, v, reach, ph, om, size, kind = self.p["embers"]
        own = self.options.fx_color is not None  # a chosen color replaces the fire palette
        haze = rgb if own else (225, 85, 15)
        strength = self.amp * (0.55 + 0.65 * en)
        for k in range(5):
            x = (k + 0.5) / 5 * w + math.sin(t * 0.35 + 2.1 * k) * 0.08 * w
            self._glow(canvas, x, h * (1.04 + 0.03 * math.sin(t * 0.8 + k)), 0.3 * max(w, h) * (0.8 + 0.3 * hash01(self.seed, 190, k)), haze,
                       strength * (0.75 if k in (0, 4) else 0.45))
        wind = 0.16 * (1.0 if hash01(self.seed, 191) > 0.5 else -1.0)
        count = len(x0) * (0.4 + 0.6 * en)
        for i in range(math.ceil(count)):
            life = (y0[i] + t * v[i]) % 1.0
            flicker = 0.7 + 0.3 * math.sin(t * om[i] * 5 + ph[i])
            a = math.sin(math.pi * life) ** 0.5 * flicker * self.amp * _smooth(count - i)
            if a < 0.03:
                continue
            sway = 0.02 * w
            x = float(x0[i] * w + wind * w * life ** 1.4 + math.sin(t * om[i] + ph[i]) * sway)
            y = float(h * (1.04 - life * reach[i]))
            color = rgb if own else heat(life * 0.9)
            if i % 11 == 0:  # a few drift past the lens: they swell and lose focus as they rise
                self._glint.bokeh(canvas, x + (x - w / 2) * 0.35 * life, y, float(size[i]) * (3 + 11 * life), color, float(a) * 0.7)
                continue
            if kind[i] < 0.3:  # round cinders among the streaks
                self._glow(canvas, x, y, float(size[i]) * 5, color, a)
                continue
            vx = wind * w * 1.4 * life ** 0.4 * v[i] + math.cos(t * om[i] + ph[i]) * sway * om[i]
            vy = -h * reach[i] * v[i]
            self._glint.spark(canvas, x, y, vx, vy, float(size[i]) * (3 + 9 * kind[i]), float(size[i]) * 0.65, color, float(a))

    def _fx_hearts(self, canvas, t, rgb, en):
        """Hearts drifting up, slowly spinning, in the song's heart style."""
        w, h = self.w, self.h
        x0, y0, v, size, ph, om = self.p["hearts"]
        count = len(x0) * (0.55 + 0.45 * en)
        for i in range(math.ceil(count)):
            life = (y0[i] + t * v[i]) % 1.0
            a = math.sin(math.pi * life) ** 0.5 * self.amp * _smooth(count - i) * (0.55 + 0.45 * size[i] / (92 * self.s))
            x = float(x0[i] * w + math.sin(t * om[i] + ph[i]) * 0.03 * w)
            y = float(h * (1.1 - 1.2 * life))
            if self.options.fx_color is not None:
                color = rgb
            else:
                color = SOFT_GOLD if self.hearts == "soft" else NEON[i % len(NEON)]
            beat = 1.0 + 0.09 * max(0.0, math.sin(t * 5.2 + ph[i])) ** 4
            near = _smooth((life - 0.35) / 0.65) if self.hearts != "neon" and i % 4 == 0 else 0.0  # some fly at the viewer
            self._glint.heart(canvas, x + (x - w / 2) * 0.3 * near, y, float(size[i]) * beat * (1.0 + 1.3 * near), self.hearts, color,
                              float(a), 0.22 * math.sin(t * om[i] * 0.7 + ph[i]),
                              0.55 + 0.45 * abs(math.cos(t * om[i] * 0.6 + ph[i])), t, self.seed + 37 * i, near)

    def _fx_rain(self, canvas, t, rgb, en):
        w, h, s = self.w, self.h, self.s
        x0, y0, v, ln, a0 = self.p["rain"]
        slope = 0.16
        count = len(x0) * (0.3 + 0.7 * en)
        for i in range(math.ceil(count)):
            length = ln[i] * h
            y = ((y0[i] + t * v[i]) % 1.0) * (h + length) - length
            x = x0[i] * w * 1.15 - 0.1 * w + slope * y
            alpha = float(a0[i]) * self.amp * _smooth(count - i)
            self._line(canvas, float(x), float(y), float(x - slope * length), float(y - length), rgb, alpha, 1.2 * s)

    def _fx_bokeh(self, canvas, t, rgb, en):
        w, h, s = self.w, self.h, self.s
        cx, cy, r, ax, ay, om, ph, a0 = self.p["bokeh"]
        for i in range(len(cx)):
            x = cx[i] * w + math.sin(t * om[i] + ph[i]) * ax[i] * w
            y = cy[i] * h + math.cos(t * om[i] * 0.8 + ph[i]) * ay[i] * h
            a = a0[i] * (0.75 + 0.25 * math.sin(t * om[i] * 1.7 + ph[i])) * self.amp * (0.6 + 0.8 * en)
            self._glow(canvas, float(x), float(y), float(r[i]), rgb, a * 2.2)
            self._stroke.setColor(_argb(rgb, a * 1.4))
            self._stroke.setStrokeWidth(1.4 * s)
            canvas.drawCircle(float(x), float(y), float(r[i]) * 0.55, self._stroke)

    def _fx_aurora(self, canvas, t, rgb, en):
        w, h = self.w, self.h
        yc, amp, kx, om, ph, hgt, a0 = self.p["aurora"]
        steps = 28
        top = max(0.0, float(min(yc - amp * 1.5)) * h)
        bottom = min(float(h), float(max(yc + amp * 1.5 + hgt)) * h)
        if self._aurora is None:  # soft shapes: an eighth-resolution strip looks the same and costs a sixty-fourth
            info = skia.ImageInfo.MakeN32Premul(max(1, w // 8), max(1, math.ceil((bottom - top) / 8)))
            self._aurora = canvas.makeSurface(info) or skia.Surface(info.width(), info.height())  # on the GPU when the frame is
        full, canvas = canvas, self._aurora.getCanvas()
        canvas.clear(skia.ColorTRANSPARENT)
        canvas.save()
        canvas.scale(0.125, 0.125)
        canvas.translate(0, -top)
        for i in range(len(yc)):
            tops = [(w * j / (steps - 1), h * (yc[i] + amp[i] * math.sin(kx[i] * TAU * j / (steps - 1) + t * om[i] + ph[i])
                                                 + 0.4 * amp[i] * math.sin(2.3 * kx[i] * TAU * j / (steps - 1) - t * om[i] * 0.7)))
                    for j in range(steps)]
            self._path.rewind()
            self._path.moveTo(*tops[0])
            for x, y in tops[1:]:
                self._path.lineTo(x, y)
            for x, y in reversed(tops):
                self._path.lineTo(x, y + hgt[i] * h)
            self._path.close()
            crest = h * (yc[i] - amp[i] * 1.4)  # not `top`: that is where the finished strip goes back
            shader = skia.GradientShader.MakeLinear([(0, crest), (0, crest + h * (hgt[i] + amp[i] * 2.8))],
                                                    [_argb(rgb, float(a0[i]) * self.amp * (0.7 + 0.5 * en)), _argb(rgb, 0.0)])
            canvas.drawPath(self._path, skia.Paint(AntiAlias=True, Shader=shader))
        canvas.restore()
        full.drawImageRect(self._aurora.makeImageSnapshot(), skia.Rect.MakeLTRB(0, top, w, top + self._aurora.height() * 8), _SAMPLING)

    def _fx_orbits(self, canvas, t, rgb, en):
        w, h, s = self.w, self.h, self.s
        cx, cy, rx, ry, rot0, rotv, om, ph = self.p["orbits"]
        for i in range(len(cx)):
            canvas.save()
            canvas.translate(float(cx[i] * w), float(cy[i] * h))
            canvas.rotate(float(rot0[i] + rotv[i] * t))
            self._stroke.setColor(_argb(rgb, 0.3 * self.amp))
            self._stroke.setStrokeWidth(1.2 * s)
            canvas.drawOval(skia.Rect.MakeLTRB(-float(rx[i]), -float(ry[i]), float(rx[i]), float(ry[i])), self._stroke)
            ang = t * om[i] + ph[i]
            dx, dy = float(rx[i] * math.cos(ang)), float(ry[i] * math.sin(ang))
            self._fill.setColor(_argb(rgb, 0.9 * self.amp))
            canvas.drawCircle(dx, dy, 2.6 * s, self._fill)
            self._glow(canvas, dx, dy, 12 * s, rgb, 0.6 * self.amp)
            canvas.restore()

    def _fx_wind(self, canvas, t, rgb, en):
        w, h, s = self.w, self.h, self.s
        y0, amp, kk, v, ph, ln, a0 = self.p["wind"]
        for i in range(len(y0)):
            head = ((t * v[i] + ph[i] / TAU) % 1.3 - 0.15) * w
            pts = []
            for j in range(8):
                x = head - ln[i] * w * j / 7
                pts.append((x, h * y0[i] + amp[i] * h * math.sin(kk[i] * TAU * x / w + t * 0.6 + ph[i])))
            for j in range(7):
                self._line(canvas, pts[j][0], pts[j][1], pts[j + 1][0], pts[j + 1][1], rgb, float(a0[i]) * self.amp * (1 - j / 7) ** 2, 1.6 * s)

    def _fx_dust(self, canvas, t, rgb, en):
        w, h = self.w, self.h
        x0, y0, amp, ph, om, size, a0, ph2 = self.p["dust"]
        for i in range(len(x0)):
            x = x0[i] * w + math.sin(t * om[i] * 0.4 + ph[i]) * amp[i]
            y = y0[i] * h + math.cos(t * om[i] * 0.3 + ph2[i]) * amp[i]
            a = a0[i] * (0.6 + 0.4 * math.sin(t * om[i] + ph[i])) * self.amp
            self._fill.setColor(_argb(rgb, a))
            canvas.drawCircle(float(x), float(y), float(size[i]), self._fill)

    def _fx_pulse(self, canvas, t, rgb, en):
        w, h, s = self.w, self.h, self.s
        period = 1.5
        for beat in (0.0, 0.24):
            u = ((t - beat) % period) / period
            a = (1 - u) ** 2 * 0.3 * self.amp * (0.5 + en)
            self._stroke.setColor(_argb(rgb, a))
            self._stroke.setStrokeWidth(max(0.8, 2.5 * s * (1 - u) + 0.6))
            canvas.drawCircle(w * 0.5, h * 0.46, s * 60 + 0.9 * min(w, h) * u ** 0.7, self._stroke)


def _overlay(alpha):
    """A black-or-white overlay image from an (h, w) alpha array. Premultiplied BGRA is the surface's native format: any other
    image type is composited through a path that is ~100x slower on the CPU raster."""
    a = np.asarray(alpha, np.uint8)
    return skia.Image.fromarray(np.stack([a, a, a, a], axis=-1), colorType=skia.ColorType.kBGRA_8888_ColorType,
                                alphaType=skia.AlphaType.kPremul_AlphaType)


_NEAREST = skia.SamplingOptions(skia.FilterMode.kNearest)


class Vhs:
    """Scanlines, a drifting tracking bar, animated noise, a faint flicker and a vignette; drawn over the background only."""

    def __init__(self, amount, size, seed, reduced=False):
        self.w, self.h = map(int, size)
        self.amount, self.seed, self.reduced = amount, seed, reduced
        s = min(self.w, self.h) / 1080.0
        self.period = max(2, round(4 * s))
        rows = np.zeros((self.h + 2 * self.period, 1), np.uint8)
        rows[::self.period] = round(255 * (0.10 + 0.22 * amount))
        self._lines = _overlay(rows)  # one column, stretched across the frame
        rng = np.random.default_rng(seed ^ 0x5648)
        self._noise = _overlay(rng.integers(0, round(10 + 40 * amount), (max(1, self.h // 4), max(1, self.w // 4)), dtype=np.uint8))
        yy, xx = np.mgrid[0:max(2, self.h // 8), 0:max(2, self.w // 8)]
        edge = np.hypot((xx / (xx.shape[1] - 1) - 0.5) * 2, (yy / (yy.shape[0] - 1) - 0.5) * 2) / math.sqrt(2)
        self._vignette = _overlay(np.clip((edge - 0.55) / 0.45, 0, 1) ** 1.5 * 255 * 0.38 * amount)
        self.bar_h = 0.06 * self.h
        glow = skia.ColorSetARGB(round(255 * 0.12 * (0.4 + amount)), 255, 255, 255)
        none = skia.ColorSetARGB(0, 255, 255, 255)
        self._bar = skia.Paint(Shader=skia.GradientShader.MakeLinear([(0, 0), (0, self.bar_h)], [none, glow, none], [0.0, 0.5, 1.0]))
        self._flicker = skia.Paint()
        self._sliver = skia.Paint()
        self._smooth = skia.SamplingOptions(skia.FilterMode.kLinear)

    def draw(self, canvas, t):
        t = STATIC_T if self.reduced else t
        w, h, a = self.w, self.h, self.amount
        shift = 0.0 if self.reduced else (t * 18) % self.period
        canvas.drawImageRect(self._lines, skia.Rect.MakeLTRB(0, shift - 2 * self.period, w, shift - 2 * self.period + self._lines.height()), _NEAREST)
        if not self.reduced:
            frame = int(t * 12)
            dx, dy = hash01(self.seed, 7, frame) * 40, hash01(self.seed, 8, frame) * 40
            canvas.drawImageRect(self._noise, skia.Rect.MakeLTRB(-dx, -dy, w + 40 - dx, h + 40 - dy), _NEAREST)
            top = ((t * 0.12 + hash01(self.seed, 9, 0)) % 1.2 - 0.1) * h
            canvas.save()
            canvas.translate(0, top)
            canvas.drawRect(skia.Rect.MakeLTRB(0, 0, w, self.bar_h), self._bar)
            canvas.restore()
            for j in range(10):  # horizontal tearing inside the bar
                x0 = hash01(self.seed, 20 + j, frame) * w
                y0 = top + hash01(self.seed, 40 + j, frame) * self.bar_h
                width = (0.05 + 0.25 * hash01(self.seed, 60 + j, frame)) * w
                light = hash01(self.seed, 80 + j, frame) > 0.4
                self._sliver.setColor(skia.ColorSetARGB(round(255 * (0.10 + 0.18 * a)), *((255, 255, 255) if light else (0, 0, 0))))
                canvas.drawRect(skia.Rect.MakeXYWH(x0, y0, width, max(1.0, h * 0.0025)), self._sliver)
        canvas.drawImageRect(self._vignette, skia.Rect.MakeWH(w, h), self._smooth)
