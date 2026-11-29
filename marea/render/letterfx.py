"""Chroma-only semantic effects drawn on a featured word: light and matter, not stamped symbols.

Every effect is a closed form of the timestamp over geometry seeded by the word (so seeking and exporting match), drawn in the word's local
frame (baseline at y=0) with soft sprites and tapered shapes: glints travel along the letters' outlines, water beads slide and ripple,
blood drips grow and let go, motes and embers rise, wisps stream.
"""
import math
from dataclasses import dataclass

import skia

from marea.render.atmosphere import Glint, _argb, _smooth, _tinted_sprite
from marea.wordfx.anim import hash01

TAIL_S = 0.8  # an effect finishes this long after its word
CRIMSON = (176, 22, 38)
_SAMPLING = skia.SamplingOptions(skia.FilterMode.kLinear)

# word -> recipe for the words whose meaning is matter rather than a category
BLOOD_WORDS = frozenset({"sangre", "sangrar", "sangrando", "herida", "heridas", "blood", "bleed", "bleeding", "wound", "wounds", "bleeds"})
# Chroma category -> recipe
RECIPES = {"love": "mote", "fire": "ember", "anger": "ember", "sadness": "bead", "water": "bead", "celestial": "glint",
           "loneliness": "wisp", "freedom": "wisp", "time": "wisp"}
# recipe -> (default color, mood tint source)
TINTS = {"mote": (255, 140, 185), "ember": (255, 115, 35), "bead": (150, 195, 255), "glint": (200, 220, 255),
         "wisp": (175, 215, 230), "drip": CRIMSON}


@dataclass(slots=True)
class Spot:
    """Where an effect lives: the word's ink box and letter slots in its own px (baseline at y=0)."""
    text: str
    size: float
    font: object
    left: float
    right: float
    top: float
    bottom: float
    letters: tuple  # (x, width) of every letter
    begin: float
    end: float
    seed: int
    recipe: str
    points: tuple | None = None  # points on the letters' outlines, built on first use


def recipe_for(text, category):
    if text.lower() in BLOOD_WORDS:
        return "drip"
    return RECIPES.get(category)


def _emission(spot, age, delay, period):
    """Age and index of the latest seeded birth in a slot, with emission closed at word end."""
    if age < delay:
        return None
    cycle = int((age - delay) // period)
    birth = delay + cycle * period
    return (age - birth, cycle) if spot.begin + birth < spot.end else None


def outline_points(spot, count=14):
    """Seeded points on the glyph outlines, left to right: where a shine can catch."""
    pts = []
    for i, ((x, _), ch) in enumerate(zip(spot.letters, spot.text)):
        if not ch.strip():
            continue
        path = spot.font.getPath(spot.font.textToGlyphs(ch)[0])
        if path is None:
            continue
        path.offset(x, 0)
        measure = skia.PathMeasure(path, False)
        while True:
            length = measure.getLength()
            for k in range(2):
                hit = measure.getPosTan(length * ((hash01(spot.seed, 500 + i, k) + 0.5 * k) % 1.0))
                if hit:
                    pts.append((hit[0].x(), hit[0].y(), hash01(spot.seed, 520 + i, k)))
            if not measure.nextContour():
                break
    pts.sort()
    step = max(1, len(pts) // count)
    return tuple(pts[::step][:count])


class LetterFx:
    def __init__(self):
        self.glint = Glint()
        self._fill = skia.Paint(AntiAlias=True)
        self._stroke = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style)
        self._sprite = skia.Paint(AntiAlias=True)
        self._path = skia.Path()

    def draw(self, canvas, spot, t, rgb, strength):
        """`strength` 0..1 (the Semantic slider); `rgb` is the effect color already readable on the background."""
        age = t - spot.begin
        fade = (1.0 - _smooth((t - spot.end) / TAIL_S)) * strength
        if age < 0.0 or fade <= 0.0:
            return
        getattr(self, "_" + spot.recipe)(canvas, spot, t, age, rgb, fade)

    def _glow(self, canvas, x, y, r, rgb, a):
        if a < 0.01 or r <= 0:
            return
        self._sprite.setAlphaf(min(1.0, a))
        canvas.drawImageRect(_tinted_sprite(tuple(rgb)), skia.Rect.MakeXYWH(x - r, y - r, 2 * r, 2 * r), _SAMPLING, self._sprite)

    # ---- glint: a shine travels through the letters, flaring where it crosses an outline ----------------------------------------
    def _glint(self, canvas, spot, t, age, rgb, fade):
        if spot.points is None:
            spot.points = outline_points(spot)
        run = min(1.3, spot.end - spot.begin) * 0.82
        span = max(spot.right - spot.left, 1.0)
        for x, y, h in spot.points:
            delay = ((x - spot.left) / span + 0.12 * h) * run
            emission = _emission(spot, age, max(0.0, delay), 0.70 + 0.42 * h)
            if emission is None:
                continue
            u, cycle = emission
            level = _smooth(u / 0.08) * math.exp(-((u - 0.09) / (0.13 + 0.04 * h)) ** 2) * fade
            if cycle:
                level *= 0.45
            if level > 0.04:
                self.glint.draw(canvas, x, y, spot.size * (0.10 + 0.20 * level), rgb, min(1.0, level), math.radians(14 * (h - 0.5)))

    # ---- bead: water that slides down a letter, leaves a wet trail and ripples at the baseline -----------------------------------
    def _bead(self, canvas, spot, t, age, rgb, fade):
        size = spot.size
        beads = 1 + min(2, len(spot.text) // 4)
        for k in range(beads):
            emission = _emission(spot, age, 0.19 * k, 1.25)
            if emission is None:
                continue
            u, cycle = emission
            slot = int(hash01(spot.seed, 600 + k, cycle) * len(spot.letters)) % len(spot.letters)
            x0, w0 = spot.letters[slot]
            x = x0 + w0 * (0.25 + 0.5 * hash01(spot.seed, 610 + k, cycle))
            r = size * (0.05 + 0.025 * hash01(spot.seed, 620 + k, cycle))
            y_top, y_end = spot.top + 0.22 * (spot.bottom - spot.top), spot.bottom + 0.05 * size
            fall = 0.43 + 0.18 * hash01(spot.seed, 630 + k, cycle)
            impact = u - fall
            if impact < 0.10:
                p = min(1.0, u / fall) ** 2
                y = y_top + (y_end - y_top) * p
                drift = math.sin(p * math.pi) * r * 0.45
                a = fade * _smooth(u / 0.09) * (1.0 - _smooth(impact / 0.10))
                self._streak(canvas, x + drift, max(y_top, y - r * (2 + 3 * p)), y, r, rgb, 0.35 * a)
                self._drop(canvas, x + drift, y, r * (1 + 0.15 * (1 - p)), rgb, a)
            for ring in range(2):
                q = impact / 0.48 - 0.15 * ring
                if not 0.0 < q < 1.0:
                    continue
                rx = r * (1.5 + 7 * q)
                a = _smooth(q / 0.15) * (1.0 - _smooth(q)) * 0.9 * fade
                self._stroke.setColor(_argb(rgb, a))
                self._stroke.setStrokeWidth(max(0.8, r * 0.16 * (1 - 0.5 * q)))
                canvas.drawOval(skia.Rect.MakeLTRB(x - rx, y_end - rx * 0.26, x + rx, y_end + rx * 0.26), self._stroke)

    def _streak(self, canvas, x, y0, y1, r, rgb, a):
        if y1 - y0 < r:
            return
        self.glint.spike(canvas, x, (y0 + y1) / 2, (y1 - y0) / 2, r * 0.32, math.pi / 2, rgb, a)

    def _drop(self, canvas, x, y, r, rgb, a):
        """A bead of water: clear body, a bright rim and a specular highlight."""
        shader = skia.GradientShader.MakeRadial((x - 0.3 * r, y - 0.3 * r), 1.5 * r,
                                                [_argb((255, 255, 255), 0.85 * a), _argb(rgb, 0.5 * a), _argb(rgb, 0.22 * a)], [0.0, 0.45, 1.0])
        canvas.drawCircle(x, y, r, skia.Paint(AntiAlias=True, Shader=shader))
        self._stroke.setColor(_argb((255, 255, 255), 0.5 * a))
        self._stroke.setStrokeWidth(max(0.8, r * 0.14))
        canvas.drawCircle(x, y, r, self._stroke)
        self._fill.setColor(_argb((255, 255, 255), 0.95 * a))
        canvas.drawCircle(x - 0.38 * r, y - 0.4 * r, r * 0.22, self._fill)

    # ---- drip: a viscous thread grows from a letter's foot, swells at the tip and lets go ---------------------------------------
    def _drip(self, canvas, spot, t, age, rgb, fade):
        size = spot.size
        for k in range(min(3, 1 + len(spot.text) // 3)):
            t0 = 0.04 + 0.18 * k + 0.10 * hash01(spot.seed, 700 + k, 0)
            u = age - t0
            if u < 0 or spot.begin + t0 >= spot.end:
                continue
            slot = int(hash01(spot.seed, 710 + k, 0) * len(spot.letters)) % len(spot.letters)
            x0, w0 = spot.letters[slot]
            x = x0 + w0 * (0.3 + 0.4 * hash01(spot.seed, 720 + k, 0))
            top = spot.bottom - 0.04 * size
            reach = size * (0.30 + 0.28 * hash01(spot.seed, 730 + k, 0))
            grow = min(0.54 + 0.30 * hash01(spot.seed, 740 + k, 0), max(0.18, spot.end - spot.begin - t0 + 0.12))
            p = _smooth(u / grow)
            length = reach * (1 - (1 - p) ** 3)
            bulb = size * (0.05 + 0.012 * p)
            drop_u = (u - grow) / 0.48  # the bulb breaks away and falls
            neck = size * 0.028
            if drop_u < 0:
                tip = top + length
            else:
                tip = top + length + drop_u * drop_u * size * 0.5
            a = fade * _smooth(u / 0.11) * (1.0 - _smooth(drop_u))
            if a <= 0.02:
                continue
            if drop_u < 0:
                self._ribbon(canvas, x, top, tip, size * 0.05, neck, bulb, rgb, a)
            else:
                stub = max(0.0, length * (1 - min(1.0, drop_u * 2)))
                if stub > 1:
                    self._ribbon(canvas, x, top, top + stub, size * 0.05, neck * 0.6, neck * 0.6, rgb, fade * max(0.0, 1 - drop_u * 1.5))
                self._bulb(canvas, x, tip, bulb, rgb, a)

    def _bulb(self, canvas, x, y, r, rgb, a):
        shader = skia.GradientShader.MakeRadial((x - 0.3 * r, y - 0.35 * r), 1.6 * r,
                                                [_argb((255, 210, 210), 0.9 * a), _argb(rgb, 0.95 * a), _argb((70, 6, 14), 0.95 * a)], [0.0, 0.5, 1.0])
        canvas.drawCircle(x, y, r, skia.Paint(AntiAlias=True, Shader=shader))

    def _ribbon(self, canvas, x, y0, y1, w0, w1, bulb, rgb, a):
        """The thread: wide where it leaves the letter, narrow at the neck, ending in a swollen bulb."""
        path = self._path
        path.rewind()
        path.moveTo(x - w0 / 2, y0)
        path.cubicTo(x - w0 / 2, y0 + (y1 - y0) * 0.35, x - w1 / 2, y0 + (y1 - y0) * 0.55, x - w1 / 2, y1 - bulb)
        path.lineTo(x + w1 / 2, y1 - bulb)
        path.cubicTo(x + w1 / 2, y0 + (y1 - y0) * 0.55, x + w0 / 2, y0 + (y1 - y0) * 0.35, x + w0 / 2, y0)
        path.close()
        shader = skia.GradientShader.MakeLinear([(x, y0), (x, y1)], [_argb(rgb, 0.95 * a), _argb((84, 8, 18), 0.95 * a)])
        canvas.drawPath(path, skia.Paint(AntiAlias=True, Shader=shader))
        self._bulb(canvas, x, y1, bulb, rgb, a)
        self._stroke.setColor(_argb((255, 220, 220), 0.45 * a))
        self._stroke.setStrokeWidth(max(0.8, w1 * 0.22))
        canvas.drawLine(x - w1 * 0.18, y0 + (y1 - y0) * 0.1, x - w1 * 0.18, y1 - bulb * 1.1, self._stroke)

    # ---- mote: warm light rising from the letters ------------------------------------------------------------------------------
    def _mote(self, canvas, spot, t, age, rgb, fade):
        size, span = spot.size, max(spot.right - spot.left, 1.0)
        for i in range(10):
            life = 0.95 + 0.5 * hash01(spot.seed, 800 + i, 0)
            delay = 0.035 * i + 0.24 * hash01(spot.seed, 801 + i, 0)
            emission = _emission(spot, age, delay, life + 0.08)
            if emission is None:
                continue
            elapsed, cycle = emission
            u = elapsed / life
            if u >= 1.0:
                continue
            bend = (hash01(spot.seed, 802 + i, cycle) - 0.5) * size * 0.48
            x = spot.left + span * hash01(spot.seed, 803 + i, cycle) + bend * u ** 1.5 + math.sin(u * 5) * size * 0.06
            y = spot.bottom - u ** 0.8 * (spot.bottom - spot.top + 0.52 * size)
            a = _smooth(u / 0.16) * (1.0 - _smooth((u - 0.38) / 0.62)) * fade * 0.9
            r = size * (0.018 + 0.025 * hash01(spot.seed, 804 + i, cycle)) * (1.0 - 0.24 * u)
            self._glow(canvas, x, y, r * 4, rgb, a * 0.5)
            self._fill.setColor(_argb((255, 255, 255), a * 0.9))
            canvas.drawCircle(x, y, r * 0.45, self._fill)

    # ---- ember: hot sparks that streak upward and cool -----------------------------------------------------------------------
    def _ember(self, canvas, spot, t, age, rgb, fade):
        size, span = spot.size, max(spot.right - spot.left, 1.0)
        for i in range(12):
            life = 0.55 + 0.45 * hash01(spot.seed, 900 + i, 0)
            delay = 0.022 * i + 0.19 * hash01(spot.seed, 901 + i, 0)
            emission = _emission(spot, age, delay, life + 0.08)
            if emission is None:
                continue
            elapsed, cycle = emission
            u = elapsed / life
            if u >= 1.0:
                continue
            drift = (hash01(spot.seed, 902 + i, cycle) - 0.5) * 0.68
            rise = 1.0 - (1.0 - u) ** 1.7
            x = spot.left + span * hash01(spot.seed, 903 + i, cycle) + (drift * u + 0.09 * math.sin(4 * u)) * size
            y = spot.bottom - size * 0.05 - rise * (spot.bottom - spot.top + 0.72 * size)
            a = _smooth(u / 0.11) * (1.0 - _smooth((u - 0.22) / 0.78)) * fade
            if a < 0.03:
                continue
            angle = math.atan2(-1.0, drift * 1.2) + math.pi
            heat = (255, 215 - int(110 * u), 110 - int(90 * u))
            self.glint.spike(canvas, x, y + size * 0.08, size * (0.06 + 0.15 * (1 - u)), size * 0.021, angle, heat, a)
            self._glow(canvas, x, y, size * (0.09 + 0.04 * hash01(spot.seed, 904 + i, cycle)), heat, a)

    # ---- wisp: faint threads of air streaming through the word ---------------------------------------------------------------------
    def _wisp(self, canvas, spot, t, age, rgb, fade):
        size = spot.size
        left = spot.left - 0.18 * size
        span = spot.right - spot.left + 0.56 * size
        for i in range(4):
            life = 0.78 + 0.40 * hash01(spot.seed, 1001 + i, 0)
            emission = _emission(spot, age, 0.13 * i, life + 0.12)
            if emission is None:
                continue
            elapsed, cycle = emission
            u = elapsed / life
            if u >= 1.0:
                continue
            y0 = spot.top + (spot.bottom - spot.top) * (0.10 + 0.80 * hash01(spot.seed, 1000 + i, cycle)) - size * 0.22 * u
            length = span * (0.22 + 0.27 * hash01(spot.seed, 1002 + i, cycle)) * _smooth(u / 0.45)
            head = left + (0.28 * hash01(spot.seed, 1003 + i, cycle) + 1.2 * u ** 1.4) * span
            amp = size * (0.04 + 0.04 * hash01(spot.seed, 1004 + i, cycle))
            envelope = _smooth(u / 0.20) * (1.0 - _smooth((u - 0.43) / 0.57))
            pts = [(head - length * j / 9, y0 + amp * math.sin((head - length * j / 9) / size * 5 + t * 1.2 + i)) for j in range(10)]
            for j in range(9):
                a = (1 - j / 9) ** 1.6 * 0.52 * fade * envelope
                self._stroke.setColor(_argb(rgb, a))
                self._stroke.setStrokeWidth(max(1.0, size * 0.016 * (1 - 0.5 * j / 9)))
                canvas.drawLine(pts[j][0], pts[j][1], pts[j + 1][0], pts[j + 1][1], self._stroke)
