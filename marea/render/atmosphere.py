"""Chroma-only background atmosphere: a constellation that grows with the lyrics, mood effects that follow the song's intensity, and a VHS overlay.

Everything is a pure function of (seed, lyrics, options, timestamp): geometry is generated once from a seeded numpy generator, every frame
value is a closed form of `t` (sines and counter hashes), so seeking, the preview and the export draw identical frames. The background
color is never replaced: this layer only adds light on top of it.
"""
import bisect
import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import skia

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
    "love": Preset(0.8, 0.8, 0.7, 0.6, ("bokeh", "pulse", "sparkles"), (255, 140, 185)),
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
    fx = options.fx_color or lerp_rgb(PRESETS[mood].tint, ink, 0.25)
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
        self._path = skia.Path()

    def glow(self, canvas, x, y, r, rgb, a):
        if a < 0.01 or r <= 0:
            return
        self._glow.setAlphaf(min(1.0, a))
        canvas.drawImageRect(_tinted_sprite(tuple(rgb)), skia.Rect.MakeXYWH(x - r, y - r, 2 * r, 2 * r), _SAMPLING, self._glow)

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


def _line_key(text):
    return "".join(ch for ch in text.lower() if ch.isalnum())


class Atmosphere:
    """The constellation and its mood effects. `draw` only reads `t`; nothing is kept between frames."""

    def __init__(self, options, size, seed, mood, reduced=False, lyrics=None, intensity=None):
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
                self.p[name] = (r(14) * w, r(14) * h, 4 + 8 * r(14), r(14), (7 + 12 * r(14)) * s)
            elif name == "shooting":
                self.p[name] = (7 + 6 * r(3), r(3) * 13)
            elif name == "embers":
                self.p[name] = (r(36), r(36), 0.04 + 0.08 * r(36), (0.01 + 0.03 * r(36)) * w, r(36) * TAU, 0.6 + 1.6 * r(36),
                                (2.0 + 3.2 * r(36)) * s, 2 + 5 * r(36))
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
        for i in range(len(x)):
            f = max(0.0, math.sin(TAU * (t / per[i] + ph[i]))) ** 12 * (0.6 + 0.8 * en)
            if f > 0.04:
                self._flare(canvas, float(x[i]), float(y[i]), float(size[i]) * (0.4 + 0.6 * f), rgb, min(1.0, f) * self.amp)

    def _fx_shooting(self, canvas, t, rgb, en):
        w, h, s = self.w, self.h, self.s
        per, ph = self.p["shooting"]
        for slot in range(3):
            tt = t + ph[slot]
            idx = int(tt // per[slot])
            q = (tt - idx * per[slot]) / per[slot] / 0.10
            if q >= 1.0:
                continue
            birth = idx * per[slot] - ph[slot]
            energy = self.intensity.at(birth) if self.intensity is not None and not self.reduced else en
            if hash01(self.seed, 141 + slot, idx) > 0.25 + 0.9 * energy:
                continue
            sx, sy = (0.05 + 0.8 * hash01(self.seed, 101 + slot, idx)) * w, 0.45 * h * hash01(self.seed, 111 + slot, idx)
            ang = math.radians(18 + 30 * hash01(self.seed, 121 + slot, idx))
            sign = 1.0 if hash01(self.seed, 131 + slot, idx) > 0.5 else -1.0
            dx, dy = math.cos(ang) * sign, math.sin(ang)
            run = 0.5 * max(w, h) * q
            hx, hy = sx + dx * run, sy + dy * run
            a = math.sin(math.pi * q) * self.amp
            self._tail(canvas, hx, hy, dx, dy, 0.16 * max(w, h), rgb, a, 2.2 * s)
            self._glow(canvas, hx, hy, 9 * s, rgb, a)

    def _fx_embers(self, canvas, t, rgb, en):
        w, h = self.w, self.h
        x0, y0, v, amp, ph, om, size, fl = self.p["embers"]
        count = len(x0) * (0.35 + 0.65 * en)
        for i in range(math.ceil(count)):
            life = (y0[i] + t * v[i]) % 1.0
            a = math.sin(math.pi * life) ** 0.6 * (0.55 + 0.45 * math.sin(t * fl[i] + ph[i])) * self.amp * _smooth(count - i)
            if a < 0.03:
                continue
            x, y = x0[i] * w + math.sin(t * om[i] + ph[i]) * amp[i], h * (1.08 - life * 1.16)
            self._fill.setColor(_argb(rgb, a))
            canvas.drawCircle(float(x), float(y), float(size[i]), self._fill)
            self._glow(canvas, float(x), float(y), float(size[i]) * 7, rgb, a * 0.8)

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
