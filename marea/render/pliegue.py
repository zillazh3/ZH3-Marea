"""Pliegue: lyrics printed on paper strips that unfold like origami.

Same host contract as ChromaRenderer: `draw(canvas, t_s)` paints a whole frame as a pure function of song seconds, so preview,
seek and export match. Each row of a line is one strip, hinged into 2..4 panels along vertical creases that fall between words
(or between letters), so no glyph is ever cut. A panel is a plane rotated around the y axis; its projection is a 3x3 perspective
matrix, which lets skia draw the type as vectors: sharp at any fold angle and export size.

Ink arrives as a wave: each letter takes its color as the sung front reaches it and rides a small kick, so there is no hard
wipe. A word that means breaking tears out of its strip and flies away when it ends (marea.render.pliegue_tear).

Responsibilities: Pliegue owns the stage (layout, panels, folds, light). WordFX says *what* a word means (category, color, hero);
Oleaje says *how* its letters move. Inside a panel they compose as: fold transform, letter motion in panel space, semantic color
and effect, glow.
"""
from bisect import bisect_right
from dataclasses import dataclass, field
import math
import unicodedata

import skia

from marea.engine.curves import smoothstep
from marea.hooks.analyze import load_weights, normalize, repetition_maps
from marea.kinetic.sim import Glyph, LineSim
from marea.model.chroma import ALBUM_FALLBACK
from marea.render import kerning, paper
from marea.render import pliegue_fx as fx_paper
from marea.render.chroma import CRACK, CRACK_STRAIN, readable_ink
from marea.render.pliegue_backdrop import Facets, Wave
from marea.render.pliegue_tear import Tear, TearPainter
from marea.render.text import FONTS, Fonts
from marea.wordfx._math import lerp_rgb
from marea.wordfx.composer import seed_for
from marea.wordfx.contrast import contrast
from marea.wordfx.kinetic_bridge import host_group, pick_hero, sample
from marea.wordfx.matcher import word_groups

LEAD_S = 0.55  # a strip starts opening this long before its first word, so it is flat when the word is sung
MIN_LEAD_S = 0.20
HOLD_S = 0.30  # a finished line stays flat this long (unless the next one needs the stage)
MIN_READ_S = 0.45  # the last word of a line stays at least this long after its onset
EXIT_S = 0.40
PAST_S = 4.0  # a past line stays, folded and far, at most this long
PEEK_S = 4.0  # the next line peeks as a closed fold at most this long before opening
ROW_STAGGER_S, PANEL_STAGGER_S = 0.07, 0.035
SPRING_W, SPRING_Z = 15.0, 0.58  # rad/s and damping of the unfold: about 10% overshoot, settled in under 0.45 s
ANTICIPATION_S = 0.12
HELD_S = 0.8  # a word sung at least this long stretches its fold open over the note
PAPER_WHITE = (250, 246, 238)
TRACK_EM = -0.012  # large type reads better a touch tighter
STRIP_EM, BASELINE_EM, PITCH_EM, PAD_EM = 1.36, 0.36, 1.46, 0.30
MAX_ROWS = 4
FLUTTER_RAD, SWAY_DEG, BOB_EM = 0.026, 0.35, 0.014  # the paper never quite stops, but stays easy to read
GRAIN_FPS = 12  # stop-motion cadence of the film grain
CONNECTORS = {"que", "con", "por", "los", "las", "una", "del", "mis", "tus", "sus", "the", "and"}  # should not end a row
DEFAULT_INTENSITY = 0.65  # the slider value that plays effects at their authored strength
WAVE_S, WAVE_MIN_S = 1.0, 0.55
BASELINE_KIN_EM = -0.36  # y of a letter's anchor in the Oleaje simulation, in em from the baseline
KIN_CALM_S, KIN_REACH_EM, KIN_TILT_DEG = 0.45, 0.3, 20.0
# the ink wave: a letter takes color over FEATHER_S around the moment the sung front reaches it, and rides a kick of KICK_S
FEATHER_S, KICK_S, KICK_LEAD_S, WAVE_TAIL_S = 0.14, 0.11, 0.07, 0.75
PUSH_IN, PUNCH = 0.022, 0.018  # camera: slow push along the line, a small hit on the hero's onset


def _unit(v):
    return max(0.0, min(1.0, v))


def _spring(u):
    """Closed-form underdamped step response: 0 before, 1 at rest, with a small dip first (anticipation) and a settle."""
    if u < 0.0:
        return -0.05 * math.sin(math.pi * (u + ANTICIPATION_S) / ANTICIPATION_S) if u > -ANTICIPATION_S else 0.0
    damped = SPRING_W * math.sqrt(1.0 - SPRING_Z * SPRING_Z)
    return 1.0 - math.exp(-SPRING_Z * SPRING_W * u) * (math.cos(damped * u) + SPRING_Z * SPRING_W / damped * math.sin(damped * u))


def chorus_lines(lyrics, manual=None) -> frozenset:
    """Line indices of the chorus: the manual choice, else every line that repeats as part of a block (the hook detector's rule)."""
    if manual is not None:
        return frozenset(i for i in manual if 0 <= i < len(lyrics.lines))
    block, _ = repetition_maps([normalize(line.text) for line in lyrics.lines], load_weights()["similarity"])
    return frozenset(i for i, repeats in enumerate(block) if repeats)


@dataclass(slots=True)
class _Shape:
    glyphs: list
    xs: list  # pen position of each glyph, from the start of the run
    ink: list  # (left, right) of each visible glyph, None for spaces
    advances: list
    width: float


@dataclass(slots=True, eq=False)
class _Word:
    text: str
    begin: float
    end: float
    syllables: tuple = ()  # (characters, begin_s, end_s)
    index: int = 0
    approx: bool = False
    behavior: str | None = None  # paper translation of the WordFX category
    color: tuple | None = None  # semantic color, already readable on the paper
    kin: object = None  # Oleaje assignment (KineticWord)
    score: float = 0.0
    hero: bool = False
    crack: float = 0.0  # how hard the word breaks (0 = it does not)
    # filled by the layout
    row: int = 0
    x0: float = 0.0  # ink extent inside the strip
    x1: float = 0.0
    anchors: tuple = ()  # (time, x) of the progressive fill
    pieces: list = field(default_factory=list)  # (panel index, _Piece)
    group: object = None  # hosted Oleaje simulation
    reach_at: dict = field(default_factory=dict)  # letter index -> time the sung front reaches it


@dataclass(slots=True)
class _Piece:
    """The letters of one word that fall on one panel."""
    word: _Word
    blob: object
    letters: list  # (index in word, center x in panel coords, single-glyph blob)


@dataclass(slots=True)
class _Panel:
    x: float  # left edge inside the flat strip
    width: float
    pieces: list
    face: skia.Path
    sheet: object  # paint with the paper surface, offset so no two panels repeat the same fibers
    crease: skia.Path | None


@dataclass(slots=True)
class _Strip:
    panels: list
    width: float
    cy: float
    creases: tuple  # x of every crease in the flat strip
    ink: tuple  # (left, right) of every visible glyph in the flat strip
    first_sign: float


@dataclass(slots=True)
class _State:
    """One word at one instant."""
    u: float  # seconds since its onset
    pleat: float
    stretch: float
    amp: float
    pose: tuple
    view: object
    kin_amp: float


@dataclass(slots=True, eq=False)
class _Card:
    words: list
    line: int
    begin: float
    end: float
    last_onset: float
    kind: str = "lead"  # lead / backing
    enter: float = 0.0
    out: float = 0.0
    chorus: bool = False
    size: float = 0.0
    height: float = 0.0
    strips: list | None = None
    torn: object = None  # the _Word that tears out of this line, if any
    tear: object = None  # its Tear, built with the layout


class PliegueRenderer:
    def __init__(self, lyrics, size, options, wordfx=None):
        self.w, self.h = map(int, size)
        self.options = options
        self.wordfx = wordfx
        portrait = self.h > self.w * 1.15
        # The right edge in portrait reserves the social action rail.
        self.left = self.w * (0.07 if portrait else 0.08)
        self.right = self.w * (0.85 if portrait else 0.92)
        self.top = self.h * (0.17 if portrait else 0.11)
        self.bottom = self.h * (0.75 if portrait else 0.89)
        self.cx, self.cy = (self.left + self.right) / 2, (self.top + self.bottom) / 2
        self.depth = 1.7 * min(self.w, self.h)  # distance of the eye: smaller = stronger perspective
        self.folds = max(2, min(4, int(options.folds)))
        self.speed = max(0.4, min(2.5, options.fold_speed))
        self.strength = _unit(options.intensity) / DEFAULT_INTENSITY
        self.closed = 0.0 if options.reduced else math.radians(58.0 + 28.0 * _unit(options.intensity))
        light = math.radians(max(-80.0, min(80.0, options.light_deg)))
        lx, ly, lz = math.sin(light) * 0.8, -0.45, 0.65
        norm = math.sqrt(lx * lx + ly * ly + lz * lz)
        self.light = (lx / norm, ly / norm, lz / norm)

        self.fonts = Fonts()
        self.kerning = kerning.load(str(FONTS / "InterTight-Bold.ttf"))

        base = next((c for c in options.palette if max(c) - min(c) >= 24), ALBUM_FALLBACK)
        self.paper = lerp_rgb(base, PAPER_WHITE, 0.86)
        ink = lerp_rgb(base, (0, 0, 0), 0.82)
        self.ink = ink if contrast(ink, self.paper) >= 7.0 else readable_ink(self.paper, (22, 20, 18))
        # words still to be sung are lighter, but never below the readable minimum
        self.pending = next((rgb for f in (0.45, 0.36, 0.28, 0.18)
                             if contrast(rgb := lerp_rgb(self.ink, self.paper, f), self.paper) >= 4.5), self.ink)
        self.accent = self._readable(base)
        self.background = lerp_rgb(base, (0, 0, 0), 0.74)
        glow = lerp_rgb(base, (0, 0, 0), 0.40)
        self._glow = skia.Paint(Shader=skia.GradientShader.MakeRadial(
            (self.cx, self.cy), max(self.w, self.h) * 0.62, [skia.ColorSetARGB(150, *glow), skia.ColorSetARGB(0, *glow)]))

        self._matrix = skia.Matrix()
        self._face = skia.Paint(AntiAlias=True, Color=skia.ColorSetRGB(*self.paper))
        self._edge = skia.Paint(AntiAlias=True, Color=skia.ColorSetRGB(*lerp_rgb(self.paper, self.ink, 0.22)))
        self._ink = skia.Paint(AntiAlias=True)
        self._soft_ink = skia.Paint(AntiAlias=True)  # lift shadow and hero glow: the word again, blurred
        self._shade = skia.Paint(AntiAlias=True)
        self._crease = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style)
        self._valley = skia.Paint(Shader=skia.GradientShader.MakeLinear(  # unit gradient, placed with the canvas transform
            [(0, 0), (1, 0)], [skia.ColorSetARGB(255, 0, 0, 0), skia.ColorSetARGB(0, 0, 0, 0)]))
        self._unit_rect = skia.Rect.MakeWH(1, 1)
        self._shadow = skia.Paint(AntiAlias=True)
        self._rect = skia.Rect.MakeEmpty()
        self._bounds = skia.Rect.MakeEmpty()
        self._fx = fx_paper.PaperFx()
        self._tears = TearPainter(self.paper, self.ink, self._face, self._fx.blur)
        self._confetti = tuple(options.palette[:3]) or (base,)
        texture = _unit(options.texture)
        self.texture = texture
        scale = min(self.w, self.h) / 1080  # same grain on the preview proxy and the export
        self._sheet = paper.sheet(self.light) if texture > 0 else None
        self._sheet_scale = scale
        self._backdrop = self._film = self._facets = None
        if not options.transparent:
            colors = (base,) + tuple(options.palette[1:3])
            self._facets = Facets((self.w, self.h), colors, self.light, options.reduced)
            if texture > 0:
                self._backdrop = paper.tile_paint(self._sheet, 2.6 * scale, alpha=0.34 * texture)
                self._film = paper.tile_paint(paper.film(), max(1.0, 2.0 * scale), alpha=0.55 * texture)  # same size in preview and export
        self._wave = Wave((self.w, self.h), self.paper, base,
                          paper.tile_paint(self._sheet, scale, alpha=texture) if self._sheet is not None else None)
        self._layer = skia.Paint()
        self._states = {}

        self.chorus = chorus_lines(lyrics, options.chorus_lines)
        self.cards, self.backing = self._cards(lyrics)
        self.sweeps = self._timing()
        self._enters = [card.enter for card in self.cards]
        self._sweep_starts = [a for a, _ in self.sweeps]

    # ---------------- cards and timing ----------------
    def _readable(self, rgb):
        """`rgb` darkened toward black until it reads on the paper."""
        for step in range(11):
            candidate = lerp_rgb(rgb, (0, 0, 0), step / 10)
            if contrast(candidate, self.paper) >= 4.5:
                return candidate
        return self.ink

    def _word(self, group, line_index, index, approx, background):
        parts = [unicodedata.normalize("NFC", s.text) for s in group]
        text = "".join(parts).strip()
        parts[0] = parts[0].lstrip()
        parts[-1] = parts[-1].rstrip()
        begin = min(s.begin for s in group) / 1000
        end = max(max(s.begin, s.end) for s in group) / 1000
        word = _Word(text, begin, max(end, begin + 0.04),
                     tuple((len(part), s.begin / 1000, max(s.begin, s.end) / 1000) for part, s in zip(parts, group)), index, approx)
        if self.wordfx is None:
            return word
        # semantic matches only: the plan's ambient tint on unmatched words would break "unknown words stay neutral"
        fx = (self.wordfx.bg_words if background else self.wordfx.words).get((line_index, index))
        if fx is not None and self.options.semantic_on:
            word.score = fx.match.score
            word.behavior = fx_paper.behavior_of(fx.match.categories)
            word.color = self._readable(fx.params.color_from)
        if self.options.semantic_on and not background and not approx and not self.options.reduced:
            # Chroma's rule: words whose meaning is fragile, and long notes sung with strain, break
            crack = max((CRACK.get(raw.split(".")[0], 0.0) for raw in fx.match.categories), default=0.0) if fx else 0.0
            if word.end - word.begin >= 0.5 and self.wordfx.strain_at((word.begin + word.end) / 2) >= CRACK_STRAIN:
                crack = max(crack, 0.6)
            word.crack = crack
        if self.options.oleaje_on and not background and not self.options.reduced:
            word.kin = self.wordfx.kinetic.get((line_index, index))
        return word

    def _cards(self, lyrics):
        leads, backing = [], []
        for li, line in enumerate(lyrics.lines):
            groups = word_groups(line.syllables)
            words = [self._word(g, li, wi, line.approx, False) for wi, g in enumerate(groups) if "".join(s.text for s in g).strip()]
            if words:
                begin = line.start / 1000
                card = _Card(words, li, begin, max(begin + 0.04, line.end / 1000), begin if line.approx else words[-1].begin,
                             chorus=li in self.chorus)
                candidates = [(w.score, w.end - w.begin, len(w.text), i) for i, w in enumerate(words) if w.behavior or w.kin]
                hero = pick_hero(candidates)  # at most one word per line moves strongly
                breaking = [(w.crack, w.end - w.begin, i) for i, w in enumerate(words) if w.crack > 0]
                if breaking:  # the word that breaks is the line's hero, and only that one breaks
                    hero = max(breaking)[-1]
                    card.torn = words[hero]
                if hero >= 0:
                    words[hero].hero = True
                leads.append(card)
            offset = len(groups)
            for bg in line.bg:
                groups_bg = word_groups(bg.syllables)
                words = [self._word(g, li, offset + wi, False, True) for wi, g in enumerate(groups_bg)
                         if "".join(s.text for s in g).strip()]
                offset += len(groups_bg)
                if words:
                    begin, end = bg.start / 1000, max(bg.start + 40, bg.end) / 1000
                    backing.append(_Card(words, li, begin, end, words[-1].begin, "backing", begin - 0.25, end + 0.25))
        leads.sort(key=lambda card: card.begin)
        backing.sort(key=lambda card: card.begin)
        return leads, backing

    def _timing(self):
        """When each lead card opens and leaves; returns the (start, end) of every chorus wave."""
        sweeps, previous = [], None
        for card, following in zip(self.cards, self.cards[1:] + [None]):
            card.enter = card.begin - LEAD_S / self.speed
            if previous is not None:
                # let the previous line get out of the way first
                card.enter = min(max(card.enter, previous.out + 0.3 * EXIT_S), card.begin - MIN_LEAD_S)
                if self.options.chorus_wave and not self.options.reduced and card.chorus and not previous.chorus:
                    end = card.begin - 0.08
                    start = min(max(end - WAVE_S, previous.last_onset + 0.3), end - WAVE_MIN_S)
                    sweeps.append((start, end))
                    card.enter = start + 0.55 * (end - start)  # refolds behind the wave
                    previous.out = min(previous.out, start + 0.5 * (end - start))
            card.out = card.end + HOLD_S
            if following is not None:
                card.out = max(card.last_onset + MIN_READ_S, min(card.out, following.begin - LEAD_S / self.speed))
            previous = card
        return sweeps

    # ---------------- layout (once per line) ----------------
    def _shape(self, text, size):
        font = self.fonts.font(size)
        glyphs = list(font.textToGlyphs(text))
        advances, bounds = font.getWidths(glyphs), font.getBounds(glyphs)
        xs, ink, x = [], [], 0.0
        for i, glyph in enumerate(glyphs):
            if i:
                x += (self.kerning.pair(glyphs[i - 1], glyph) + TRACK_EM) * size
            xs.append(x)
            box = bounds[i]
            ink.append((x + box.left(), x + box.right()) if box.width() > 0 else None)
            x += advances[i]
        return _Shape(glyphs, xs, ink, list(advances), x)

    def _break(self, words, size, avail):
        """Index ranges of rows with the least ragged widths: the fewest rows that fit, no lone word, no trailing "de"/"y"/"a"."""
        n = len(words)
        widths = [[0.0] * (n + 1) for _ in range(n)]
        for i in range(n):
            for j in range(i + 1, n + 1):
                widths[i][j] = self._shape(" ".join(words[i:j]), size).width if j == i + 1 or widths[i][j - 1] <= avail else math.inf
        for rows in range(1, min(MAX_ROWS, n) + 1):
            best = {(n, 0): (0.0, ())}
            for left in range(1, rows + 1):
                for i in range(n):
                    options = []
                    for j in range(i + 1, n + 1):
                        tail = best.get((j, left - 1))
                        if tail is None or widths[i][j] > avail:
                            continue
                        cost = (avail - widths[i][j]) ** 2
                        if rows > 1 and j - i == 1 and n > 2:
                            cost += 0.6 * avail * avail
                        if j < n:
                            tail_word = words[j - 1].strip("¿¡\"'(").lower()
                            if len(tail_word) <= 2 or tail_word in CONNECTORS:
                                cost += 0.5 * avail * avail
                        options.append((cost + tail[0], ((i, j),) + tail[1]))
                    if options:
                        best[(i, left)] = min(options)
            if (0, rows) in best:
                return list(best[(0, rows)][1])
        return None

    def _creases(self, shape, size, pad, panels):
        """x (in strip coordinates) of `panels - 1` creases, each in a gap between glyphs: word gaps first."""
        width = shape.width + 2 * pad
        boxes = [(i, (a + pad, b + pad)) for i, box in enumerate(shape.ink) if box is not None for a, b in (box,)]
        gaps = [(pad / 2, pad, False), (width - pad / 2, pad, False)]  # (x, clearance, between words)
        for (i, (_, right)), (j, (left, _)) in zip(boxes, boxes[1:]):
            gaps.append(((right + left) / 2, left - right, j > i + 1))
        chosen, step = [], width / panels
        for k in range(1, panels):
            target = k * step
            free = [g for g in gaps if all(abs(g[0] - c) > 0.5 * size for c in chosen)]
            if not free:
                break
            words = [g for g in free if g[2] and abs(g[0] - target) <= 0.4 * step]
            clear = [g for g in free if g[1] > 0]
            pool = words or clear or free
            chosen.append(min(pool, key=lambda g: abs(g[0] - target))[0])
        return tuple(sorted(chosen))

    def _fit(self, card):
        """(rows as index ranges, font size)."""
        texts = [w.text for w in card.words]
        safe_w, safe_h = (self.right - self.left) * 0.94, self.bottom - self.top
        base = size = min(self.w, self.h) * (0.075 if card.kind == "backing" else 0.125)
        fitted = None
        for _ in range(32):
            avail = safe_w - 2 * PAD_EM * size
            rows = self._break(texts, size, avail)
            if rows is not None and len(rows) * PITCH_EM * size <= safe_h:
                fitted = fitted or (rows, size)
                # Shrink a little further (never below 3/4) rather than leave a word alone on its row.
                if len(texts) < 3 or len(rows) == 1 or all(j - i > 1 for i, j in rows):
                    return rows, size
                if size < 0.75 * base:
                    break
            size *= 0.92
        return fitted or ([(0, len(texts))], size)

    def _layout(self, card):
        rows, size = self._fit(card)
        card.size, pad = size, PAD_EM * size
        card.height = len(rows) * PITCH_EM * size
        half = STRIP_EM * size / 2
        center = self.cy
        if card.kind == "backing":  # a small strip under the line it answers
            lead = next((c for c in self.cards if c.line == card.line and c.kind == "lead"), None)
            lead_height = 0.0
            if lead is not None:
                self._ready(lead)
                lead_height = lead.height
            center = min(self.bottom - card.height / 2 + 0.6 * size, self.cy + lead_height / 2 + card.height / 2 + 0.35 * size)
        top = center - (len(rows) - 1) * PITCH_EM * size / 2
        seed = sum(map(ord, "".join(w.text for w in card.words)))
        card.strips = []
        for r, (first, last) in enumerate(rows):
            words = card.words[first:last]
            shape = self._shape(" ".join(w.text for w in words), size)
            width = shape.width + 2 * pad
            visible = sum(box is not None for box in shape.ink)
            creases = self._creases(shape, size, pad, max(2, min(self.folds, (visible + 1) // 2)))
            spans, start = [], 0
            for word in words:
                spans.append((start, start + len(word.text)))
                self._place(word, r, shape, start, pad)
                start += len(word.text) + 1
            panels = []
            upper, lower, side = (paper.Deckle(seed + 31 * r + k, 0.022 * size) for k in range(3))
            for p, (a, b) in enumerate(zip((0.0,) + creases, creases + (width,))):
                pieces = []
                for word, (c0, c1) in zip(words, spans):
                    inside = [i for i in range(c0, min(c1, len(shape.glyphs)))
                              if shape.ink[i] is not None and a <= (shape.ink[i][0] + shape.ink[i][1]) / 2 + pad < b]
                    if not inside:
                        continue
                    letters = [(sum(shape.ink[k] is not None for k in range(c0, i)),
                                shape.xs[i] + shape.advances[i] / 2 + pad - a, self._blob(shape, [i], pad - a, size)) for i in inside]
                    piece = _Piece(word, self._blob(shape, inside, pad - a, size), letters)
                    pieces.append(piece)
                    word.pieces.append((p, piece))
                sheet = None
                if self._sheet is not None:
                    sheet = paper.tile_paint(self._sheet, self._sheet_scale, -a - 149.0 * r, -211.0 * r, self.texture)
                panels.append(_Panel(a, b - a, pieces, self._face_path(a, b, width, half, size, upper, lower, side), sheet,
                                     self._crease_path(half, size, side, a) if a > 0 else None))
            ink = tuple((a + pad, b + pad) for box in shape.ink if box is not None for a, b in (box,))
            card.strips.append(_Strip(panels, width, top + r * PITCH_EM * size, creases, ink, 1.0 if r % 2 == 0 else -1.0))
            for word, (c0, c1) in zip(words, spans):
                word.reach_at = {k: self._reached(word, panels[p].x + center)
                                 for p, piece in word.pieces for k, center, _ in piece.letters}
                if word is card.torn:
                    card.tear = self._tear(word, r, shape, c0, c1, pad, width, half, size, seed)
        self._simulate(card, size)

    @staticmethod
    def _reached(word, x):
        """When the sung front gets to strip position `x` (the inverse of the fill anchors)."""
        if not word.anchors:
            return word.begin
        for (t0, x0), (t1, x1) in zip(word.anchors, word.anchors[1:]):
            if x <= x1:
                return t0 if x1 <= x0 else t0 + (t1 - t0) * _unit((x - x0) / (x1 - x0))
        return word.anchors[-1][0]

    def _tear(self, word, row, shape, c0, c1, pad, width, half, size, seed):
        """Tear lines in the spaces around the word, plus up to two cuts between its letters."""
        before = [box[1] for box in shape.ink[:c0] if box is not None]
        after = [box[0] for box in shape.ink[c1:] if box is not None]
        left = (before[-1] + pad + word.x0) / 2 if before else max(0.35 * pad, word.x0 - 0.5 * pad)
        right = (after[0] + pad + word.x1) / 2 if after else min(width - 0.35 * pad, word.x1 + 0.5 * pad)
        boxes = [box for box in shape.ink[c0:c1] if box is not None]
        gaps = [((a[1] + b[0]) / 2 + pad, b[0] - a[1]) for a, b in zip(boxes, boxes[1:]) if b[0] - a[1] > 0.5]
        inner = []
        for share in ((0.34, 0.68) if len(boxes) >= 6 else (0.5,) if len(boxes) >= 3 else ()):
            target = word.x0 + (word.x1 - word.x0) * share
            free = [g for g in gaps if g not in inner]
            if free:
                inner.append(min(free, key=lambda g: abs(g[0] - target)))
        return Tear(word, row, left, right, sorted(inner), half, size, seed_for("pliegue-tear", word.text, seed % 1000))

    def _ready(self, card):
        if card.strips is None:
            self._layout(card)
        return card

    def _place(self, word, row, shape, start, pad):
        """Where the word sits in its strip, and the (time, x) anchors of its progressive fill."""
        word.row, word.pieces = row, []
        boxes = [shape.ink[i] for i in range(start, min(start + len(word.text), len(shape.ink))) if shape.ink[i] is not None]
        word.x0 = pad + (boxes[0][0] if boxes else shape.xs[start])
        word.x1 = pad + (boxes[-1][1] if boxes else shape.xs[start])
        anchors, at = [], start
        for count, begin, end in word.syllables:
            inside = [shape.ink[i] for i in range(at, min(at + count, len(shape.ink))) if shape.ink[i] is not None]
            if inside:
                anchors += [(begin, pad + inside[0][0]), (end, pad + inside[-1][1])]
            at += count
        word.anchors = tuple(anchors)

    def _simulate(self, card, size):
        """One hosted Oleaje simulation per distinct assignment of the line; letters are anchored where the layout put them."""
        sets = {}
        for word in card.words:
            if word.kin is not None and not word.approx:
                sets.setdefault(word.kin, []).append(word)
        for kin, words in sets.items():
            glyphs, spans, slices = [], [], {}
            for word in words:
                first = len(glyphs)
                panels = card.strips[word.row].panels
                letters = sorted((k, panels[p].x + center) for p, piece in word.pieces for k, center, _ in piece.letters)
                for k, x in letters:
                    glyphs.append(Glyph(word.text[min(k, len(word.text) - 1)], x / size,
                                        word.row * PITCH_EM + BASELINE_KIN_EM, 0.55, word.index, k))
                spans.append((word.index, word.begin, word.end))
                slices[word.index] = (first, len(glyphs))
            reach = max(card.strips[w.row].width for w in words) / size + 3.0
            sim = LineSim(glyphs, spans, kin.params, kin.line_seed, (-3.0, -3.0, reach, len(card.strips) * PITCH_EM + 3.0),
                          line_start_s=card.begin, line_end_s=card.end, origin_s=card.begin - 0.15, lead_s=0.1, tail_s=0.8,
                          gate=kin.on_start)
            group = host_group(sim, slices)
            for word in words:
                word.group = group

    def _blob(self, shape, indices, offset, size):
        builder = skia.TextBlobBuilder()
        builder.allocRunPosH(self.fonts.font(size), [shape.glyphs[i] for i in indices],
                             [shape.xs[i] + offset for i in indices], BASELINE_EM * size)
        return builder.make()

    def _face_path(self, a, b, width, half, size, upper, lower, side):
        """Panel outline in its own coordinates: handmade top and bottom edges, torn-looking strip ends."""
        steps = max(2, int((b - a) / (0.07 * size)))
        xs = [a + (b - a) * k / steps for k in range(steps + 1)]
        overlap = 0.6 if b < width else 0.0  # a hairline of overlap hides the seam between two antialiased faces
        top = [(x - a + (overlap if x == b else 0.0), -half + upper(x, size)) for x in xs]
        bottom = [(x - a + (overlap if x == b else 0.0), half + lower(x, size)) for x in reversed(xs)]
        heights = [half * (k / 4 - 1) for k in range(1, 8)]
        right = [(b - a + side(y + 40 * size, size), y) for y in heights] if b >= width else []
        left = [(side(y + 9 * size, size), y) for y in reversed(heights)] if a <= 0 else []
        path = skia.Path()
        path.addPoly([skia.Point(*p) for p in top + right + bottom + left], True)
        return path

    def _crease_path(self, half, size, deckle, a):
        path = skia.Path()
        points = [(0.45 * deckle(a * 3 + k * 0.11 * size, size), -half + 2 * half * k / 12) for k in range(13)]
        path.addPoly([skia.Point(*p) for p in points], False)
        return path

    # ---------------- time ----------------
    def foreground_at(self, t_s):
        """Watermark ink: it sits on the background, not on the paper."""
        return readable_ink(self.background)

    def sweep_progress(self, t):
        """0..1 while a chorus wave crosses the frame, else None."""
        i = bisect_right(self._sweep_starts, t) - 1
        if i >= 0:
            start, end = self.sweeps[i]
            if t < end:
                return (t - start) / (end - start)
        return None

    def damping(self, card, t):
        """What is left of the semantic and Oleaje motion: damped by the wave and, gently, along the chorus. Color is never damped."""
        progress = self.sweep_progress(t)
        if progress is not None:
            return 1.0 - 0.7 * math.sin(math.pi * progress)
        return 0.5 if card.chorus and self.options.chorus_wave else 1.0

    def _state(self, card, word, t):
        """Everything about one word at `t`, computed once per frame."""
        found = self._states.get(word)
        if found is not None:
            return found
        plain = word.approx or self.options.reduced
        u = t - word.begin
        release = smoothstep(_unit((t - word.end) / 0.3))
        held = not plain and word.end - word.begin >= HELD_S
        progress = _unit(u / (word.end - word.begin))
        pleat = smoothstep(_unit(u / 0.14)) * (1.0 - progress) if held and u > 0 else 0.0
        stretch = 1.0 + (0.055 * progress * (1.0 - release) if held and u > 0 else 0.0)
        amp = self.strength * (1.0 if word.hero else fx_paper.SUBTLE) * self.damping(card, t)
        pose = (0.0, 0.0, 0.0, 1.0, 1.0)
        if word.behavior and not plain:
            pose = fx_paper.word_pose(word.behavior, u, amp, card.size)
        view = None
        if word.group is not None:
            view = sample(word.group, t).get(word.index)
        # readable guarantee: an Oleaje motion calms shortly after the onset and is at rest right after the word
        kin_amp = amp * (1.0 - 0.75 * smoothstep(_unit((u - KIN_CALM_S) / 0.35))) * (1.0 - smoothstep(_unit((t - word.end) / 0.3)))
        found = self._states[word] = _State(u, pleat, stretch, amp, pose, view, kin_amp)
        return found

    def ink_at(self, word, k, t):
        """Color of letter `k` of `word`: pending until the front reaches it, then sung, then settled."""
        done = word.color or self.ink
        if word.approx:
            return done
        at = word.reach_at.get(k, word.begin)
        arrived = smoothstep(_unit((t - at) / FEATHER_S + 0.5))
        if arrived <= 0.0:
            return self.pending
        sung = word.color or self.accent
        if t > word.end:
            sung = lerp_rgb(sung, done, smoothstep(_unit((t - word.end) / 0.35)))
        return lerp_rgb(self.pending, sung, arrived) if arrived < 1.0 else sung

    def kick(self, word, k, t):
        """0..1: how far letter `k` is into the little jump it gives as the front passes."""
        if word.approx or self.options.reduced:
            return 0.0
        v = (t - word.reach_at.get(k, word.begin) + KICK_LEAD_S) / KICK_S
        return v * math.exp(1.0 - v) if 0.0 < v < 7.0 else 0.0

    def camera(self, t, current):
        """Zoom of the lyric layer: continuous across lines (the leaving one eases back while the next pushes in)."""
        if self.options.reduced:
            return 1.0
        zoom = 0.0
        for card in self.cards[max(0, current - 1):current + 1]:
            push = smoothstep(_unit((t - card.enter) / max(0.6, min(card.out, card.end + HOLD_S) - card.enter)))
            zoom += PUSH_IN * push * (1.0 - smoothstep(_unit((t - card.out) / 0.6)))
            hero = next((w for w in card.words if w.hero), None)
            if hero is not None and t > hero.begin:
                v = (t - hero.begin) / 0.12
                zoom += PUNCH * v * math.exp(1.0 - v)
        return 1.0 + min(0.045, zoom * self.strength)

    def pose(self, index, t):
        """(dy, scale, alpha, extra fold) of lead card `index` at `t`, or None while it is not on stage."""
        card = self.cards[index]
        previous = self.cards[index - 1] if index else None
        following = self.cards[index + 1] if index + 1 < len(self.cards) else None
        if t < card.out:
            appear = card.enter - PEEK_S
            if previous is not None:
                appear = max(appear, previous.enter + 0.45)
            if t < appear and t < card.enter:
                return None
            peeked = card.enter - appear > 0.15
            below = 0.0
            if peeked:
                self._ready(card)
                ahead = self._ready(previous).height if previous is not None else 0.0
                below = ahead / 2 + card.height / 4 + 0.15 * card.size
                if self.cy + below + card.height / 4 > self.h * 0.92:
                    peeked, below = False, 0.0  # no room under the current line: it simply opens when its turn comes
            if t < card.enter:
                return (below, 0.5, 0.55 * smoothstep(_unit((t - appear) / 0.3)), 0.0) if peeked else None
            if peeked:  # it travels from its waiting place to the stage while it opens
                k = smoothstep(_unit((t - card.enter) / 0.32))
                return below * (1.0 - k), 0.5 + 0.5 * k, 0.55 + 0.45 * k, 0.0
            return 0.0, 1.0, smoothstep(_unit((t - card.enter) / 0.14)), 0.0
        k = smoothstep(_unit((t - card.out) / EXIT_S))
        self._ready(card)
        if following is not None:
            self._ready(following)
            slot = self.cy - following.height / 2 - 0.2 * card.size - card.height * 0.3
            if slot - card.height * 0.3 >= self.h * 0.03:  # fold away and recede above the current line
                gone = min(following.out, card.out + PAST_S)
                alpha = (1.0 - 0.7 * k) * (1.0 - smoothstep(_unit((t - gone) / EXIT_S)))
                return ((slot - self.cy) * k, 1.0 - 0.4 * k, alpha, 0.5 * k) if alpha > 0.003 else None
        alpha = (1.0 - k) ** 2
        if alpha <= 0.003:
            return None
        return -k * (card.height * 0.75 + 1.5 * card.size), 1.0 - 0.22 * k, alpha, 0.55 * k

    # ---------------- drawing ----------------
    def draw(self, canvas, t_s):
        t = round(float(t_s), 9)
        self._states.clear()
        if self.options.transparent:
            canvas.clear(skia.ColorTRANSPARENT)
        else:
            canvas.clear(skia.ColorSetRGB(*self.background))
            self._facets.draw(canvas, t)
            canvas.drawPaint(self._glow)
            if self._backdrop is not None:
                canvas.drawPaint(self._backdrop)
        current = bisect_right(self._enters, t) - 1
        stage = []
        for index in range(max(0, current - 2), min(len(self.cards), current + 2)):
            pose = self.pose(index, t)
            if pose is not None:
                waiting = t < self.cards[index].enter
                stage.append((1 if waiting else 2 if index == current else 0, index, pose))
        zoom = self.camera(t, current)
        canvas.save()
        canvas.translate(self.cx, self.cy)
        canvas.scale(zoom, zoom)
        canvas.translate(-self.cx, -self.cy)
        self._draw_particles(canvas, t, current, False)  # sparks, confetti, drops: from behind the paper, never over type
        for _, index, pose in sorted(stage):  # past lines, then the waiting one, then the current line on top
            self._draw_card(canvas, self._ready(self.cards[index]), t, *pose)
        for card in self.backing:
            if card.enter <= t < card.out:
                alpha = smoothstep(_unit((t - card.enter) / 0.15)) * (1.0 - smoothstep(_unit((t - card.out + 0.2) / 0.2)))
                self._draw_card(canvas, self._ready(card), t, 0.0, 1.0, alpha, 0.0)
        self._draw_flights(canvas, t, current)
        canvas.restore()
        progress = self.sweep_progress(t)
        if progress is not None:
            self._wave.draw(canvas, progress)
        if self._film is not None:
            step = 0 if self.options.reduced else int(t * GRAIN_FPS)
            canvas.save()
            canvas.translate((step * 97) % paper.FILM, (step * 151) % paper.FILM)
            canvas.drawPaint(self._film)
            canvas.restore()

    def _anchor(self, index, row, t):
        """Screen position of strip (x = 0, baseline center) of card `index` at `t`, and its scale; None when it is off stage."""
        pose = self.pose(index, t)
        if pose is None:
            return None
        card = self._ready(self.cards[index])
        strip = card.strips[row]
        dy, scale = pose[0], pose[1]
        return self.cx - scale * strip.width / 2, self.cy + dy + scale * (strip.cy - self.cy), scale

    def _draw_particles(self, canvas, t, current, front):
        """A hero word's particles, drawn behind the lines; `front` draws the one that really leaves, the origami bird."""
        if self.options.reduced:
            return
        for index in range(max(0, current - 3), min(len(self.cards), current + 1)):
            card = self.cards[index]
            hero = next((w for w in card.words if w.hero), None)
            if hero is None or not hero.behavior or hero.approx or (hero.behavior == "bird") != front:
                continue
            if not 0.0 < t - hero.begin < fx_paper.PARTICLE_S:
                continue
            self._ready(card)
            anchor = self._anchor(index, hero.row, min(t, hero.begin + 0.3))
            if anchor is not None:
                x, y, scale = anchor
                state = self._state(card, hero, t)
                self._fx.particles(canvas, hero.behavior, x + scale * hero.x0, x + scale * hero.x1, y, card.size * scale,
                                   state.u, state.amp, seed_for("pliegue-fx", hero.text, card.line), self._confetti)

    def _draw_flights(self, canvas, t, current):
        """What leaves its strip above the lines: the bird and torn pieces."""
        if self.options.reduced:
            return
        self._draw_particles(canvas, t, current, True)
        for index in range(max(0, current - 3), min(len(self.cards), current + 1)):
            card = self.cards[index]
            if card.torn is None or not card.torn.begin <= t < card.torn.end + 2.0:
                continue
            tear = self._ready(card).tear
            if tear is None or not tear.flying(t):
                continue
            # the pieces keep flying from where the strip was when they let go, whatever the line does afterwards
            anchor = self._anchor(index, tear.row, tear.time)
            if anchor is None:
                continue
            x, y, scale = anchor
            panels = card.strips[tear.row].panels
            letters = [(panels[p].x, piece.blob) for p, piece in tear.word.pieces]
            canvas.save()
            canvas.translate(x, y)
            canvas.scale(scale, scale)
            self._tears.pieces(canvas, tear, t, min(1.25, self.strength) * self.damping(card, tear.time), 0.0, 0.0, letters,
                               tear.word.color or self.ink, panels[0].sheet)
            canvas.restore()

    def _draw_card(self, canvas, card, t, dy, scale, alpha, extra_fold):
        if alpha <= 0.003:
            return
        canvas.save()
        if dy or scale != 1.0:
            canvas.translate(self.cx, self.cy + dy)
            canvas.scale(scale, scale)
            canvas.translate(-self.cx, -self.cy)
        if alpha < 0.997:
            self._layer.setAlphaf(alpha)
            margin = 1.6 * card.size  # bounded layer: a whole-frame one would cost far more
            self._bounds.setLTRB(-0.1 * self.w, card.strips[0].cy - margin, 1.1 * self.w, card.strips[-1].cy + margin)
            canvas.saveLayer(self._bounds, self._layer)
        for r, strip in enumerate(card.strips):
            canvas.save()
            if not self.options.reduced:  # the strip hangs in the air: a slow sway and bob
                canvas.translate(0.0, BOB_EM * card.size * math.sin(1.7 * t + 1.9 * r))
                canvas.rotate(SWAY_DEG * math.sin(1.15 * t + 2.3 * r), self.cx, strip.cy)
                sag = sum(fx_paper.droop_level(self._state(card, w, t).u, self._state(card, w, t).amp)
                          for w in card.words if w.row == r and w.behavior == "droop")
                if sag:  # sad paper hangs lower and leans
                    canvas.translate(0.0, 0.09 * card.size * sag)
                    canvas.rotate(1.8 * sag, self.cx, strip.cy)
            self._draw_strip(canvas, card, strip, r, t, extra_fold)
            canvas.restore()
        if alpha < 0.997:
            canvas.restore()
        canvas.restore()

    def fold_angles(self, card, row, count, t, extra_fold=0.0):
        """Signed rotation (radians) of each panel of one strip at `t`."""
        strip = card.strips[row]
        added = [0.0] * count
        if not self.options.reduced:
            for word in card.words:
                if word.row != row or word.approx:
                    continue
                state = self._state(card, word, t)
                own = {panel for panel, _ in word.pieces if panel < count}
                if state.pleat:  # a held note: its panels start pleated and stretch open over the note
                    for panel in own:
                        added[panel] += 0.24 * state.pleat
                if word.behavior == "hug":
                    close = fx_paper.hug_fold(state.u, state.amp)
                    for panel in {n for p in own for n in (p - 1, p + 1)} - own:
                        if 0 <= panel < count:
                            added[panel] += close
        angles = []
        for i in range(count):
            u = (t - card.enter) * self.speed - row * ROW_STAGGER_S - i * PANEL_STAGGER_S
            theta = self.closed * (1.0 - _spring(u)) + self.closed * extra_fold + added[i]
            if not self.options.reduced:
                theta += FLUTTER_RAD * math.sin(2.3 * t + 2.1 * i + 1.3 * row)
                if card.chorus and self.options.chorus_wave:  # along the chorus the folds keep a travelling wave
                    theta += 0.085 * self.strength * math.sin(5.2 * t - 1.3 * i - 0.8 * row)
            angles.append(theta * strip.first_sign * (1.0 if i % 2 == 0 else -1.0))
        return angles

    def _draw_strip(self, canvas, card, strip, row, t, extra_fold):
        angles = self.fold_angles(card, row, len(strip.panels), t, extra_fold)
        # Accordion chain in the x/z plane: each panel starts where the previous one ends.
        xs, zs = [0.0], [0.0]
        for panel, angle in zip(strip.panels, angles):
            xs.append(xs[-1] + panel.width * math.cos(angle))
            zs.append(zs[-1] + panel.width * math.sin(angle))
        shift_x, shift_z = -xs[-1] / 2, -sum(zs) / len(zs)
        self._draw_shadow(canvas, card, strip, xs[-1], max(zs) - min(zs))
        order = sorted(range(len(strip.panels)), key=lambda i: zs[i] + zs[i + 1])  # far panels first
        for i in order:
            self._draw_panel(canvas, card, strip, i, angles, xs[i] + shift_x, zs[i] + shift_z, t)

    def _draw_shadow(self, canvas, card, strip, span, relief):
        size = card.size
        half = STRIP_EM * size / 2
        offset = 0.12 * size + 0.12 * relief
        self._shadow.setMaskFilter(self._fx.blur(0.11 * size))
        self._shadow.setColor(skia.ColorSetARGB(105, 0, 0, 0))
        x = self.cx - span / 2 - self.light[0] * offset
        self._rect.setLTRB(x, strip.cy - half * 0.8 + offset, x + span, strip.cy + half + offset)
        canvas.drawRect(self._rect, self._shadow)

    def _draw_panel(self, canvas, card, strip, i, angles, px, pz, t):
        panel, angle = strip.panels[i], angles[i]
        cos, sin = math.cos(angle), math.sin(angle)
        k = 1.0 - pz / self.depth
        persp = -sin / self.depth
        self._matrix.setAll(cos + self.cx * persp, 0.0, px + self.cx * k,
                            strip.cy * persp, 1.0, strip.cy * k,
                            persp, 0.0, k)
        size = card.size
        half = STRIP_EM * size / 2
        canvas.save()
        canvas.concat(self._matrix)
        tear = card.tear if card.tear is not None and card.strips[card.tear.row] is strip else None
        if tear is not None and tear.torn(t):  # the word is gone: nothing of this panel is drawn inside the hole
            canvas.save()
            canvas.translate(-panel.x, 0.0)
            canvas.clipPath(tear.hole, skia.ClipOp.kDifference, True)
            canvas.translate(panel.x, 0.0)
        canvas.save()
        canvas.translate(0.0, max(1.5, 0.022 * size))
        canvas.drawPath(panel.face, self._edge)
        canvas.restore()
        canvas.drawPath(panel.face, self._face)
        effects = [(p.word, self._state(card, p.word, t)) for p in panel.pieces
                   if p.word.behavior and not self.options.reduced and not p.word.approx and t >= p.word.begin]
        if effects:
            canvas.save()
            canvas.clipPath(panel.face, True)
            for word, state in effects:
                self._rect.setLTRB(word.x0 - panel.x, -0.45 * size, word.x1 - panel.x, 0.5 * size)
                self._fx.under_text(canvas, word.behavior, panel.width, half, size, self._rect, state.u, state.amp)
            canvas.restore()
        for piece in panel.pieces:
            self._draw_piece(canvas, card, panel, piece, t)
        if effects:
            canvas.save()
            canvas.clipPath(panel.face, True)
            for word, state in effects:
                self._fx.over_text(canvas, word.behavior, panel.width, half, size, state.u, state.amp)
            canvas.restore()
        if panel.sheet is not None:  # over the type too: the ink sits in the paper, not on top of it
            canvas.drawPath(panel.face, panel.sheet)

        # Lambert against the single light, relative to a flat sheet (so flat paper keeps its true color).
        lit = -sin * self.light[0] + cos * self.light[2] - self.light[2]
        if abs(lit) > 0.004:
            self._shade.setColor(skia.ColorSetARGB(round(min(0.46, -lit * 0.62) * 255), 18, 10, 6) if lit < 0
                                 else skia.ColorSetARGB(round(min(0.22, lit * 0.55) * 255), 255, 250, 240))
            canvas.drawPath(panel.face, self._shade)
        bend = min(1.0, abs(sin) * 1.4)
        for side, other in ((0, i - 1), (1, i + 1)):
            if not 0 <= other < len(strip.panels):
                continue
            x = 0.0 if side == 0 else panel.width
            # A soft shadow always lies along the fold (paper keeps its memory); it deepens where the panels close.
            valley = (angles[other] - angle) * (1 if side else -1) > 0.01
            canvas.save()
            canvas.translate(x, -half)
            canvas.scale((1 if side == 0 else -1) * min(panel.width, 0.55 * size), 2 * half)
            self._valley.setAlphaf(0.045 + (0.30 * bend if valley else 0.0))
            canvas.drawRect(self._unit_rect, self._valley)
            canvas.restore()
        if panel.crease is not None:  # an uneven highlight and its shadow, like a real fold
            self._crease.setStrokeWidth(max(1.0, 0.014 * size))
            self._crease.setColor(skia.ColorSetARGB(round(120 + 120 * bend), 255, 253, 248))
            canvas.translate(0.7, 0.0)
            canvas.drawPath(panel.crease, self._crease)
            self._crease.setColor(skia.ColorSetARGB(round(55 + 50 * bend), 52, 38, 24))
            canvas.translate(-1.6, 0.0)
            canvas.drawPath(panel.crease, self._crease)
            canvas.translate(0.9, 0.0)
        if tear is not None:
            if tear.torn(t):
                canvas.restore()  # the hole clip
            canvas.save()
            canvas.clipPath(panel.face, True)
            canvas.translate(-panel.x, 0.0)
            if tear.torn(t):
                self._tears.hole_edges(canvas, tear)
            else:
                self._tears.slits(canvas, tear, t)
            canvas.restore()
        canvas.restore()

    def _draw_piece(self, canvas, card, panel, piece, t):
        word = piece.word
        state = self._state(card, word, t)
        size = card.size
        dx, dy, degrees, sx, sy = state.pose
        center = (word.x0 + word.x1) / 2 - panel.x
        baseline = BASELINE_EM * size
        singing = not word.approx and word.begin - FEATHER_S <= t < word.end + WAVE_TAIL_S
        if singing and not self.options.reduced and t < word.end + 0.25:  # a patch of light travels with the ink front
            front = word.x0
            for k, c, _ in piece.letters:
                if word.reach_at.get(k, word.begin) <= t:
                    front = max(front, panel.x + c)
            if t >= word.begin:
                glow = 1.0 - smoothstep(_unit((t - word.end) / 0.25))
                self._rect.setLTRB(front - panel.x - 0.4 * size, -0.4 * size, front - panel.x + 0.4 * size, 0.46 * size)
                self._fx.halo(canvas, self._rect, (255, 255, 255), 0.42 * glow, 0.2 * size)
        canvas.save()
        canvas.translate(center + dx, baseline + dy)
        if degrees:
            canvas.rotate(degrees)
        canvas.scale(sx * state.stretch, sy)
        canvas.translate(-center, -baseline)

        e = fx_paper.envelope(state.u) * state.amp
        if word.hero and word.color is not None and e > 0.02:  # glow belongs to the line's hero only
            self._soft_ink.setMaskFilter(self._fx.blur(0.11 * size))
            self._soft_ink.setColor(skia.ColorSetARGB(min(255, round(120 * e)), *lerp_rgb(word.color, (255, 255, 255), 0.55)))
            canvas.drawTextBlob(piece.blob, 0, 0, self._soft_ink)

        moves = self._letter_poses(card, piece, t)
        if moves is None and not singing:  # at rest and one color: the whole run in one call
            self._ink.setColor(skia.ColorSetRGB(*self.ink_at(word, piece.letters[0][0], t)))
            canvas.drawTextBlob(piece.blob, 0, 0, self._ink)
        else:
            self._letters(canvas, card, piece, moves, baseline, t)
        canvas.restore()

    def _letter_poses(self, card, piece, t):
        """(dx, dy, degrees, scale_x, scale_y, alpha) per letter of the piece, or None while every letter is on its anchor."""
        word = piece.word
        state = self._state(card, word, t)
        size = card.size
        plain = word.approx or self.options.reduced
        paper_motion = word.behavior in fx_paper.GLYPH_LEVEL and not plain and 0.0 < state.u < fx_paper.SETTLE_S + 0.3
        view, kin_amp = state.view, state.kin_amp
        kinetic = view is not None and kin_amp > 0.0
        kicks = [self.kick(word, k, t) for k, _, _ in piece.letters]
        waving = any(v > 0.002 for v in kicks)
        if not paper_motion and not kinetic and not waving:
            return None
        seed = seed_for("pliegue", word.text, word.index) if paper_motion else 0
        limit = KIN_REACH_EM * size  # never far from its place in the word
        ride = min(1.2, self.strength) * self.damping(card, t)
        poses = []
        for (k, _, _), kick in zip(piece.letters, kicks):
            dx = dy = degrees = 0.0
            sx = sy = alpha = 1.0
            if kinetic and k < len(view.dx):
                # a soft ceiling instead of a hard clamp: the motion eases into its limit
                dx = limit * math.tanh(view.dx[k] * kin_amp * size / limit)
                dy = limit * math.tanh(view.dy[k] * kin_amp * size / limit)
                degrees = KIN_TILT_DEG * math.tanh(math.degrees(view.rot[k]) * kin_amp / KIN_TILT_DEG)
                sx, sy = 1.0 + (view.sx[k] - 1.0) * kin_amp, 1.0 + (view.sy[k] - 1.0) * kin_amp
                alpha = _unit(1.0 - (1.0 - view.alpha[k]) * min(1.0, kin_amp))
            if paper_motion:
                px, py, turn = fx_paper.glyph_pose(word.behavior, state.u, state.amp, size, k, seed)
                dx, dy, degrees = dx + px, dy + py, degrees + turn
            if kick > 0.002:  # the wave: up, a touch taller, leaning into the direction of travel
                lift = kick * ride
                dy -= 0.13 * size * lift
                degrees -= 5.0 * lift * (1.0 - kick)
                sx *= 1.0 + 0.05 * lift
                sy *= 1.0 + 0.11 * lift
            poses.append((dx, dy, degrees, sx, sy, alpha))
        return poses

    def _smear(self, card, piece, k, t):
        """(dx, dy) back along a letter's path a moment ago, for a short motion trail; None when it is barely moving."""
        word = piece.word
        state = self._state(card, word, t)
        size = card.size
        dx = dy = 0.0
        view = state.view
        if view is not None and state.kin_amp > 0.0 and k < len(view.vx):
            dx, dy = -view.vx[k] * 0.035 * size * state.kin_amp, -view.vy[k] * 0.035 * size * state.kin_amp
        if word.behavior in fx_paper.GLYPH_LEVEL and word.behavior != "crumple" and 0.0 < state.u < fx_paper.SETTLE_S:
            seed = seed_for("pliegue", word.text, word.index)
            now = fx_paper.glyph_pose(word.behavior, state.u, state.amp, size, k, seed)
            then = fx_paper.glyph_pose(word.behavior, state.u - 0.05, state.amp, size, k, seed)
            dx, dy = dx + then[0] - now[0], dy + then[1] - now[1]
        if dx * dx + dy * dy < (0.025 * size) ** 2:
            return None
        far = 0.3 * size
        return max(-far, min(far, dx)), max(-far, min(far, dy))

    def _letters(self, canvas, card, piece, poses, baseline, t):
        word = piece.word
        size = card.size
        trails = word.hero and not self.options.reduced
        for i, (k, center, blob) in enumerate(piece.letters):
            dx, dy, degrees, sx, sy, alpha = poses[i] if poses else (0.0, 0.0, 0.0, 1.0, 1.0, 1.0)
            color = self.ink_at(word, k, t)
            self._ink.setColor(skia.ColorSetRGB(*color))
            if trails and poses:
                back = self._smear(card, piece, k, t)
                if back is not None:
                    for share, strength in ((1.0, 0.14), (0.55, 0.26)):
                        self._ink.setAlphaf(alpha * strength)
                        canvas.drawTextBlob(blob, dx + back[0] * share, dy + back[1] * share, self._ink)
            kick = self.kick(word, k, t)
            if kick > 0.2:  # the letter that jumps leaves its shadow on the paper
                self._soft_ink.setMaskFilter(self._fx.blur(0.045 * size))
                self._soft_ink.setColor(skia.ColorSetARGB(round(62 * kick), 20, 12, 6))
                canvas.drawTextBlob(blob, -self.light[0] * 0.05 * size, 0.045 * size * kick, self._soft_ink)
            self._ink.setAlphaf(alpha)
            if dx or dy or degrees or sx != 1.0 or sy != 1.0:
                canvas.save()
                canvas.translate(center + dx, baseline + dy)
                if degrees:
                    canvas.rotate(degrees)
                canvas.scale(sx, sy)
                canvas.translate(-center, -baseline)
                canvas.drawTextBlob(blob, 0, 0, self._ink)
                canvas.restore()
            else:
                canvas.drawTextBlob(blob, 0, 0, self._ink)
