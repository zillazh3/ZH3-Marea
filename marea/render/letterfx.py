"""Chroma-only semantic effects drawn on a featured word: light and matter, not stamped symbols.

Every effect is a closed form of the timestamp over geometry seeded by the word (so seeking and exporting match), drawn in the word's local
frame (baseline at y=0) with soft sprites and tapered shapes: glints travel along the letters' outlines, water beads slide and ripple,
blood drips grow and let go, hearts and embers rise, wisps stream, a cloud word's letters deform into cloud, and sky, sun and night
words are painted with theirs.
"""
import math
import string
from bisect import bisect_left
from dataclasses import dataclass, replace
from functools import lru_cache

import skia

from marea.render import cloudform, waterform
from marea.render.atmosphere import (AURA, FIRE, FIRE_FPS, GOLD, LETTER_UNIT, NEON, SOFT_GOLD, Glint, _argb, _smooth, _tinted_sprite, heat,
                                     letter_fire, style_of)
from marea.wordfx import config
from marea.wordfx._math import lerp_rgb
from marea.wordfx.anim import hash01 as _hash01, noise1
from marea.wordfx.contrast import contrast

hash01 = lru_cache(maxsize=1 << 14)(_hash01)  # a word asks for the same few dozen values every frame
TAIL_S = 0.8  # an effect finishes this long after its word
CRIMSON = (176, 22, 38)
_SAMPLING = skia.SamplingOptions(skia.FilterMode.kLinear)

# word -> recipe for the words whose meaning is matter rather than a category
BLOOD_WORDS = frozenset({"sangre", "sangrar", "sangrando", "herida", "heridas", "blood", "bleed", "bleeding", "wound", "wounds", "bleeds"})
# words that name a sky: their letters are painted with it (see `paint` and `aura`)
WORD_RECIPES = {**dict.fromkeys(("cielo", "cielos", "día", "días", "dia", "dias", "sky", "skies", "day", "days"), "sky"),
                **dict.fromkeys(("sol", "soles", "sun"), "sun"), **dict.fromkeys(("noche", "noches", "night", "nights"), "night")}
PAINTED = frozenset(WORD_RECIPES.values())
_PUNCT = string.punctuation + "¿¡…“”‘’«»—"
# painted recipe -> (stop colors top to foot, the same hues deep enough for a light background, stop positions, seconds to take them)
PAINTS = {
    "sky": (((138, 112, 232), (255, 108, 152), (255, 142, 66), (255, 218, 112)),
            ((92, 66, 190), (214, 50, 116), (226, 96, 20), (206, 132, 0)), (0.0, 0.38, 0.70, 1.0), 0.9),
    "sun": (((255, 246, 184), (255, 224, 84), (255, 190, 24)), ((206, 134, 0), (226, 122, 0), (204, 88, 0)), (0.0, 0.5, 1.0), 1.4),
    "night": (((72, 98, 214), (118, 156, 240), (212, 228, 255)), ((24, 40, 122), (44, 74, 178), (74, 108, 196)), (0.0, 0.52, 1.0), 0.9),
}
WHITE = (255, 255, 255)
TWINKLES = (WHITE, (196, 218, 255), (150, 186, 255))
# Chroma category -> recipe
RECIPES = {"love": "neon_heart", "fire": "ember", "anger": "ember", "sadness": "bead", "water": "bead", "celestial": "glint",
           "loneliness": "wisp", "freedom": "wisp", "time": "wisp"}
# recipe -> (default color, mood tint source)
TINTS = {"neon_heart": (255, 60, 140), "fire_heart": (255, 70, 165), "soft_heart": SOFT_GOLD, "ember": (255, 115, 35), "bead": (150, 195, 255), "glint": (200, 220, 255),
         "wisp": (175, 215, 230), "drip": CRIMSON, "cloud": (232, 238, 250), "sky": (255, 140, 100), "sun": (255, 200, 50),
         "night": (120, 155, 255)}
# these fly in front of the letters; behind them a huge word would hide them
OVER = frozenset({"ember", "glint", "neon_heart", "fire_heart", "soft_heart", "sun", "night"})
# library category -> the flying effect the Standard style borrows (hearts take their look from `style_of`)
STANDARD = {"fire": "ember", "anger": "ember", "scream": "ember", "love": "heart", "desire": "heart", "tenderness": "heart",
            "celestial": "glint", "light": "glint", "cloud": "cloud"}
# Standard-style families picked by the matched lemma (inflections and accents come from the lexicon): recipe -> (categories, lemmas).
# The category must still be one of its own, so a negated word ("no puedo respirar" -> anguish) keeps the plain look. They add a layer
# on top of WordFX's own particles instead of replacing them.
FAMILIES = {
    "leaf": (frozenset({"growth", "healing", "calm", "breath", "spring"}),
             frozenset("vivir vida vivo esencia esencial curar aliviar alivio sanar respirar respiro florecer renacer life alive essence "
                       "essential heal relief breathe breathing bloom blooming cambiar cambio raiz cadena change root chain".split())
             | {"to live", "wanna live", "only live", "let me live", "live forever", "live again"}),
    "photo": (frozenset({"photo"}),
              frozenset("foto fotografia fotografiar enfocar enfoque desenfocar desenfoque desenfocado retrato camara photo photograph "
                        "picture focus unfocus blur camera snapshot".split())
              | {"foto mental", "tomar una foto", "sacar una foto", "mental picture", "mental photo", "take a picture", "take a photo",
                 "in focus", "out of focus"}),
    # "marea" is the app's own name and stays as it is; crying words stay with sadness
    "liquid": (frozenset({"water"}),
               frozenset("agua tsunami fuente ola mar lluvia llover rio oceano water fountain wave ocean sea rain river".split())),
    "flight": (frozenset({"air", "freedom"}),
               frozenset("volar vuelo ala talaria elevar despegar fly flight wing soar".split()) | {"take off", "alzar el vuelo"}),
}
EXITS = frozenset({"liquid", "flight"})  # words that melt or take off once sung, then come back
# photo words that ask to lose the focus: with `focus_invert` they blur as they are sung instead of sharpening
UNFOCUS = frozenset({"desenfocar", "desenfoque", "desenfocado", "unfocus", "blur", "out of focus"})
FLASH_RGB = (255, 244, 224)
REFORM_S = 0.4  # an effect that left a word unlike itself gives it back over this long
# a cloud's mood, by the feeling around its word: below the first it storms, above the second the sun catches it
STORM_BELOW, SUN_ABOVE = -0.2, 0.2
BOLT = (176, 204, 255)
# mood -> (top, foot) colors the letters take as they turn into cloud
PUFFS = {"pearl": ((246, 249, 255), (196, 208, 244)), "storm": ((170, 182, 218), (86, 96, 140)),
         "sun": ((255, 244, 184), (248, 200, 98))}
# recipe -> the fire its letters wear once their syllable ends
LETTER_FLAMES = {"ember": FIRE, "neon_heart": AURA, "fire_heart": AURA, "soft_heart": GOLD, "sun": GOLD}
GLITTER = ((255, 214, 80), (255, 238, 160), (240, 184, 40), (255, 252, 228))
# Chroma category -> how a blooming word sheds its dark ink ("dust" for the rest)
PURGE = {"fire": "ash", "anger": "ash", "sadness": "wash", "water": "wash", "love": "dust", "celestial": "dust", "freedom": "dust",
         "loneliness": "wind", "time": "wind"}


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
    windows: tuple = ()  # purge recipes: per letter (onset_s, seconds it takes to purify)
    colors: tuple | None = None  # purge recipes: (ink it sheds, light it turns into)
    ends: tuple = ()  # per letter, when its syllable ends: a fire word's letter catches fire then
    valence: float = 0.0  # the feeling around the word (FxPlan.feeling), -1 sad .. 1 happy
    gain: float = 1.0  # photo words: the flash is softer when another one went off moments before
    invert: bool = False  # photo words: lose the focus instead of finding it
    pace: float = 1.0  # below 1 a word that melts or takes off does it faster: its line is about to leave
    vine: tuple | None = None  # life words: the stem and leaves, planted on first use


def word_recipe(text):
    """The painted recipe a word asks for by itself, or None."""
    return WORD_RECIPES.get(text.lower().strip(_PUNCT))


def recipe_for(text, category, categories=()):
    """`categories` are the library ones behind `category`: they tell lust from love from tenderness."""
    if text.lower() in BLOOD_WORDS:
        return "drip"
    if word_recipe(text):
        return word_recipe(text)
    if any(c.split(".")[0] == "cloud" for c in categories):  # Chroma files clouds under freedom
        return "cloud"
    if category == "love":
        return (style_of(categories) or "neon") + "_heart"
    return RECIPES.get(category)


def standard_recipe(categories, text="", lemma=""):
    """The effect a Standard-style word gets for itself, its lemma or its library categories, or None (WordFX's own particles only)."""
    if word_recipe(text):
        return word_recipe(text)
    heads = {category.split(".")[0] for category in categories}
    family = next((name for name, (cats, lemmas) in FAMILIES.items() if lemma in lemmas and heads & cats), None)
    if family:
        return family
    recipe = next((STANDARD[head] for head in (category.split(".")[0] for category in categories) if head in STANDARD), None)
    return (style_of(categories) or "neon") + "_heart" if recipe == "heart" else recipe


def _sung_at(spot, i):
    return spot.windows[i][0] if spot.windows else spot.begin


def _onset(spot, k):
    """Seconds after the word's begin at which letter `k` is sung (0 without syllable timing)."""
    return max(0.0, spot.windows[k][0] - spot.begin) if spot.windows else 0.0


def _source(spot, i, slots, jitter):
    """Where and when slot `i` of `slots` is born, as WordFX's own particles are: from a letter, never before it is sung.
    Returns (x, delay after the word's begin); `jitter` (s) spreads the births while the word still lasts."""
    u = (i + hash01(spot.seed, 1300, i)) / slots * len(spot.letters)
    k = min(len(spot.letters) - 1, int(u))
    x, w = spot.letters[k]
    onset = _onset(spot, k)
    room = max(0.0, spot.end - spot.begin - onset) * 0.5
    return x + w * (u - k), onset + hash01(spot.seed, 1301, i) * min(jitter, room)


def _emission(spot, age, delay, period):
    """Age and index of the latest seeded birth in a slot, with emission closed at word end."""
    if age < delay:
        return None
    cycle = int((age - delay) // period)
    birth = delay + cycle * period
    return (age - birth, cycle) if spot.begin + birth < spot.end else None


def _count(n):
    """A family's particle count under the quality dial: none at density 0, never more than twice the default."""
    density = max(0.0, min(2.0, config.FX.letter_density))
    return max(1, round(n * density)) if n > 0 and density > 0.0 else 0


def exit_seconds(recipe):
    """How long a word of an `EXITS` recipe takes to melt or take off."""
    return max(0.3, config.FX.water_exit_s if recipe == "liquid" else config.FX.flight_exit_s)


def exit_pace(exit_s, room):
    """How much of its full length an exit may take (and its way back) when the line leaves `room` seconds after the word."""
    return max(0.75, min(1.0, room / (exit_s + REFORM_S)))


def _unfurl(x):
    """0..1, quick to open and slow to settle."""
    return 1.0 - (1.0 - max(0.0, min(1.0, x))) ** 3


@lru_cache(maxsize=64)
def _deepen(rgb):
    """The word's own color as foliage: more saturated and darker, so a leaf reads against the letters it grows on."""
    gray = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    return tuple(int(max(0.0, min(255.0, (gray + (c - gray) * 1.9) * 0.74))) for c in rgb)


def plant(spot):
    """A life word's vine, a pure function of the word: (stem path, its measure, (x, distance along it) samples, leaves).
    The stem climbs from the baseline to the ascenders and back; each leaf is (x, y, aim degrees, length, born at, blossom, phase,
    its box once fully grown)."""
    em = spot.font.getSize()
    left = spot.letters[0][0] - 0.05 * em
    right = spot.letters[-1][0] + spot.letters[-1][1] + 0.08 * em
    turn = 6.28 * hash01(spot.seed, 6000)

    def height(x):
        wave = math.tanh(2.2 * math.sin(6.2832 * (x - left) / (1.5 * em) + turn)) / math.tanh(2.2)  # lingers high and low
        return -em * (0.33 + 0.4 * wave) + em * 0.04 * noise1(spot.seed + 6010, x / (0.3 * em))

    steps = max(8, int((right - left) / (0.08 * em)))
    points = [(left + (right - left) * i / steps, height(left + (right - left) * i / steps)) for i in range(steps + 1)]
    stem = skia.Path()
    stem.moveTo(*points[0])
    for (x0, y0), (x1, y1) in zip(points[1:-1], points[2:]):
        stem.quadTo(x0, y0, (x0 + x1) / 2, (y0 + y1) / 2)
    stem.lineTo(*points[-1])
    measure = skia.PathMeasure(stem, False)
    total = measure.getLength()
    samples = [(measure.getPosTan(total * i / 64)[0].x(), total * i / 64) for i in range(65)]

    inked = [k for k in range(min(len(spot.letters), len(spot.text))) if spot.text[k].strip()]
    each = _count(config.FX.vine_leaves)
    slots = each * len(inked)
    count = min(slots, max(0, config.FX.vine_max_leaves))
    leaves, order = [], {}
    for i in range(count):
        slot = i * slots // count  # a long word thins out evenly instead of running out of leaves
        k, j = inked[slot // each], slot % each
        h = lambda salt: hash01(spot.seed, salt, i)  # noqa: E731
        x0, w = spot.letters[k]
        x = x0 + w * (j + 0.2 + 0.6 * h(6100)) / each
        y = height(x)
        end = spot.ends[k] if k < len(spot.ends) else spot.end
        order[end] = order.get(end, -1) + 1  # one after another inside their syllable
        length = em * (0.3 + 0.13 * h(6120))
        leaves.append((x, y, (-90.0 if y < -0.33 * em else 90.0) + 100.0 * (h(6110) - 0.5), length,
                       end + 0.06 * order[end], h(6130) < 0.18, 6.28 * h(6140), skia.Rect.MakeLTRB(0.0, -0.27 * length, length, 0.27 * length)))
    return stem, measure, samples, tuple(leaves)


def flash_level(age):
    """0..1 brightness of a camera flash `age` seconds after it goes off: a 30 ms rise and an exponential fall, once."""
    if age < 0.0:
        return 0.0
    return _smooth(age / 0.03) * math.exp(-max(0.0, age - 0.03) / max(0.05, config.FX.flash_decay_s))


def cloud_mood(valence):
    return "storm" if valence <= STORM_BELOW else "sun" if valence >= SUN_ABOVE else "pearl"


def strike(spot, age):
    """Lightning of a sad cloud: (flash level 0..1, strike number). A double flicker at most every 1.2 s, never a strobe; the first
    waits for the cloud to form and none starts once the word is over."""
    period, length = 1.2 + 0.8 * hash01(spot.seed, 1750), spot.end - spot.begin
    first = max(0.2, min(0.75, 0.7 * length))
    number, u = divmod(age - first, period)
    if number < 0 or first + number * period >= length:
        return 0.0, 0
    return max(math.exp(-((u - 0.06) / 0.04) ** 2), 0.75 * math.exp(-((u - 0.19) / 0.05) ** 2)), int(number)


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
        self._flakes = tuple(skia.Path() for _ in GLITTER)
        self._blade = skia.Path()  # a unit leaf, stem to tip along x
        self._blade.moveTo(-1.0, 0.0)
        self._blade.quadTo(-0.15, -0.85, 1.0, 0.0)
        self._blade.quadTo(-0.05, 0.65, -1.0, 0.0)
        self._blade.close()
        self._plume = skia.Path()  # a unit feather, quill to tip along x
        self._plume.moveTo(-0.65, 0.0)
        self._plume.cubicTo(-0.3, -0.45, 0.45, -0.4, 1.0, -0.08)
        self._plume.cubicTo(0.55, 0.18, -0.1, 0.32, -0.65, 0.0)
        self._plume.close()
        self._blurred = skia.Paint(AntiAlias=True)
        self._exposed = skia.Paint(AntiAlias=True, BlendMode=skia.BlendMode.kPlus)
        self._blurs = {}  # sigma in quarter px -> mask filter
        self._foliage = {}  # color -> leaf image
        self._sprig = skia.Path()  # the grown part of a stem

    def draw(self, canvas, spot, t, rgb, strength):
        """`strength` 0..1 (the Semantic slider); `rgb` is the effect color already readable on the background."""
        age = t - spot.begin
        if spot.recipe in EXITS:  # their matter lasts as long as the exit and only then fades
            tail = exit_seconds(spot.recipe) + 0.3
            fade = (1.0 - _smooth(((t - spot.end) / spot.pace - 0.6 * tail) / (0.4 * tail))) * strength
        else:
            fade = (1.0 - _smooth((t - spot.end) / TAIL_S)) * strength
        if spot.recipe == "leaf" and age >= 0.0 and strength > 0.0:  # what has grown stays for as long as the line does
            self._vine(canvas, spot, t, rgb, strength)
        if age < 0.0 or fade <= 0.0 or spot.recipe == "cloud":  # a cloud is its letters themselves: see `morph`
            return
        getattr(self, "_" + spot.recipe)(canvas, spot, t, age, rgb, fade)

    def ignite(self, canvas, spot, i, x, y, t, strength):
        """Wrap letter `i`, whose origin is at (x, y), in flames from the moment its syllable ends: fire for a fire word, golden
        fire for a tender one, a short pink aura for the other love words."""
        if i >= len(spot.ends):
            return
        end = spot.ends[i]
        if spot.recipe == "sun":  # a held «sol» is one syllable: its fire cannot wait for the whole word
            end = min(end, _sung_at(spot, i) + 0.35)
        if t < end:
            return
        fade = (1.0 - _smooth((t - spot.end) / TAIL_S)) * strength
        style = LETTER_FLAMES[spot.recipe]
        loop = letter_fire(spot.font, spot.text[i], style) if fade > 0.0 else None
        if loop is None:
            return
        unit = spot.font.getSize() * LETTER_UNIT
        if style is AURA:  # it swells in softly and breathes more slowly than fire
            self.glint.blaze(canvas, loop, x, y, unit, unit, int(t * FIRE_FPS * 0.6) + 7 * i, 0.85 * fade * _smooth((t - end) / 0.35))
        else:
            flare = 1.0 - _smooth((t - end) / 0.5)  # it catches with a burst of light
            self.glint.blaze(canvas, loop, x, y, unit, unit * (1.0 + 0.18 * flare), int(t * FIRE_FPS) + 7 * i,
                             fade * _smooth((t - end) / 0.14), near=0.35 * flare)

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
            letter = max((k for k, (x0, _) in enumerate(spot.letters) if x0 <= x), default=0)
            emission = _emission(spot, age, max(0.0, delay, _onset(spot, letter)), 0.70 + 0.42 * h)
            if emission is None:
                continue
            u, cycle = emission
            level = _smooth(u / 0.08) * math.exp(-((u - 0.09) / (0.13 + 0.04 * h)) ** 2) * fade
            if cycle:
                level *= 0.45
            if level > 0.04:
                self.glint.draw(canvas, x, y, spot.size * (0.10 + 0.20 * level), rgb, min(1.0, level), math.radians(14 * (h - 0.5)))
        size = spot.size
        for i in range(3):  # shooting stars crossing the letters already sung
            emission = _emission(spot, age, _onset(spot, 0) + 0.1 + 0.33 * i, 1.0)
            if emission is None:
                continue
            u, cycle = emission
            q = u / 0.75
            if q >= 1.0:
                continue
            ang = math.radians(22 + 14 * hash01(spot.seed, 540 + i, cycle))
            dx, dy = math.cos(ang), math.sin(ang)
            run = (1.0 + 0.7 * hash01(spot.seed, 550 + i, cycle)) * size * q
            front = max((x0 + w for k, (x0, w) in enumerate(spot.letters) if _onset(spot, k) <= age - u), default=spot.left)
            x = spot.left - 0.3 * size + max(0.0, front - spot.left) * hash01(spot.seed, 560 + i, cycle) + dx * run
            y = spot.top - 0.35 * size + 0.5 * size * hash01(spot.seed, 570 + i, cycle) + dy * run
            self.glint.meteor(canvas, x, y, dx, dy, min(run, 0.8 * size), 0.024 * size, rgb, math.sin(math.pi * q) ** 0.7 * fade)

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
                self._ring(canvas, x, y_end, r * (1.5 + 7 * q), max(0.8, r * 0.16 * (1 - 0.5 * q)), rgb,
                           _smooth(q / 0.15) * (1.0 - _smooth(q)) * 0.9 * fade)

    def _ring(self, canvas, x, y, rx, width, rgb, a):
        """A ripple seen almost edge-on."""
        self._stroke.setColor(_argb(rgb, a))
        self._stroke.setStrokeWidth(width)
        canvas.drawOval(skia.Rect.MakeLTRB(x - rx, y - rx * 0.26, x + rx, y + rx * 0.26), self._stroke)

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

    # ---- hearts: they bloom off the letters and float up, beating: neon for love, burning for lust, soft gold for tenderness ----------
    def _neon_heart(self, canvas, spot, t, age, rgb, fade):
        self._hearts(canvas, spot, age, "neon", rgb, fade)

    def _fire_heart(self, canvas, spot, t, age, rgb, fade):
        self._hearts(canvas, spot, age, "fire", rgb, fade)

    def _soft_heart(self, canvas, spot, t, age, rgb, fade):
        self._hearts(canvas, spot, age, "soft", rgb, fade)
        self._glitter(canvas, spot, t, fade)

    def _glitter(self, canvas, spot, t, fade):
        """Gold glitter shaken off each letter once it is sung: tiny flakes that sink and wink, a few flashing as stars."""
        em = spot.font.getSize()  # the letters' real size: `spot.size` may be enlarged for the flying matter
        for path in self._flakes:
            path.rewind()
        flashes = []
        for i, ((x, w), ch) in enumerate(zip(spot.letters, spot.text)):
            if not ch.strip():
                continue
            onset = spot.windows[i][0] if spot.windows else spot.begin
            for k in range(28):
                born = onset + 0.55 * hash01(spot.seed, 1500 + k, i)
                life = 0.8 + 0.7 * hash01(spot.seed, 1530 + k, i)
                if t < born:
                    continue
                cycle = int((t - born) // life)
                if born + cycle * life >= spot.end:
                    continue
                f = (t - born) / life - cycle
                h = lambda salt: hash01(spot.seed, salt + 7 * k + 131 * cycle, i)  # noqa: E731
                gx = x + w * (-0.15 + 1.3 * h(1600)) + em * 0.07 * math.sin(5 * f + 6.28 * h(1700))
                gy = -em * (1.05 - 1.25 * h(1800)) + em * 0.3 * f * f
                wink = abs(math.sin(8.0 * t + 6.28 * h(1900)))
                grow = _smooth(f / 0.12) * (1.0 - _smooth((f - 0.6) / 0.4))
                r = em * (0.008 + 0.022 * h(2000) ** 2) * grow * (0.25 + 0.75 * wink)
                if r < 0.4:
                    continue
                path = self._flakes[k % len(GLITTER)]
                path.moveTo(gx, gy - r)
                path.lineTo(gx + r * 0.55, gy)
                path.lineTo(gx, gy + r)
                path.lineTo(gx - r * 0.55, gy)
                path.close()
                if k % 7 == 0 and wink > 0.85:
                    flashes.append((gx, gy, r * 7.0, (wink - 0.85) / 0.15 * grow))
        for path, color in zip(self._flakes, GLITTER):
            self._fill.setColor(_argb(color, fade))
            canvas.drawPath(path, self._fill)
        for gx, gy, r, a in flashes:
            self.glint.draw(canvas, gx, gy, r, GLITTER[3], min(1.0, a * fade))

    def _hearts(self, canvas, spot, age, style, rgb, fade):
        size = spot.size
        count = 11 if style == "neon" else 7  # a burning ring is busy: fewer of them, each one readable
        for i in range(count):
            life = 1.1 + 0.6 * hash01(spot.seed, 800 + i, 0)
            x0, delay = _source(spot, i, count, 0.3)
            emission = _emission(spot, age, delay, life + 0.05)
            if emission is None:
                continue
            elapsed, cycle = emission
            u = elapsed / life
            if u >= 1.0:
                continue
            h = lambda salt: hash01(spot.seed, salt + i, cycle)  # noqa: E731
            x = x0 + (h(810) - 0.5) * 0.2 * size + math.sin(u * 4 + 6 * h(820)) * 0.08 * size
            y = spot.top + (spot.bottom - spot.top) * (0.1 + 0.9 * h(830)) - 0.65 * size * u
            a = _smooth(u / 0.15) * (1.0 - _smooth((u - 0.55) / 0.45)) * fade
            r = size * (0.07 + 0.1 * h(840) ** 2) * (0.5 + 0.5 * _smooth(u / 0.25))
            r *= 1.0 + 0.12 * max(0.0, math.sin(elapsed * 9)) ** 4
            if style != "neon":  # an open ring reads smaller than a neon tube
                r *= 1.35
            color = NEON[int(h(850) * len(NEON))] if style == "neon" else rgb
            near = _smooth((u - 0.3) / 0.7) if style != "neon" and i % 3 == 0 else 0.0  # some fly at the viewer
            self.glint.heart(canvas, x, y, r * (1.0 + 1.2 * near), style, color, a, (h(860) - 0.5) * 0.7,
                             0.6 + 0.4 * abs(math.cos(u * 3 + 6 * h(870))), age, spot.seed + 41 * i, near)

    # ---- ember: a shower of sparks torn off the word by the heat, streaking up and cooling ----------------------------------------
    def _ember(self, canvas, spot, t, age, rgb, fade):
        size = spot.size
        for i in range(46):
            life = 0.6 + 0.6 * hash01(spot.seed, 900 + i, 0)
            x0, delay = _source(spot, i, 46, 0.35)
            emission = _emission(spot, age, delay, life + 0.05)
            if emission is None:
                continue
            elapsed, cycle = emission
            u = elapsed / life
            if u >= 1.0:
                continue
            h = lambda salt: hash01(spot.seed, salt + i, cycle)  # noqa: E731
            drift = (h(980) - 0.35) * 1.1  # a draft pushes most of them one way
            climb = 0.7 + 0.9 * h(1020)
            x = x0 + (h(1060) - 0.5) * 0.1 * size + size * (drift * u + 0.07 * math.sin(8 * u + 6 * h(1100)))
            y = spot.bottom - size * (0.05 + 0.5 * h(1140)) - climb * size * (1.0 - (1.0 - u) ** 1.6)
            a = _smooth(u / 0.08) * (1.0 - _smooth((u - 0.45) / 0.55)) * fade
            if i % 8 == 0:  # an ember thrown at the lens: it swells and blurs
                self.glint.bokeh(canvas, x + drift * size * u, y, size * (0.025 + 0.13 * u), heat(0.2 + 0.5 * u), a * 0.65)
                continue
            vx = drift + 0.56 * math.cos(8 * u + 6 * h(1100))
            vy = -climb * 1.6 * (1.0 - u) ** 0.6 - 0.15
            fine = h(1180)
            self.glint.spark(canvas, x, y, vx, vy, size * (0.06 + 0.2 * fine * (1 - 0.5 * u)), size * (0.006 + 0.009 * fine), heat(u), a)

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

    # ---- leaf: leaves sprout from the sung letters and drift off, fireflies gather round the syllable being sung --------------
    def _leaf(self, canvas, spot, t, age, rgb, fade):
        em = spot.font.getSize()
        under = tuple(int(v) for v in lerp_rgb(rgb, (0, 0, 0), 0.38))
        vein = tuple(int(v) for v in lerp_rgb(rgb, WHITE, 0.5))
        count = _count(config.FX.leaf_count)
        for i in range(count):
            h = lambda salt: hash01(spot.seed, salt, i)  # noqa: E731
            life = 1.3 + 0.7 * h(2500)
            x0, delay = _source(spot, i, count, 0.3)
            emission = _emission(spot, age, delay, life + 0.6)
            if emission is None or emission[0] >= life:
                continue
            elapsed, cycle = emission
            u = elapsed / life
            wind = noise1(spot.seed + 2600 + i, 1.4 * elapsed + 7.3 * cycle)
            lean = 1.0 if h(2520) > 0.3 else -1.0  # a breeze takes most of them one way
            x = x0 + em * (lean * (0.3 + 0.55 * h(2510)) * u + 0.2 * wind)
            y = spot.top + em * (0.12 * h(2530) - 0.12) - em * (0.95 * u - 0.5 * u * u)
            r = em * (0.17 + 0.09 * h(2540)) * _smooth(elapsed / 0.28)
            a = _smooth(elapsed / 0.1) * (1.0 - _smooth((u - 0.6) / 0.4)) * fade
            flip = math.cos(2.6 * elapsed * (0.7 + 0.6 * h(2550)) + 6.28 * h(2560))  # it turns over in the air
            canvas.save()
            canvas.translate(x, y)
            canvas.rotate(360.0 * h(2570) + 55.0 * wind + 70.0 * u)
            canvas.scale(r, r * math.copysign(max(0.3, abs(flip)), flip))
            self._fill.setColor(_argb(rgb if flip >= 0.0 else under, a))
            canvas.drawPath(self._blade, self._fill)
            self._stroke.setColor(_argb(vein, 0.7 * a))
            self._stroke.setStrokeWidth(0.08)
            canvas.drawLine(-0.9, 0.0, 0.55, 0.0, self._stroke)
            canvas.restore()
        self._fireflies(canvas, spot, t, age, spot.colors[1] if spot.colors else rgb, fade)

    def _leaf_image(self, rgb):
        """One leaf, stem end at the left, painted once per color: blade, midrib and side veins."""
        image = self._foliage.get(rgb)
        if image is None:
            if len(self._foliage) >= 32:
                self._foliage.clear()
            surface = skia.Surface(128, 64)
            canvas = surface.getCanvas()
            canvas.clear(skia.ColorTRANSPARENT)
            blade = skia.Path()
            blade.moveTo(2, 32)
            blade.cubicTo(30, -6, 88, 4, 126, 32)
            blade.cubicTo(88, 60, 30, 70, 2, 32)
            blade.close()
            light = tuple(int(v) for v in lerp_rgb(rgb, WHITE, 0.45))
            shade = tuple(int(v) for v in lerp_rgb(rgb, (0, 0, 0), 0.35))
            canvas.drawPath(blade, skia.Paint(AntiAlias=True, Shader=skia.GradientShader.MakeLinear(
                [(0, 0), (128, 64)], [_argb(light, 1.0), _argb(rgb, 1.0), _argb(shade, 1.0)])))
            line = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=3.0, Color=_argb(light, 0.9))
            canvas.drawLine(2, 32, 108, 32, line)
            line.setStrokeWidth(1.8)
            for x in (30, 52, 74):
                canvas.drawLine(x, 32, x + 18, 16, line)
                canvas.drawLine(x, 32, x + 18, 48, line)
            line.setStrokeWidth(2.5)
            line.setColor(_argb(shade, 0.9))
            canvas.drawPath(blade, line)
            image = self._foliage[rgb] = surface.makeImageSnapshot()
        return image

    def _vine(self, canvas, spot, t, rgb, strength):
        """A stem climbing the word as it is sung; each syllable's leaves unfurl when it ends, then sway."""
        if _count(config.FX.vine_leaves) == 0 or config.FX.vine_max_leaves <= 0:
            return
        if spot.vine is None:
            spot.vine = plant(spot)
        stem, measure, samples, leaves = spot.vine
        front = samples[0][0]
        for k, (x, w) in enumerate(spot.letters):
            p = _smooth((t - _sung_at(spot, k)) / 0.35)
            if p > 0.0:
                front = max(front, x + w * p)
        if front <= samples[0][0]:
            return
        i = min(len(samples) - 1, bisect_left(samples, (front,)))
        (xa, da), (xb, db) = samples[max(0, i - 1)], samples[i]
        reach = db if front >= xb else da + (db - da) * (front - xa) / max(1e-6, xb - xa)
        em = spot.font.getSize()
        green = _deepen(rgb)
        self._sprig.rewind()
        measure.getSegment(0.0, reach, self._sprig, True)
        for width, color, a in ((0.045, tuple(int(v) for v in lerp_rgb(green, (0, 0, 0), 0.3)), 1.0), (0.015, green, 0.9)):
            self._stroke.setColor(_argb(color, a * strength))
            self._stroke.setStrokeWidth(max(1.0, width * em))
            canvas.drawPath(self._sprig, self._stroke)
        image = self._leaf_image(green)
        grow_s = max(0.05, config.FX.vine_grow_s)
        petal = tuple(int(v) for v in lerp_rgb(spot.colors[1] if spot.colors else rgb, WHITE, 0.55))
        self._sprite.setAlphaf(min(1.0, strength))
        for x, y, aim, length, born, blossom, phase, full in leaves:
            grown = _unfurl((t - born) / grow_s)
            if grown <= 0.0:
                continue
            canvas.save()
            canvas.translate(x, y)
            canvas.rotate(aim * (0.25 + 0.75 * grown) + 7.0 * math.sin(1.7 * t + phase))  # it opens out, then lives in the breeze
            r = length * grown
            box = full if grown >= 1.0 else skia.Rect.MakeLTRB(0.0, -0.27 * r, r, 0.27 * r)
            canvas.drawImageRect(image, box, _SAMPLING, self._sprite)
            canvas.restore()
            bloom = _unfurl((t - born - 0.6 * grow_s) / grow_s) if blossom else 0.0
            if bloom > 0.0:
                self._fill.setColor(_argb(petal, strength))
                for k in range(5):
                    angle = 1.2566 * k + phase
                    canvas.drawCircle(x + 0.055 * em * bloom * math.cos(angle), y + 0.055 * em * bloom * math.sin(angle),
                                      0.042 * em * bloom, self._fill)
                self._fill.setColor(_argb((255, 214, 90), strength))
                canvas.drawCircle(x, y, 0.032 * em * bloom, self._fill)

    def _fireflies(self, canvas, spot, t, age, light, fade):
        em = spot.font.getSize()
        core = tuple(int(v) for v in lerp_rgb(light, WHITE, 0.65))
        centers = [x + w / 2 for x, w in spot.letters]
        front = centers[0]  # glides from letter to letter as they are sung
        for k in range(1, len(centers)):
            front += (centers[k] - centers[k - 1]) * _smooth((t - _sung_at(spot, k)) / 0.35)
        pull = 0.3 * (1.0 - _smooth((t - spot.end) / 0.4))
        count = _count(config.FX.firefly_count)
        for i in range(count):
            h = lambda salt: hash01(spot.seed, salt, i)  # noqa: E731
            x0, delay = _source(spot, i, count, 0.4)
            seen = age - delay
            if seen < 0.0 or spot.begin + delay >= spot.end:
                continue
            speed = 0.55 + 0.55 * h(3000)
            x = x0 + em * (0.4 * (h(3010) - 0.5) + 0.75 * noise1(spot.seed + 3020 + i, speed * t))
            y = -em * (0.05 + 1.15 * h(3030)) + em * 0.5 * noise1(spot.seed + 3120 + i, 1.25 * speed * t)
            x += (front - x) * pull
            flicker = 0.5 + 0.5 * noise1(spot.seed + 3220 + i, 6.0 * t)  # irregular, never a metronome
            a = fade * _smooth(seen / 0.5) * (0.15 + 0.85 * flicker * flicker)
            self.glint.glow(canvas, x, y, em * 0.3, light, 0.75 * a)
            self.glint.glow(canvas, x, y, em * 0.09, core, a)

    # ---- photo: a flash as the word starts, then each letter comes into focus and develops its color as it is sung -----------
    def _photo(self, canvas, spot, t, age, rgb, fade):
        level = flash_level(t - _sung_at(spot, 0)) * min(0.7, config.FX.flash_peak) * spot.gain * fade  # hard cap: photosensitivity
        if level < 0.01:
            return
        em = spot.font.getSize()
        canvas.save()
        canvas.translate((spot.left + spot.right) / 2, (spot.top + spot.bottom) / 2)
        canvas.scale((spot.right - spot.left) / 2 + 1.3 * em, 1.5 * em)
        self.glint.glow(canvas, 0.0, 0.0, 1.0, FLASH_RGB, level, bloom=True)
        self.glint.glow(canvas, 0.0, 0.0, 0.55, WHITE, 0.6 * level, bloom=True)
        canvas.restore()

    def _blur(self, sigma):
        key = max(1, round(sigma * 4))
        mask = self._blurs.get(key)
        if mask is None:
            if len(self._blurs) >= 128:
                self._blurs.clear()
            mask = self._blurs[key] = skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, key / 4)
        return mask

    def develop(self, canvas, spot, i, x, y, color, alpha, t, strength):
        """Draw letter `i` still developing: soft, washed out and overexposed. False once it is sharp (the caller draws it)."""
        if t < spot.begin or strength <= 0.0 or i >= len(spot.text) or not spot.text[i].strip():
            return False
        onset = _sung_at(spot, i)
        done = spot.ends[i] if i < len(spot.ends) else spot.end
        p = _smooth((t - onset) / max(0.05, min(done, spot.end) - onset))
        soft = p * (1.0 - _smooth((t - spot.end) / REFORM_S)) if spot.invert else 1.0 - p
        soft *= strength
        if soft < 0.02:
            return False
        em = spot.font.getSize()
        gray = 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]
        washed = lerp_rgb(color, (round(gray),) * 3, config.FX.develop_desat * soft)
        washed = lerp_rgb(washed, WHITE, config.FX.develop_exposure * soft)
        sigma = config.FX.develop_blur_em * em * soft
        self._blurred.setMaskFilter(self._blur(sigma))
        self._blurred.setColor(_argb(washed, alpha))
        canvas.drawString(spot.text[i], x, y, spot.font, self._blurred)
        self._exposed.setMaskFilter(self._blur(2.5 * sigma))
        self._exposed.setColor(_argb(WHITE, alpha * config.FX.develop_exposure * soft))
        canvas.drawString(spot.text[i], x, y, spot.font, self._exposed)
        return True

    # ---- liquid: each sung syllable's letters fill with water; at the end they melt, shed drops and pool ----------------------
    def pour(self, canvas, spot, i, x, y, color, alpha, t, strength, water=(124, 196, 240), behind=None):
        """Draw letter `i` as water, in place of its glyph. False when the plain glyph is the caller's to draw: before its syllable
        and once the word has come back after melting."""
        if i >= len(spot.text) or not spot.text[i].strip() or strength <= 0.0:
            return False
        timed = len(spot.ends) >= len(spot.letters)
        first = next(k for k in range(len(spot.letters)) if not timed or spot.ends[k] == spot.ends[i])
        onset = _sung_at(spot, first)
        if t < onset:
            return False
        over, length = (t - spot.end) / spot.pace, exit_seconds("liquid")
        if over >= length:
            back = _smooth((over - length) / REFORM_S)
            if back >= 1.0:
                return False
            self._fill.setColor(_argb(color, alpha * back))
            canvas.drawString(spot.text[i], x, y, spot.font, self._fill)
            return True
        sung = (spot.ends[i] if timed else spot.end) - onset
        gone = max(0.0, over - 0.12 * hash01(spot.seed, 4100, i)) / (length - 0.12)  # the letters let go one by one
        alpha *= 1.0 - _smooth((gone - 0.75) / 0.25)
        if alpha < 0.004:
            return True
        canvas.save()
        canvas.translate(x, y)
        drawn = waterform.draw_letter(canvas, spot.font, spot.text[i], ink=color, water=water, alpha=alpha, t=t,
                                      fill=_smooth((t - onset) / max(0.25, min(0.9, sung))), melt=_smooth(gone / 0.6),
                                      shift=spot.letters[i][0], behind=behind, refract_em=config.FX.water_refract_em, amount=min(1.0, strength))
        canvas.restore()
        return drawn

    def _liquid(self, canvas, spot, t, age, rgb, fade):
        """A ripple at the foot of each letter as it is sung and water running off it; once the word melts, drops and their splash."""
        em = spot.font.getSize()
        bright = tuple(int(v) for v in lerp_rgb(rgb, WHITE, 0.45))
        for k, (x, w) in enumerate(spot.letters):
            q = (t - _sung_at(spot, k)) / 0.7
            if 0.0 < q < 1.0:
                self._ring(canvas, x + w / 2, 0.08 * em, em * (0.1 + 0.4 * q), max(0.8, 0.025 * em * (1 - q)), bright,
                           _smooth(q / 0.15) * (1.0 - _smooth(q)) * 0.7 * fade)
        count = _count(config.FX.water_drops)
        for i in range(count):  # while sung, it keeps running off the letters
            h = lambda salt: hash01(spot.seed, salt, i)  # noqa: E731
            x0, delay = _source(spot, i, count, 0.5)
            emission = _emission(spot, t - spot.begin, delay + 0.15, 0.6 + 0.3 * h(4300))
            if emission is None or emission[0] >= 0.55:
                continue
            p = emission[0] / 0.55
            x = x0 + em * 0.05 * math.sin(9.0 * p + 6.0 * h(4310))
            y = em * (-0.05 + 0.7 * p * p)
            a = _smooth(p / 0.15) * (1.0 - _smooth((p - 0.7) / 0.3)) * fade
            self._streak(canvas, x, max(-0.05 * em, y - em * 0.28 * p), y, em * 0.05, bright, 0.5 * a)
            self._drop(canvas, x, y, em * 0.05, rgb, a)
        for i in range(2 * count if t >= spot.end else 0):  # the melt throws them off
            h = lambda salt: hash01(spot.seed, salt, i)  # noqa: E731
            x0, w0 = spot.letters[int(h(4200) * len(spot.letters)) % len(spot.letters)]
            u = (t - spot.end) / spot.pace - 0.08 - 0.6 * exit_seconds("liquid") * h(4210)
            if u < 0.0:
                continue
            fall = 0.34 + 0.14 * h(4220)
            x = x0 + w0 * h(4230) + em * (h(4240) - 0.5) * 0.5 * min(u, fall)
            floor = em * (0.45 + 0.2 * h(4250))
            if u < fall:
                p = u / fall
                y = -0.25 * em * h(4260) - 0.35 * em * p + (floor + 0.35 * em) * p * p  # thrown up a little, then it falls
                self._drop(canvas, x, y, em * (0.065 + 0.035 * h(4270)), rgb, _smooth(u / 0.07) * fade)
            else:
                q = (u - fall) / 0.35
                if q < 1.0:
                    self._ring(canvas, x, floor, em * (0.08 + 0.3 * q), max(0.8, 0.02 * em * (1 - q)), bright,
                               (1.0 - _smooth(q)) * 0.9 * fade)

    # ---- flight: the sung letters float on the wind, shedding feathers over drifting haze; at the end they take off ----------
    def soar(self, canvas, spot, i, x, y, color, alpha, t, strength):
        """Draw letter `i` airborne, in place of its glyph. False when the plain glyph is the caller's to draw: before it is sung
        and once the word has come back after taking off."""
        if i >= len(spot.text) or not spot.text[i].strip() or strength <= 0.0:
            return False
        since = t - _sung_at(spot, i)
        if since < 0.0:
            return False
        over = (t - spot.end) / spot.pace
        ch, em, wide = spot.text[i], spot.font.getSize(), spot.letters[i][1]
        length = exit_seconds("flight")
        if over >= length:
            back = _smooth((over - length) / REFORM_S)
            if back >= 1.0:
                return False
            self._fill.setColor(_argb(color, alpha * back))
            canvas.drawString(ch, x, y, spot.font, self._fill)
            return True
        lift = config.FX.flight_lift_em * em * strength * _smooth(since / 0.5)
        dx = 0.6 * lift * noise1(spot.seed + 5100 + i, 0.8 * t)
        dy = -lift * (1.0 + 0.9 * noise1(spot.seed + 5000 + i, 1.1 * t))
        tilt = 5.0 * strength * _smooth(since / 0.5) * noise1(spot.seed + 5200 + i, 0.9 * t)
        late = 0.3 * i / max(1, len(spot.letters) - 1)  # they leave one after another
        gone = max(0.0, over - late) / (length - late)
        away = gone ** 2.0 * strength  # eased in: it hangs a moment, then goes
        dx += em * (0.45 + 0.5 * hash01(spot.seed, 5300, i)) * away + 0.12 * em * math.sin(5.0 * gone + i) * gone
        dy -= 1.6 * em * away
        alpha *= 1.0 - _smooth((gone - 0.6) / 0.4)
        if alpha < 0.004:
            return True
        if gone > 0.0:  # wisps of cloud stay where it was, spreading as the letter thins out
            puff = _smooth(gone / 0.5) * (1.0 - _smooth((gone - 0.7) / 0.3)) * strength
            for k in range(2):
                self.glint.glow(canvas, x + wide / 2 + dx * (0.35 + 0.4 * k), y - 0.35 * em + dy * (0.35 + 0.4 * k),
                                em * (0.28 + 0.3 * gone), PUFFS["pearl"][k], 0.34 * puff)
        canvas.save()
        canvas.translate(x + wide / 2 + dx, y + dy)
        canvas.rotate(tilt + 6.0 * away)
        canvas.scale(1.0 - 0.2 * away, 1.0 + 0.85 * away)
        canvas.translate(-wide / 2, 0.0)
        speed = min(1.0, 3.0 * away)
        if speed > 0.02:  # soft streaks left behind, only once it is moving fast
            self._blurred.setMaskFilter(self._blur(0.05 * em))
            for k in (2, 1):
                self._blurred.setColor(_argb(color, alpha * speed * 0.22 / k))
                canvas.drawString(ch, 0.0, k * 0.22 * em * away, spot.font, self._blurred)
        part = max(0.0, min(1.0, config.FX.flight_cloud)) * _smooth(since / 0.6)  # how much cloud the sung letter already is
        leaving = _smooth((gone - 0.15) / 0.6)
        entry = cloudform.glyph_field(spot.font, ch) if part > 0.0 or leaving > 0.0 else None
        if entry is None:
            self._fill.setColor(_argb(color, alpha))
            canvas.drawString(ch, 0.0, 0.0, spot.font, self._fill)
        else:  # partly the cloud it flies through, and all of it as it leaves
            bounds, (crown, foot) = entry[1], PUFFS["pearl"]
            cloudform.draw_letter(canvas, spot.font, ch, box=(bounds.left() * em, bounds.top() * em, bounds.right() * em, bounds.bottom() * em),
                                  ink=color, crown=crown, foot=foot, bolt=BOLT, alpha=alpha, t=t, age=10.0, sung=0.4,
                                  most=cloudform.MOST * (part + (1.0 - part) * leaving) * strength,
                                  tint=min(1.0, part + 0.3 * leaving), flash=0.0, phase=float(i))
        canvas.restore()
        return True

    def _flight(self, canvas, spot, t, age, rgb, fade):
        since = t - _sung_at(spot, 0)
        if since < 0.0:
            return
        em = spot.font.getSize()
        pale = tuple(int(v) for v in lerp_rgb(rgb, WHITE, 0.65))
        left, span = spot.left - 0.8 * em, spot.right - spot.left + 1.6 * em
        length = exit_seconds("flight") * spot.pace
        rising = 1.2 * em * _smooth((t - spot.end) / length)  # the haze follows the word up
        flying = replace(spot, end=spot.end + 0.6 * length)  # streaks and feathers go on while it takes off
        count = _count(6)
        for i in range(count):  # soft haze sliding under the word
            h = lambda salt: hash01(spot.seed, salt, i)  # noqa: E731
            along = (h(5400) + (0.12 + 0.12 * h(5410)) * since) % 1.0
            a = config.FX.flight_haze * math.sin(math.pi * along) * _smooth(since / 0.6) * fade
            canvas.save()
            canvas.translate(left + span * along, em * (-0.05 + 0.35 * h(5420)) - rising * h(5430))
            canvas.scale(em * (0.55 + 0.5 * h(5440)), em * (0.16 + 0.1 * h(5450)))
            self.glint.glow(canvas, 0.0, 0.0, 1.0, pale, a * 1.5)
            canvas.restore()
        self._wisp(canvas, flying, t, since, pale, 0.8 * fade)  # thin streaks passing by sell the motion
        count = _count(config.FX.flight_feathers)
        for i in range(count):  # a nod to Hermes' winged sandals
            h = lambda salt: hash01(spot.seed, salt, i)  # noqa: E731
            x0, delay = _source(spot, i, count, 0.5)
            life = 1.1 + 0.5 * h(5500)
            emission = _emission(flying, age, delay, life + 0.4)
            if emission is None or emission[0] >= life:
                continue
            u = emission[0] / life
            sway = noise1(spot.seed + 5600 + i, 1.6 * emission[0])
            r = em * (0.32 + 0.14 * h(5510))
            canvas.save()
            canvas.translate(x0 + em * ((0.2 + 0.5 * h(5520)) * u + 0.22 * sway), -em * (0.9 + 0.35 * h(5530)) + em * 0.8 * u * u)  # clear of the letters, so they read
            canvas.rotate(28.0 * sway + 40.0 * (h(5540) - 0.5))
            canvas.scale(r, r)
            a = _smooth(u / 0.15) * (1.0 - _smooth((u - 0.55) / 0.45)) * fade
            self._fill.setColor(_argb(pale, 0.85 * a))
            canvas.drawPath(self._plume, self._fill)
            self._stroke.setColor(_argb(WHITE, 0.9 * a))
            self._stroke.setStrokeWidth(0.07)
            canvas.drawLine(-1.0, 0.04, 0.8, -0.1, self._stroke)
            canvas.restore()

    # ---- sky, sun, night: each sung letter takes the colors of its sky, over the light that sky gives -------------------------
    def paint(self, canvas, spot, i, x, y, color, alpha, t, strength, light=False, bg=None):
        """Draw letter `i` painted, in place of its glyph (`color` and `alpha` are the glyph's). False before it is sung.
        `light`: the background is light. `bg`: its color, so a stop that would vanish into it leans toward the ink (night: darker
        first, so it stays night on a blue background)."""
        age = t - _sung_at(spot, i)
        if age < 0.0 or not spot.text[i].strip() or strength <= 0.0:
            return False
        stops, deep, positions, blend = PAINTS[spot.recipe]
        take = _smooth((age - 0.12) / blend) * strength
        # sun and night are born as white light; the sky blooms from the ink
        first = color if spot.recipe == "sky" or light else lerp_rgb(color, WHITE, _smooth(age / 0.06))
        stops = deep if light else stops
        if bg is not None:
            for k, c in enumerate(stops := list(stops)):
                if contrast(c, bg) < 1.8:
                    dim = lerp_rgb(c, (8, 12, 80), 0.7)
                    stops[k] = dim if spot.recipe == "night" and contrast(dim, bg) >= 1.8 else lerp_rgb(c, color, 0.6)
        colors = [_argb(tuple(int(v) for v in lerp_rgb(first, c, take)), alpha) for c in stops]
        em = spot.font.getSize()
        shader = skia.GradientShader.MakeLinear([(0, y - 0.76 * em), (0, y + 0.02 * em)], colors, list(positions))
        canvas.drawString(spot.text[i], x, y, spot.font, skia.Paint(AntiAlias=True, Shader=shader))
        return True

    def aura(self, canvas, spot, i, x, y, t, strength):
        """Behind letter `i` of a sun or night word: its burst of light as it is sung (the sun's also burns)."""
        age = t - _sung_at(spot, i)
        fade = (1.0 - _smooth((t - spot.end) / TAIL_S)) * strength
        if spot.recipe == "sky" or age < 0.0 or fade <= 0.01 or not spot.text[i].strip():  # the sky's sun is one per word: `_sky`
            return
        em = spot.font.getSize()
        cx, cy = x + spot.letters[i][1] / 2, y - 0.36 * em
        born = _smooth(age / 0.08)
        flash = born * math.exp(-max(0.0, age - 0.08) / 0.32)  # one burst per letter, never a strobe
        if spot.recipe == "sun":
            warm = _smooth((age - 0.15) / 1.2)
            tone = lambda rgb: tuple(int(v) for v in lerp_rgb(WHITE, rgb, round(warm * 12) / 12))  # noqa: E731  (steps keep the sprite cache small)
            self.glint.glow(canvas, cx, cy, em * 0.92, tone((255, 186, 30)), (0.42 + 0.45 * flash) * fade * born)
            self.glint.glow(canvas, cx, cy, em * 0.46, tone((255, 226, 110)), (0.45 + 0.5 * flash) * fade * born)
            self.glint.draw(canvas, cx, cy, em * 0.62, tone((255, 232, 150)), 0.7 * flash * fade)
            self.ignite(canvas, spot, i, x, y, t, 0.9 * strength)  # thinner than a fire word's, so the letter stays clear
        else:
            self.glint.glow(canvas, cx, cy, em * 0.72, (96, 134, 240), 0.34 * fade * born)
            self.glint.glow(canvas, cx, cy, em * 0.62, WHITE, 0.75 * flash * fade)
            self.glint.draw(canvas, cx, cy, em * 0.58, WHITE, 0.85 * flash * fade)

    def _sky(self, canvas, spot, t, age, rgb, fade):
        """One sun behind the word, rising as its letters are sung."""
        since = t - _sung_at(spot, 0)
        fade *= _smooth(since / 0.5)
        if fade <= 0.01:
            return
        em = spot.font.getSize()
        rise = _smooth(since / max(0.8, spot.end - spot.begin))
        cx, cy = (spot.left + spot.right) / 2, -em * (0.08 + 0.62 * rise)
        breathe = 1.0 + 0.04 * math.sin(2.2 * since)
        self.glint.glow(canvas, cx, cy, em * 1.55 * breathe, (255, 96, 120), 0.42 * fade)
        self.glint.glow(canvas, cx, cy, em * 0.95 * breathe, (255, 160, 60), 0.80 * fade)
        self.glint.glow(canvas, cx, cy, em * 0.50, (255, 222, 140), 0.95 * fade)
        self.glint.glow(canvas, cx, cy, em * 0.26, (255, 248, 224), fade)
        self.glint.spike(canvas, cx, cy, em * 1.6, em * 0.014, 0.0, (255, 214, 160), 0.26 * fade)

    def _sun(self, canvas, spot, t, age, rgb, fade):
        self._glitter(canvas, spot, t, fade)

    def _night(self, canvas, spot, t, age, rgb, fade):
        """Faint blue-white specks around each sung letter, each blinking in and out slowly."""
        em = spot.font.getSize()
        for i, ((x, w), ch) in enumerate(zip(spot.letters, spot.text)):
            if not ch.strip():
                continue
            for k in range(6):
                born = _sung_at(spot, i) + 0.7 * hash01(spot.seed, 2100 + k, i)
                life = 0.9 + 0.9 * hash01(spot.seed, 2130 + k, i)
                if t < born:
                    continue
                cycle = int((t - born) // life)
                if born + cycle * life >= spot.end:
                    continue
                f = (t - born) / life - cycle
                h = lambda salt: hash01(spot.seed, salt + 7 * k + 131 * cycle, i)  # noqa: E731
                gx = x + w * (-0.25 + 1.5 * h(2200))
                gy = -em * (1.15 - 1.4 * h(2300)) - 0.06 * em * f
                a = math.sin(math.pi * f) ** 2 * 0.40 * fade
                color = TWINKLES[k % len(TWINKLES)]
                r = em * (0.007 + 0.009 * h(2400))
                self.glint.glow(canvas, gx, gy, r * 3.2, color, a)
                if k == 0:
                    self.glint.draw(canvas, gx, gy, r * 5.0, color, a * 0.8)

    # ---- cloud: each sung syllable's letters deform into cloud; sad ones flash inside, happy ones turn yellow and catch the sun ----
    def morph(self, canvas, spot, i, x, y, color, alpha, t, strength, tint=True):
        """Draw letter `i` deformed, in place of its glyph (`color` and `alpha` are the glyph's). False before its syllable is sung.
        `tint` off keeps the letter's color (a light background would swallow a pale cloud)."""
        if i >= len(spot.text) or not spot.text[i].strip() or strength <= 0.0:
            return False
        timed = len(spot.ends) >= len(spot.letters)
        group = [k for k in range(min(len(spot.text), len(spot.letters)))
                 if spot.text[k].strip() and (not timed or spot.ends[k] == spot.ends[i])]
        onset = spot.windows[group[0]][0] if spot.windows else spot.begin
        if t <= onset:
            return False
        fields = [(spot.letters[k][0] - spot.letters[i][0], cloudform.glyph_field(spot.font, spot.text[k])) for k in group]
        fields = [(dx, entry[1]) for dx, entry in fields if entry is not None]
        if not fields:
            return False
        em = spot.font.getSize()
        box = (min(dx + b.left() * em for dx, b in fields), min(b.top() for _, b in fields) * em,
               max(dx + b.right() * em for dx, b in fields), max(b.bottom() for _, b in fields) * em)
        crown, foot = PUFFS[cloud_mood(spot.valence)]
        canvas.save()
        canvas.translate(x, y)
        drawn = cloudform.draw_letter(
            canvas, spot.font, spot.text[i], box=box, ink=color, crown=crown, foot=foot, bolt=BOLT, alpha=alpha, t=t, age=t - onset,
            sung=min(1.6, max(0.4, (spot.ends[i] if timed else spot.end) - onset)), most=cloudform.MOST * strength,
            tint=1.0 if tint else 0.0, flash=0.8 * self._flash(spot, i, t)[0], phase=float(group[0]))
        canvas.restore()
        return drawn

    def _flash(self, spot, i, t):
        """(light on letter `i`, strike level, struck letter) of a sad cloud; only what is already fluffed can flash."""
        if cloud_mood(spot.valence) != "storm" or t - (spot.windows[i][0] if spot.windows else spot.begin) < 0.35:
            return 0.0, 0.0, -1
        level, number = strike(spot, t - spot.begin)
        struck = int(hash01(spot.seed, 1760, number) * len(spot.text))
        return level * max(0.0, 1.0 - abs(i - struck) / 2.0), level, struck

    def weather(self, canvas, spot, i, x, y, t, strength):
        """On top of letter `i`: the lightning of a sad cloud, the sun catching a happy one."""
        if spot.recipe != "cloud" or i >= len(spot.text) or not spot.text[i].strip():
            return
        entry = cloudform.glyph_field(spot.font, spot.text[i])
        if entry is None:
            return
        em, bounds = spot.font.getSize(), entry[1]
        middle, top, foot = x + (bounds.left() + bounds.right()) * em / 2, y + bounds.top() * em, y + bounds.bottom() * em
        age = t - (spot.windows[i][0] if spot.windows else spot.begin)
        if cloud_mood(spot.valence) == "sun" and age > 0.0 and (i == 0 or hash01(spot.seed, 1780, i) < 0.35):
            twinkle = 0.55 + 0.45 * math.sin(2.6 * age + 2.0 * i)
            self.glint.draw(canvas, middle, top - 0.06 * em, em * (0.1 + 0.12 * twinkle), (255, 236, 170),
                            strength * twinkle * _smooth(age / 0.8))
        _, level, struck = self._flash(spot, i, t)
        level *= strength
        if i != struck or level <= 0.03:
            return
        zig = [(middle + em * (0.09 * (-1) ** k + 0.1 * (hash01(spot.seed, 1770 + k) - 0.5)),
                top - 0.12 * em + (foot - top + 0.16 * em) * k / 5) for k in range(6)]
        for width, color, a in ((0.1, BOLT, 0.55), (0.035, (255, 255, 255), 1.0)):
            self._stroke.setStrokeWidth(max(1.0, width * em))
            self._stroke.setColor(_argb(color, a * level))
            for p0, p1 in zip(zig, zig[1:]):
                canvas.drawLine(*p0, *p1, self._stroke)

    # ---- purge: each letter sheds its dark ink while it purifies. `rgb` is the shed ink, spot.colors[1] the light ------------------
    def _shed(self, spot, t, per_letter, life):
        """Seeded particles born across each letter's purify window: (x0, letter width, age 0..1, hash) per live one."""
        for i, ((x, w), (onset, span)) in enumerate(zip(spot.letters, spot.windows)):
            if not spot.text[i].strip():
                continue
            for k in range(per_letter):
                h = lambda salt: hash01(spot.seed, salt, i, k)  # noqa: E731
                u = (t - onset - span * (k + h(1100)) / per_letter) / (life * (0.7 + 0.6 * h(1101)))
                if 0.0 < u < 1.0:
                    yield x, w, u, h

    def _flake(self, canvas, x, y, r, turn, rgb, a, h):
        path = self._path
        path.rewind()
        for j in range(4):
            angle = turn + j * math.pi / 2
            radius = r * (0.45 + 0.75 * h(1110 + j))
            (path.lineTo if j else path.moveTo)(x + radius * math.cos(angle), y + radius * math.sin(angle))
        path.close()
        self._fill.setColor(_argb(rgb, a))
        canvas.drawPath(path, self._fill)

    def _ash(self, canvas, spot, t, age, rgb, fade):
        size, height = spot.size, spot.bottom - spot.top
        for x0, w, u, h in self._shed(spot, t, 7, 0.9):
            x = x0 + w * h(1102) + (h(1103) - 0.5) * 0.5 * size * u + 0.05 * size * math.sin(7 * u + 6 * h(1104))
            y = spot.top + height * 0.7 * h(1105) - 0.55 * size * u ** 0.8
            a = _smooth(u / 0.1) * (1.0 - _smooth((u - 0.4) / 0.6)) * fade
            r = size * (0.022 + 0.025 * h(1106)) * (1.0 - 0.4 * u)
            turn = 6 * h(1107) + 5 * u
            self._glow(canvas, x, y, r * 3.5, (255, 140, 50), a * (1.0 - _smooth(u / 0.5)))  # hot rim that cools
            self._flake(canvas, x, y, r, turn, rgb, a, h)

    def _wash(self, canvas, spot, t, age, rgb, fade):
        size = spot.size
        for x0, w, u, h in self._shed(spot, t, 3, 0.85):
            x = x0 + w * (0.15 + 0.7 * h(1102))
            head = spot.bottom - 0.15 * size + size * (0.35 + 0.35 * h(1103)) * u ** 1.3
            tail = head - size * (0.12 + 0.2 * h(1104)) * _smooth(u / 0.4)
            a = _smooth(u / 0.12) * (1.0 - _smooth((u - 0.45) / 0.55)) * fade
            r = size * (0.012 + 0.012 * h(1105))
            if head - tail > 1.0:
                shader = skia.GradientShader.MakeLinear([(x, tail), (x, head)], [_argb(rgb, 0.0), _argb(rgb, 0.8 * a)])
                canvas.drawRoundRect(skia.Rect.MakeLTRB(x - r, tail, x + r, head), r, r, skia.Paint(AntiAlias=True, Shader=shader))
            self._fill.setColor(_argb(rgb, 0.8 * a))
            canvas.drawCircle(x, head, r * 1.4, self._fill)

    def _dust(self, canvas, spot, t, age, rgb, fade):
        size, height, light = spot.size, spot.bottom - spot.top, spot.colors[1]
        for x0, w, u, h in self._shed(spot, t, 6, 1.0):
            x = x0 + w * h(1102) + (h(1103) - 0.5) * 0.3 * size * u
            y = spot.top + height * h(1104) - 0.5 * size * u
            a = _smooth(u / 0.12) * (1.0 - _smooth((u - 0.55) / 0.45)) * fade
            lit = _smooth((u - 0.15) / 0.4)  # the speck ignites on its way up
            r = size * (0.012 + 0.014 * h(1105))
            self._glow(canvas, x, y, r * 5, light, a * lit * 0.7)
            self._fill.setColor(_argb(tuple(round(c + (d - c) * lit) for c, d in zip(rgb, light)), a))
            canvas.drawCircle(x, y, r, self._fill)

    def _wind(self, canvas, spot, t, age, rgb, fade):
        size, height = spot.size, spot.bottom - spot.top
        for x0, w, u, h in self._shed(spot, t, 6, 1.0):
            x = x0 + w * h(1102) + (0.35 + 0.6 * h(1103)) * size * u ** 1.4
            y = spot.top + height * h(1104) + 0.07 * size * math.sin(6 * u + 6 * h(1105)) - 0.15 * size * u
            a = _smooth(u / 0.12) * (1.0 - _smooth((u - 0.4) / 0.6)) * fade
            self._flake(canvas, x, y, size * (0.018 + 0.02 * h(1106)) * (1.0 - 0.5 * u), 6 * h(1107) + 7 * u, rgb, a, h)
