"""Independent, seek-safe Chroma Kinetic lyric compositor.

Geometry and text blobs are prepared once. The frame clock only samples timing,
color and tightly bounded motion; it never changes the lyric model.

Motion combines Oleaje's per-letter engine with a short elastic rebound at each syllable's onset. Long-held syllables
get a travelling accent wave. Every pose is a pure function of the timestamp, so seeking and exporting stay bit-identical.
"""
from bisect import bisect_right
import colorsys
import math
from dataclasses import dataclass, field, replace

import numpy as np
import skia

from marea.engine import motion
from marea.engine.curves import EASE_OUT, smoothstep
from marea.engine.tuning import TUNING
from marea.kinetic.params import KineticParams
from marea.kinetic.sim import Glyph, LineSim
from marea.model.chroma import ALBUM_FALLBACK, WHITE
from marea.render import glitch
from marea.render.intensity import Intensity
from marea.render import cloudform
from marea.render.atmosphere import (Atmosphere, Vhs, auto_seed, detect_mood, heart_loop, heart_style, letter_fire,
                                     resolve_colors)
from marea.render.echo import FADE_OUT_S, Echo
from marea.render.letterfx import BLOOD_WORDS, LETTER_FLAMES, OVER, PAINTED, PURGE, TAIL_S, LetterFx, Spot, TINTS, recipe_for, word_recipe
from marea.render.text import FONTS, Fonts
from marea.wordfx._math import lerp_rgb
from marea.wordfx.anim import LetterState, hash01
from marea.wordfx.composer import seed_for
from marea.wordfx.contrast import contrast, luminance
from marea.wordfx.kinetic_bridge import KinView, host_group, pick_hero, sample
from marea.wordfx.matcher import word_groups
from marea.wordfx.render import (CENTER_Y, _backdrop_dark_factor, _body_split, _draw_kin_extras, _scratch, _split_paths, _word_blobs,
                                 draw_word_fx, letters_for)


_ALIASES = {
    "love": "love", "desire": "love", "tenderness": "love",
    "fire": "fire",
    "sadness": "sadness", "loss": "sadness",
    "celestial": "celestial", "light": "celestial",
    "loneliness": "loneliness", "numbness": "loneliness",
    "time": "time", "memory": "time",
    "anger": "anger", "scream": "anger",
    "freedom": "freedom", "hope": "freedom", "air": "freedom", "cloud": "freedom",
    "water": "water",
}
_BEHAVIORS = {
    "love": "elastic", "fire": "pulse", "sadness": "neutral", "celestial": "float",
    "loneliness": "neutral", "time": "echo", "anger": "impact", "freedom": "wave", "water": "wave",
}
# Words whose meaning is fragile crack open as they are sung (strength 0..1 of the crack).
CRACK = {"broken": 1.0, "anguish": 1.0, "death": 1.0, "scream": 0.9, "fear": 0.75, "anger": 0.7, "sadness": 0.7, "loss": 0.7, "shadow": 0.6}
CRACK_STRAIN = 0.75  # a word sung this strained cracks too, whatever it means
MIN_READ_S = 0.55  # a phrase's last word stays on screen at least this long after its onset (unless the next phrase starts)
OUT_MIN_S, OUT_MAX_S, OUT_MIN_ROOM_S = 0.080, 0.160, 0.050
HOLD_MIN_S = 0.8  # a syllable sung at least this long gets the travelling letter wave
HOLD_CYCLE_S = 1.2  # one pass of the wave
REACH_EM = 0.30  # no letter ever travels farther than this from its anchor (keeps the display face inside its lane)
EXIT_RIPPLE_S = 0.45  # a finished word may keep moving this long (its exit ripple), then settles back to rest
EXIT_SETTLE_S = 0.35
FALL_S = 0.65
PURIFY_LUMA = 0.4  # on a dark background, a bloom word inked darker than this turns white as it is sung
PURIFY_MIN_S = 0.2
BURN_READ_S = 0.6  # a fire or love word lingers this long after its last syllable, when the next phrase leaves room, to be seen burning
DEFAULT_ANIMATION = 0.65  # the slider value that plays the engine at its authored strength
REBOUND = motion.PROFILES["rebote"]
REBOUND_ATTACK_S, REBOUND_STAGGER_S, REBOUND_RATE = 0.03, 0.045, 2.0
REBOUND_WINDOW_S = REBOUND_ATTACK_S + REBOUND_STAGGER_S + (motion.POST * motion.D_MIN + motion.TAIL) / REBOUND_RATE


def _clamp(value):
    return max(0.0, min(1.0, value))


def _reveal_times(parts):
    beats = sorted({part.begin for part in parts if part.text.strip()})
    until_next = {begin: (end - begin) / 1000 for begin, end in zip(beats, beats[1:])}
    return [(part.begin / 1000, min(0.1, max(0, part.end - part.begin) * 0.0004, until_next.get(part.begin, 0.2) * 0.5))
            for part in parts]


def _impact(elapsed, duration):
    if not 0 <= elapsed < duration:
        return 0.0, 0.0
    phase = elapsed / duration
    compression = 1 - smoothstep(phase / 0.34)
    rebound = smoothstep(phase / 0.28) * (1 - smoothstep((phase - 0.28) / 0.72))
    return compression, rebound


def _fit_axis(scale, shift, ink_start, ink_end, slot_start, slot_end):
    # The stable ink also needs room for a font's existing overhang.
    slot_start, slot_end = min(slot_start, ink_start), max(slot_end, ink_end)
    if ink_end > ink_start:
        scale = min(scale, (slot_end - slot_start) / (ink_end - ink_start))
    shift = max(slot_start - ink_start * scale, min(slot_end - ink_end * scale, shift))
    return scale, shift


def readable_ink(background, preferred=WHITE):
    if contrast(preferred, background) >= 4.5:
        return preferred
    return max((WHITE, (0, 0, 0)), key=lambda rgb: contrast(rgb, background))


@dataclass(frozen=True, slots=True)
class _SyllableInk:
    begin: float
    duration: float
    blob: skia.TextBlob
    x: float
    bounds: skia.Rect


@dataclass(slots=True)
class _Word:
    text: str
    begin: float
    end: float
    parts: tuple
    index: int
    fx: object = None
    category: str = ""
    x: float = 0.0
    y: float = 0.0
    width: float = 0.0
    size: float = 0.0
    blob: object = None
    bounds: skia.Rect | None = None
    syllables: tuple[_SyllableInk, ...] = ()
    full_ink_at: float = 0.0
    beats: tuple[float, ...] = ()
    fit_x: tuple = ()
    fit_y: tuple = ()
    recipe: str | None = None
    spot: object = None  # where this featured word's letter effect lives (see marea.render.letterfx)
    purge_recipe: str | None = None  # how this bloom word sheds its dark ink
    purge: object = None  # the `Spot` of that effect, built at layout
    whiten: bool = False  # the letters themselves turn white (dark background, dark ink)
    glyphs: tuple = ()  # per-letter geometry and blobs; the `letter_*` tuples below are aligned with it
    glyph_blobs: tuple = ()
    letter_syl: tuple[int, ...] = ()  # syllable (index into `syllables`) each letter belongs to; empty = no per-letter motion
    letter_hold: tuple = ()  # (begin_s, end_s, index in syllable, syllable letters) for letters of a long-held syllable, else None
    rebound_peaks: tuple[float | None, ...] = ()  # seconds after the syllable's onset, per letter
    syl_spans: tuple = ()  # (syllable, begin_s, end_s)
    group: object = None  # shared kinetic simulation of this word's card
    crack: float = 0.0  # 0 = none; how hard the word breaks open (see `_crack_path`)
    cracks: tuple = ()  # per letter: None or (main polyline, branch polyline | None) in the word's own px
    fragments: bool = False
    departure: "_Departure | None" = None
    pace: float = 1.0  # 1 for a word sung in 0.9 s or more, down to 0.3 for a very fast one: scales how much it moves
    oleaje: bool = False  # an Oleaje assignment drives this word: its motion plays as authored (no reach, pose or pace caps)


@dataclass(slots=True)
class _Card:
    begin: float
    end: float
    words: list
    line: int
    background: bool
    approx: bool
    seed: int
    hero: int = -1
    inverted: bool = False
    sx: float = 1.0
    sy: float = 1.0
    top: float = 0.0
    height: float = 0.0
    out_start: float = 0.0
    out_end: float = 0.0
    out_center: tuple[float, float] = (0.0, 0.0)


@dataclass(slots=True)
class _Departure:
    time: float
    voice: tuple
    pose: tuple
    alpha: float
    inverted: bool
    view: object
    cuts: dict = field(default_factory=dict)


class ChromaRenderer:
    """Draw the complete Chroma frame, leaving watermark ownership to Scene."""

    def __init__(self, lyrics, size, options, wordfx=None):
        self.w, self.h = map(int, size)
        self.options = options
        self._animation = 0.0 if options.reduced else options.animation
        self.wordfx = wordfx
        self.fonts = Fonts()
        anton_file = FONTS / "Anton-Regular.ttf"
        anton = skia.Typeface.MakeFromFile(str(anton_file)) if anton_file.is_file() else None
        if anton is not None:
            self.fonts.bold = self.fonts.regular = anton
        self.portrait = self.h > self.w * 1.15
        self.landscape = self.w > self.h * 1.3
        # The right edge in portrait reserves the social action rail.
        self.left = self.w * (0.075 if self.portrait else 0.065)
        self.right = self.w * (0.83 if self.portrait else 0.935)
        self.top = self.h * (0.16 if self.portrait else 0.10)
        self.bottom = self.h * (0.76 if self.portrait else 0.90)
        self._frame = {}
        self._alpha_scale = 1.0  # glitch passes can dim the active ink
        self._ink = skia.Paint(AntiAlias=True)
        self._carve = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeJoin=skia.Paint.kRound_Join, BlendMode=skia.BlendMode.kClear)
        self._edge = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, BlendMode=skia.BlendMode.kSrcATop)
        self._fall_feather = max(1.0, 0.012 * min(self.w, self.h))
        self._fall_mask = skia.Paint(BlendMode=skia.BlendMode.kDstOut,
                                     MaskFilter=skia.MaskFilter.MakeBlur(skia.BlurStyle.kNormal_BlurStyle, self._fall_feather))
        self._mask = skia.Rect.MakeEmpty()
        colors = options.colors
        self._palettes = (
            (colors.background, readable_ink(colors.background, colors.lyrics)),
            (colors.lyrics, readable_ink(colors.lyrics, colors.background)),
        )
        self._inks = tuple(self._accent(fg, bg) for bg, fg in self._palettes)
        atm = options.atmosphere
        seed = atm.seed or auto_seed(lyrics)
        self._intensity = Intensity.build(wordfx, lyrics)
        self._atmosphere = self._vhs = None
        self._atm_colors = ()
        mood = atm.mood if atm.mood != "auto" else detect_mood(wordfx).top
        self._echo = Echo(self.fonts, (self.w, self.h), mood, atm.echo_amount, seed, options.reduced) if atm.echo else None
        if not options.transparent:  # a background layer: an alpha export has no background to decorate
            if atm.enabled:
                self._atmosphere = Atmosphere(atm, (self.w, self.h), seed, mood, options.reduced, lyrics, self._intensity, heart_style(wordfx))
                self._atm_colors = tuple(resolve_colors(atm, mood, bg, fg) for bg, fg in self._palettes)
            if atm.vhs:
                self._vhs = Vhs(atm.vhs_amount, (self.w, self.h), seed, options.reduced)
        self._seed = seed
        self._letterfx, self._fx_tints, self._fx_params = LetterFx(), {}, {}
        self._light = tuple(self._lighting(accent) for accent in self._inks)
        self._clip = skia.Rect.MakeLTRB(self.left * 0.6, self.top * 0.7,
                                      self.right + self.w * 0.02, self.bottom + self.h * 0.025)
        self.cards = []
        for li, line in enumerate(lyrics.lines):
            self._cards(line.syllables, li, False, line.approx, line.start, line.end)
            bg_offset = len(word_groups(line.syllables))
            for bg in line.bg:
                self._cards(bg.syllables, li, True, False, bg.start, bg.end, bg_offset)
                bg_offset += len(word_groups(bg.syllables))
        self.cards.sort(key=lambda card: (card.begin, card.background, card.line))
        # A phrase can invert only after a cooldown; sampling backwards has no effect.
        next_flip = self.cards[0].begin + 2.0 if self.cards else math.inf
        inversion = False
        for card in self.cards:
            if options.colors.invert and not card.background and card.begin >= next_flip and self._is_peak(card):
                inversion = not inversion
                next_flip = card.begin + 3.5
            card.inverted = inversion
        if self._animation and options.semantic > 0:
            self._prepare_purification()
        # A fast last word must stay readable: its card lingers, but never into the next card of its own lane.
        for background in (False, True):
            lane = [card for card in self.cards if card.background == background]
            for card, following in zip(lane, lane[1:] + [None]):
                if not card.approx:
                    until = card.words[-1].begin + MIN_READ_S
                    if card.hero >= 0 and card.words[card.hero].recipe in LETTER_FLAMES:
                        until = max(until, card.words[card.hero].end + BURN_READ_S)
                    card.end = max(card.end, min(until, following.begin if following else math.inf))
        self._starts = [card.begin for card in self.cards]
        self._leads = [card for card in self.cards if not card.background]
        self._lead_starts = [card.begin for card in self._leads]
        if self._animation:
            self._prepare_departures()
        self._exits = sorted(((word.end, card, i) for card in self._leads for i, word in enumerate(card.words)
                              if word.recipe or word.fragments or word.purge_recipe), key=lambda exit_: exit_[0])
        self._exit_times = [end for end, _, _ in self._exits]
        self._backing = [card for card in self.cards if card.background]
        self._backing_starts = [card.begin for card in self._backing]
        self._prefix_end = []
        end = -math.inf
        for card in self.cards:
            end = max(end, card.end, card.out_end)
            self._prefix_end.append(end)
        self._grain = self._make_grain() if options.texture and not options.transparent else None
        self._glitch_spans = self._resolve_glitch()

    def _prepare_purification(self):
        """Which bloom words purify: dark ink on a dark background turns white; on a light one the ink stays and only sheds."""
        for card in self.cards:
            if card.background or card.approx:
                continue
            bg, fg = self._palettes[card.inverted]
            light = _backdrop_dark_factor(bg) == 0.0
            for i, word in enumerate(card.words):
                if word.fx is None or word.fx.params.glow <= 0 or word.recipe in PAINTED:  # painted letters have their own colors
                    continue
                if light or luminance(self._inks[card.inverted] if i == card.hero else fg) < PURIFY_LUMA:
                    word.purge_recipe = PURGE.get(word.category, "dust")
                    word.whiten = not light and word.crack <= 0  # a cracked word has no bloom to light it up

    def _prepare_departures(self):
        previous_end = -math.inf
        for card, following in zip(self._leads, self._leads[1:] + [None]):
            span = card.end - card.begin
            duration = max(OUT_MIN_S, min(OUT_MAX_S, 0.12 * span))
            next_start = following.begin if following else math.inf
            room = max(0.0, min(duration, next_start - card.end)) if previous_end <= card.end else 0.0
            previous_end = max(previous_end, card.end)
            if all(word.fragments for word in card.words):
                continue
            readable = card.begin + min(0.18, span * 0.5)
            if not card.approx:
                last_ink = max(begin + reveal for word in card.words
                               for part, (begin, reveal) in zip(word.parts, _reveal_times(word.parts)) if part.text.strip())
                readable = max(readable, last_ink)
            end = min(card.end + room, next_start) if room else card.end
            start = max(readable, end - duration)
            if readable <= card.end and end - start >= OUT_MIN_ROOM_S:
                card.out_start, card.out_end = start, end

    def _resolve_glitch(self):
        """The (start_s, end_s, amount) spans where the lyrics glitch: the editor's own ("custom") or the song's loud stretches ("auto")."""
        atm = self.options.atmosphere
        if atm.glitch == "off" or self.options.reduced:
            return ()
        if atm.glitch == "custom":
            return atm.glitch_spans
        return tuple((a, b, atm.glitch_amount * (0.5 + 0.5 * amount)) for a, b, amount in self._intensity.spans())

    def _glitch_amount(self, t):
        """The glitch amount at `t`, or None outside every span."""
        return max((amount for a, b, amount in self._glitch_spans if a <= t < b), default=None)

    def _is_peak(self, card):
        if self.options.reduced or self.options.animation <= 0 or card.end - card.begin < 0.7:
            return False
        midpoint = (card.begin + card.end) * 0.5
        if self.wordfx is not None and (self.wordfx.rms is not None or self.wordfx.strain is not None):
            energy = self.wordfx.rms_at(midpoint)
            if energy >= 0.72 and energy - self.wordfx.rms_at(card.begin - 0.25) >= 0.12:
                return True
            if self.wordfx.strain_at(midpoint) >= 0.72:
                return True
        if card.hero < 0:
            return False
        hero = card.words[card.hero]
        return hero.end - hero.begin >= 0.7 and hero.fx.params.vector[1] >= 0.55

    def _cards(self, syllables, li, background, approx, begin_ms, end_ms, offset=0):
        groups = word_groups(syllables)
        words = []
        for wi, group in enumerate(groups):
            text = "".join(s.text for s in group).strip().upper()
            if not text:
                continue
            fx = self.wordfx.word_fx(li, wi + offset, is_bg=background) if self.wordfx else None
            category = ""
            if fx:
                for raw in fx.match.categories:
                    category = _ALIASES.get(raw.split(".")[0], "")
                    if category:
                        break
            if fx and not category and word_recipe(text):  # night is filed under shadow, which Chroma does not feature
                category = "celestial"
            if fx and not category and text.lower() in BLOOD_WORDS:  # blood is violent: it moves like anger even when the rules miss it
                category = "anger"
            words.append(_Word(text, min(s.begin for s in group) / 1000,
                               max(max(s.begin, s.end) for s in group) / 1000, tuple(group), wi + offset, fx, category))
            words[-1].pace = max(0.3, min(1.0, (words[-1].end - words[-1].begin) / 0.9))
            if self._animation and self.options.semantic > 0 and not background:
                crack = max((CRACK.get(raw.split(".")[0], 0.0) for raw in fx.match.categories), default=0.0) if fx else 0.0
                strained = self.wordfx is not None and words[-1].end - words[-1].begin >= 0.5                     and self.wordfx.strain_at((words[-1].begin + words[-1].end) / 2) >= CRACK_STRAIN
                words[-1].crack = max(crack, 0.6 if strained else 0.0) * min(1.0, self.options.semantic * 1.6)
        # Keep line-only or unusable timing legible for the full line.
        approx = approx or not any(word.end > word.begin for word in words)
        batches = [words] if approx else self._phrases(words, background)
        for batch in batches:
            if not batch:
                continue
            begin = begin_ms / 1000 if approx else max(begin_ms / 1000, min(w.begin for w in batch))
            end = end_ms / 1000 if approx else min(end_ms / 1000, max(w.end for w in batch))
            card = _Card(begin, max(begin + 0.04, end), batch, li, background, approx,
                         seed_for("chroma", " ".join(w.text for w in batch), 0))
            candidates = [(w.fx.match.score, w.end - w.begin, len(w.text), i) for i, w in enumerate(batch) if w.category]
            card.hero = pick_hero(candidates) if self.options.semantic > 0 else -1
            if self._animation and not approx and not background:
                if card.hero >= 0:
                    hero = batch[card.hero]
                    hero.recipe = recipe_for(hero.text, hero.category, hero.fx.match.categories)
                    if hero.recipe in PAINTED:
                        hero.crack = 0.0  # a cracked word would lose its paint
                    if hero.recipe == "cloud":
                        cloudform.warm(self.fonts.font(100.0), hero.text)
                    if hero.recipe in ("fire_heart", "soft_heart"):
                        heart_loop(hero.recipe.split("_")[0], wait=False)  # queued now, so it is ready before the word is sung
                    if hero.recipe in LETTER_FLAMES:
                        for ch in set(hero.text):
                            letter_fire(self.fonts.font(100.0), ch, LETTER_FLAMES[hero.recipe], wait=False)
                for word in batch:
                    assigned = self.wordfx.kinetic.get((li, word.index)) if self.wordfx is not None else None
                    word.oleaje = assigned is not None
                    word.fragments = word.end > word.begin and (
                        word.crack > 0 or (assigned is not None and assigned.params.behavior == "fragment"
                                           and assigned.params.intensity > 0.0))
            self.cards.append(card)

    def _phrases(self, words, background):
        batch = []
        for word in words:
            featured = (not background and self.options.semantic > 0 and word.category
                        and word.end - word.begin >= 0.85 and 2 <= len(word.text) <= 12)
            split = batch and (len(batch) >= 4 or word.begin - batch[-1].end >= 0.27 or featured)
            if split:
                yield batch
                batch = []
            if featured:
                yield [word]
            else:
                batch.append(word)
        if batch:
            yield batch

    def _layout(self, card):
        avail = self.right - self.left
        single = len(card.words) == 1
        if single:
            card.sx, card.sy = (0.90, 1.12) if self.landscape else (0.64, 1.26)
        else:
            card.sx, card.sy = 0.85, 1.06
        avail /= card.sx
        base = min(self.w * 0.76, self.h * 0.84) if single else min(self.w * 0.26, self.h * 0.30)
        lane_top, lane_bottom = self.top, self.bottom
        line_height = 1.04 if single else 1.12
        max_height = (lane_bottom - lane_top) * (0.95 if single else 0.92)
        # Approximate verses may have many words: fit all rows into the same stage.
        size = base
        for _ in range(24):
            space = self.fonts.text(" ", size)[1]
            rows, widths = [[]], [0.0]
            word_widths = [self.fonts.text(word.text, size)[1] for word in card.words]
            for index, (word, width) in enumerate(zip(card.words, word_widths)):
                # Short connectors stay with the following word where space permits.
                limit = avail * (0.88 if self.landscape else 1.0)
                needed = width
                if len(word.text) <= 2 and index + 1 < len(word_widths):
                    pair = width + space + word_widths[index + 1]
                    if pair <= limit:
                        needed = pair
                last_is_connector = bool(rows[-1]) and len(rows[-1][-1][0].text) <= 2
                stack = self.portrait and len(card.words) <= 4 and not last_is_connector
                wrap = bool(rows[-1]) and (widths[-1] + space + needed > limit or stack)
                if wrap:
                    rows.append([])
                    widths.append(0.0)
                x = widths[-1] + (space if rows[-1] else 0.0)
                rows[-1].append((word, x, width))
                widths[-1] = x + width
            # accented capitals rise above the cap height the first row is placed by: leave them room or they leave the frame
            accent = max([0.0] + [-self._ink_bounds(word.text, size).top() / size - 0.9 for word, _, _ in rows[0]])
            extra = max(0.0, accent - 0.14)  # the rest fits in the room caps leave under their baseline
            height = (len(rows) * line_height + extra) * size * card.sy
            if max(widths) <= avail * 0.97 and height <= max_height:
                break
            size *= min(0.90, avail * 0.95 / max(max(widths), 1), max_height / height)
        card.height = (len(rows) * line_height + extra) * size * card.sy
        card.top = (lane_top + lane_bottom - card.height) / 2
        for ri, (row, width) in enumerate(zip(rows, widths)):
            bias = (0.13 if ri % 2 == 0 else 0.87) if self.landscape and not single else 0.5
            x0 = self.left + (avail - width) * bias * card.sx
            baseline = card.top + (ri * line_height + accent + 0.86) * size * card.sy
            for i, (word, x, width) in enumerate(row):
                word.x, word.y, word.width, word.size = x0 + x * card.sx, baseline, width, size
                word.blob = self.fonts.text(word.text, size)[0]
                word.bounds = self._ink_bounds(word.text, size)
                if not card.approx:
                    assigned = self.wordfx is not None and (card.line, word.index) in self.wordfx.kinetic
                    self._prepare_reveal(word, rebound=bool(self._animation and not card.background and not assigned))
                if self._animation and not card.approx:
                    left = word.x - space * card.sx / 2 if i else self.left
                    right = word.x + (width + space / 2) * card.sx if i + 1 < len(row) else self.right
                    row_top = card.top + (ri * line_height + accent) * size * card.sy
                    row_bottom = row_top + line_height * size * card.sy
                    if single:
                        row_top, row_bottom = lane_top, lane_bottom
                    if word.oleaje:  # an assigned word may travel over the whole stage lane, not just its own slot
                        left, right, row_top, row_bottom = self.left, self.right, lane_top, lane_bottom
                    ink = word.bounds
                    cx, cy = word.x + width * card.sx / 2, baseline - size * card.sy * 0.36
                    word.fit_x = ((ink.left() - width / 2) * card.sx, (ink.right() - width / 2) * card.sx,
                                  left - cx, right - cx)
                    word.fit_y = ((ink.top() + size * 0.36) * card.sy, (ink.bottom() + size * 0.36) * card.sy,
                                  row_top - cy, row_bottom - cy)
        if card.hero >= 0 and card.words[card.hero].recipe:
            hero = card.words[card.hero]
            ink = hero.bounds
            step = hero.width / max(1, len(hero.text))
            letters = tuple((lt.x, lt.w) for lt in hero.glyphs) if len(hero.glyphs) == len(hero.text) else \
                tuple((step * k, step) for k in range(len(hero.text)))
            hero.spot = Spot(hero.text, hero.size, self.fonts.font(hero.size), ink.left(), ink.right(), ink.top(), ink.bottom(), letters,
                             hero.begin, hero.end, card.seed + 131 * hero.index, hero.recipe, windows=self._letter_windows(hero),
                             ends=tuple(hero.syl_spans[s][2] for s in hero.letter_syl) if not hero.fragments else (),
                             valence=self.wordfx.feeling(hero.fx.match.line, hero.begin))
        for i, word in enumerate(card.words):
            if word.purge_recipe and word.letter_syl:
                self._prepare_purge(card, word, i == card.hero)
        if card.out_end:
            card.out_center = (
                (min(w.x + card.sx * w.bounds.left() for w in card.words)
                 + max(w.x + card.sx * w.bounds.right() for w in card.words)) / 2,
                (min(w.y + card.sy * w.bounds.top() for w in card.words)
                 + max(w.y + card.sy * w.bounds.bottom() for w in card.words)) / 2,
            )
        self._prepare_kinetics(card)

    def _prepare_purge(self, card, word, hero):
        bg, fg = self._palettes[card.inverted]
        ink = self._inks[card.inverted] if hero else fg
        light = self._word_fx_params(word, ink, bg).glow_color if not word.whiten else WHITE
        bounds = word.bounds
        word.purge = Spot(word.text, word.size, self.fonts.font(word.size), bounds.left(), bounds.right(), bounds.top(), bounds.bottom(),
                          tuple((lt.x, lt.w) for lt in word.glyphs), word.begin, word.end, card.seed + 977 * word.index, word.purge_recipe,
                          windows=self._letter_windows(word), colors=(ink, light))

    @staticmethod
    def _letter_windows(word):
        """Per letter (onset_s, seconds of its syllable): empty for a word without per-letter timing."""
        return tuple((begin, max(PURIFY_MIN_S, end - begin)) for begin, end in (word.syl_spans[s][1:] for s in word.letter_syl))

    def _ink_bounds(self, text, size):
        bounds = skia.Rect.MakeEmpty()
        self.fonts.font(size).measureText(text, bounds=bounds)
        return bounds

    def _prepare_reveal(self, word, *, rebound):
        """Cache separate glyph runs so a mask can never expose a future syllable."""
        texts = [part.text.upper() for part in word.parts]
        texts[0] = texts[0].lstrip()
        texts[-1] = texts[-1].rstrip()
        reveals, x = [], 0.0
        for text, (begin, window) in zip(texts, _reveal_times(word.parts)):
            if not text:
                continue
            blob, advance = self.fonts.text(text, word.size)
            if text.strip():
                duration = window if self._animation else 0.0
                reveals.append(_SyllableInk(begin, duration, blob, x, self._ink_bounds(text, word.size)))
            x += advance
        word.syllables = tuple(reveals)
        word.full_ink_at = max((ink.begin + ink.duration for ink in reveals), default=word.begin)
        word.beats = tuple(sorted({ink.begin for ink in reveals}))
        syl_of, holds, spans, peaks = [], [], [], []
        for part, text in zip(word.parts, texts):
            if not text:
                continue
            if text.strip():
                begin, end = part.begin / 1000, max(part.begin, part.end) / 1000
                spans.append((len(spans), begin, end))
                holds.extend((begin, end, j, len(text)) if end - begin >= HOLD_MIN_S else None for j in range(len(text)))
            else:
                holds.extend([None] * len(text))
            if rebound:
                duration = reveals[len(spans) - 1].duration if text.strip() else 0.0
                stagger = min(REBOUND_STAGGER_S, duration / 2) / max(1, len(text) - 1)
                peaks.extend(REBOUND_ATTACK_S + j * stagger if duration else None for j in range(len(text)))
            syl_of.extend([max(len(spans) - 1, 0)] * len(text))
        if reveals and len(syl_of) == len(word.text):  # anything odd (case mapping, stray spaces) keeps the rigid word
            word.letter_syl, word.letter_hold, word.syl_spans = tuple(syl_of), tuple(holds), tuple(spans)
            word.rebound_peaks = tuple(peaks)
            word.glyphs = tuple(letters_for(self.fonts, word.text, word.size))
            word.glyph_blobs = _word_blobs(self.fonts, word.text, word.size)

    def _kin_params(self, word, card, hero):
        """Oleaje's own assignment (Studio, per song or the category defaults) plays exactly as authored; a word without one gets its
        semantic behavior, otherwise a per-letter elastic pop."""
        assignment = self.wordfx.kinetic.get((card.line, word.index)) if self.wordfx is not None else None
        if assignment is not None:
            return assignment.params.clamped()
        # A fast word settles sooner (rounded so words of similar pace share one simulation).
        settle = max(0.08, round(0.42 * word.pace / 0.02) * 0.02)
        release = max(0.1, round(0.35 * word.pace / 0.02) * 0.02)
        if word.category:
            params, keep = KineticParams(behavior=_BEHAVIORS[word.category], intensity=1.0 if hero else 0.7, response=1.0), 0.12 if hero else 0.0
        else:
            params, keep = KineticParams(behavior="elastic", intensity=0.9, response=1.0), 0.0
        return replace(params, settle_s=settle, release_s=release, active_gain=keep, trails=hero, blur=hero).clamped()

    def _prepare_kinetics(self, card):
        """One Oleaje `LineSim` per distinct parameter set of the card, one simulated word per sung syllable."""
        if not self._animation or card.approx:
            return
        sets = {}
        for i, word in enumerate(card.words):
            if word.letter_syl:
                sets.setdefault(self._kin_params(word, card, i == card.hero), []).append(word)
        for params, words in sets.items():
            glyphs, spans, slices = [], [], {}
            for word in words:
                first, counted = len(glyphs), {}
                for lt, s in zip(word.glyphs, word.letter_syl):
                    glyphs.append(Glyph(lt.ch, (lt.x + lt.w / 2) / word.size, -CENTER_Y, lt.w / word.size,
                                        word.index * 64 + min(s, 63), counted.setdefault(s, 0)))
                    counted[s] += 1
                spans.extend((word.index * 64 + min(s, 63), b, e) for s, b, e in word.syl_spans)
                slices[word.index] = (first, len(glyphs))
            reach = max(w.width / w.size for w in words) + 3.0
            sim = LineSim(glyphs, spans, params, card.seed, (-3.0, -3.0, reach, 3.0), line_start_s=card.begin,
                          line_end_s=card.end, origin_s=card.begin - 0.15, lead_s=0.1, tail_s=0.6)
            group = host_group(sim, slices)
            for word in words:
                word.group = group
        for word in card.words:
            if word.crack > 0 and word.letter_syl:
                word.cracks = tuple(self._crack_path(card, word, i, lt) for i, lt in enumerate(word.glyphs))

    def _make_grain(self):
        rng = np.random.default_rng(1948)
        pixels = np.full((160, 160, 4), 255, dtype=np.uint8)
        pixels[:, :, 3] = rng.integers(0, 10, (160, 160), dtype=np.uint8)
        image = skia.Image.fromarray(pixels, colorType=skia.ColorType.kRGBA_8888_ColorType)
        shader = image.makeShader(skia.TileMode.kRepeat, skia.TileMode.kRepeat)
        return skia.Paint(Shader=shader)

    def _lighting(self, accent):
        shader = skia.GradientShader.MakeRadial(
            (self.w * 0.50, self.h * 0.45), self.h * 0.60,
            [skia.ColorSetRGB(*accent), skia.ColorSetARGB(0, *accent)],
        )
        return skia.Paint(Shader=shader)

    def _active(self, t):
        end = bisect_right(self._starts, t)
        start = bisect_right(self._prefix_end, t, 0, end)
        return [card for card in self.cards[start:end] if card.begin <= t < max(card.end, card.out_end)]

    def _accent(self, foreground, background):
        # Source artwork contributes only the secondary ink, never the blue/white poles.
        custom = self.options.colors.accent
        candidates = ((custom,) if custom is not None else
                      tuple(rgb for rgb in self.options.palette if max(rgb) - min(rgb) >= 24))
        for rgb in candidates + (ALBUM_FALLBACK,):
            mixed = tuple(round(a + (b - a) * self.options.accent) for a, b in zip(foreground, rgb))
            if contrast(mixed, background) >= 4.5:
                return mixed
        return foreground

    def foreground_at(self, t_s):
        """Return the shared watermark ink for this timestamp's phrase palette."""
        return self._palettes[self._inverted_at(t_s)][1]

    def backdrop_at(self, t_s):
        """The flat color behind this timestamp's phrase."""
        return self._palettes[self._inverted_at(t_s)][0]

    def _inverted_at(self, t_s):
        index = bisect_right(self._lead_starts, round(float(t_s), 9)) - 1
        return index >= 0 and self._leads[index].inverted

    @staticmethod
    def _focus(leads, t):
        return next((card.words[card.hero] for card in reversed(leads)
                     if card.hero >= 0 and card.words[card.hero].begin <= t < card.words[card.hero].end), None)

    def draw(self, canvas, t_s):
        """Render a timestamp without advancing state or drawing a watermark."""
        # The export engine advances in fractional seconds; absorb sub-nanosecond drift at onsets.
        t_s = round(float(t_s), 9)
        self._frame = {}
        active = self._active(t_s)
        leads = [card for card in active if not card.background]
        for card in leads:
            if not card.height:
                self._layout(card)
        focus = self._focus(leads, t_s)
        inverted = self._inverted_at(t_s)
        bg, fg = self._palettes[inverted]
        if self.options.transparent:
            canvas.clear(skia.ColorTRANSPARENT)
        else:
            canvas.clear(skia.ColorSetRGB(*bg))
            if focus is not None and self.options.accent > 0:
                glow = self._light[inverted]
                view = self._view(focus, t_s)  # the glow breathes with the kick of the featured word
                kick = min(1.0, max(view.flash)) if view is not None else 0.0
                glow.setAlphaf(min(1.0, 0.14 * self.options.accent * self.options.semantic * (1.0 + 1.2 * kick)))
                canvas.drawPaint(glow)
            if self._grain is not None:
                canvas.drawPaint(self._grain)
            if self._atmosphere is not None:
                self._atmosphere.draw(canvas, t_s, *self._atm_colors[inverted], self._intensity.at(t_s))
        if self._echo is not None:  # backing vocals: fused into the background, under the VHS and the lead
            self._echo.draw(canvas, self._echo_cards(t_s), t_s, fg, bg, self._intensity.at(t_s))
        if self._vhs is not None:
            self._vhs.draw(canvas, t_s)
        accent = self._inks[inverted]
        amount = self._glitch_amount(t_s)
        frame = glitch.burst_frame(self._seed, t_s, amount, self._intensity.at(t_s)) if amount is not None else None
        if frame is None:
            front = self._draw_effects(canvas, leads, focus, t_s, inverted)
            self._draw_lyrics(canvas, leads, focus, t_s, fg, accent)
            for item in front:
                self._draw_spot(canvas, t_s, *item)
            return
        bands, offset, dim = glitch.layout((self.w, self.h), (self._clip.top(), self._clip.bottom()), self._seed, frame, amount)
        padding = max(abs(offset), *(abs(shift) for _, _, shift in bands))
        front = self._draw_effects(canvas, leads, focus, t_s, inverted, padding)
        self._alpha_scale = 0.55
        for dx, rgb in zip((-offset, offset), glitch.GHOSTS):
            canvas.save()
            canvas.translate(dx, 0)
            self._draw_lyrics(canvas, leads, focus, t_s, rgb, rgb)
            canvas.restore()
        self._alpha_scale = dim
        recorder = skia.PictureRecorder()
        self._draw_lyrics(recorder.beginRecording(skia.Rect.MakeWH(self.w, self.h)), leads, focus, t_s, fg, accent)
        self._alpha_scale = 1.0
        glitch.compose(canvas, recorder.finishRecordingAsPicture(), self.w, bands)
        for item in front:
            self._draw_spot(canvas, t_s, *item)

    def _fx_tint(self, recipe, inverted):
        """The effect's color, pulled toward the ink until it reads on this phrase's background."""
        key = (recipe, inverted)
        if key not in self._fx_tints:
            bg, ink = self._palettes[inverted]
            base = TINTS[recipe]
            self._fx_tints[key] = next((tuple(int(c) for c in cand) for cand in (lerp_rgb(base, ink, m) for m in (0.0, 0.3, 0.6, 1.0))
                                        if contrast(cand, bg) >= 1.4), tuple(ink))
        return self._fx_tints[key]

    def _echo_cards(self, t):
        hi = bisect_right(self._backing_starts, t)
        return [card for card in self._backing[max(0, hi - 8):hi] if t < card.end + FADE_OUT_S]

    @staticmethod
    def _word_visible(word, card, t):
        return card.approx or (t >= word.begin and (t < word.end or not (word.fragments and word.glyphs)))

    def _draw_effects(self, canvas, leads, focus, t, inverted, glitch_padding=0.0):
        """Draw the effects that live behind the lyrics; return the ones that go over them (purges and flying matter)."""
        start = bisect_right(self._exit_times, t - TAIL_S)
        end = bisect_right(self._exit_times, t)
        if start == end and not any(word.spot is not None or word.purge is not None for card in leads for word in card.words):
            return []

        visible, emitters, front = [], [], []
        for lane, card in enumerate(leads):
            voice = self._voice_pose(card, lane, len(leads))
            out_voice, _ = self._out_pose(card, voice, t)
            for word in card.words:
                if not self._word_visible(word, card, t):
                    continue
                pose, _, _ = self._word_pose(word, card, word is focus, t)
                placed = voice if word.fragments and word.glyphs else out_voice
                visible.append((word, self._protected_ink(word, card, placed, pose, glitch_padding)))
                if (word.spot is not None or word.purge is not None) and t < word.end:
                    emitters.append((word, card, placed, pose))

        falling = []
        for _, card, index in self._exits[start:end]:
            word = card.words[index]
            departure = self._departure(word, card)
            if departure is None:
                continue
            self._queue_effects(canvas, front if t < card.end else None, visible, word, card, departure.voice, departure.pose, t,
                                departure.inverted)
            progress = (t - word.end) / FALL_S
            if departure.view is not None and progress < 1.0:
                falling.append((word, card, index == card.hero, departure, progress))

        if falling:
            self._draw_falling_words(canvas, falling, visible)

        for word, card, voice, pose in emitters:
            self._queue_effects(canvas, front, visible, word, card, voice, pose, t, inverted)
        return front

    def _queue_effects(self, canvas, front, visible, word, card, voice, pose, t, inverted):
        """Draw the word's effects that belong behind the lyrics now, and queue in `front` those that fly over them. A phrase that
        already left (`front` None) finishes entirely behind, so it never covers the next one."""
        for spot in (word.purge, word.spot):
            if spot is None:
                continue
            rgb = spot.colors[0] if spot.colors else self._fx_tint(spot.recipe, inverted)
            item = (word, card, voice, pose, spot, rgb, visible)
            if front is not None and (spot is word.purge or spot.recipe in OVER):
                front.append(item)
            else:
                self._draw_spot(canvas, t, *item)

    def _effect_strength(self):
        return min(1.0, self.options.semantic * 1.5) * min(1.0, self._animation / DEFAULT_ANIMATION)

    def _draw_spot(self, canvas, t, word, card, voice, pose, spot, rgb, visible):
        """One letter effect in its word's own frame, never over another word."""
        canvas.save()
        self._protect_ink(canvas, visible, owner=word)
        canvas.clipRect(self._stage(card, voice))
        self._place_voice(canvas, voice)
        self._place_word(canvas, word, card, pose)
        self._letterfx.draw(canvas, spot, t, rgb, self._effect_strength())
        canvas.restore()

    def _departure(self, word, card):
        if word.departure is None:
            time = min(word.end, card.end) - 0.000001
            if time < max(card.begin, word.begin):
                return None
            if not card.height:
                self._layout(card)
            leads = [lead for lead in self._active(time) if not lead.background]
            lane = next(i for i, lead in enumerate(leads) if lead is card)
            voice = self._voice_pose(card, lane, len(leads))
            if not word.fragments:
                voice, _ = self._out_pose(card, voice, time)
            pose, alpha, _ = self._word_pose(word, card, word is self._focus(leads, time), time)
            view = self._view(word, time, extras=False) if word.fragments else None
            word.departure = _Departure(time, voice, pose, alpha, self._inverted_at(time), view)
        return word.departure

    @staticmethod
    def _protected_ink(word, card, voice, pose, glitch_padding):
        lane_scale, lane_x, lane_y = voice
        sx, sy, dx, dy = pose
        kx, ky = card.sx * sx, card.sy * sy
        cx, cy = word.width / 2, -0.36 * word.size
        x = word.x + (card.sx - kx) * cx + dx
        y = word.y + (card.sy - ky) * cy + dy
        pad = lane_scale * (0.22 * word.size if word.fit_x else 0.0) + 1.0
        bounds = word.bounds
        return skia.Rect.MakeLTRB(lane_x + lane_scale * (x + kx * bounds.left()) - pad - glitch_padding,
                                  lane_y + lane_scale * (y + ky * bounds.top()) - pad,
                                  lane_x + lane_scale * (x + kx * bounds.right()) + pad + glitch_padding,
                                  lane_y + lane_scale * (y + ky * bounds.bottom()) + pad)

    @staticmethod
    def _protect_ink(canvas, visible, owner=None):
        for word, rect in visible:
            if word is not owner:
                canvas.clipRect(rect, skia.ClipOp.kDifference)

    def _draw_falling_words(self, canvas, falling, visible):
        if visible:
            canvas.saveLayer(None, None)
            self._protect_ink(canvas, visible)
        for item in falling:
            self._draw_fall(canvas, *item)
        if visible:
            # Feather the edge of the cutout without changing any of the active word's pixels.
            for _, rect in visible:
                edge = rect.makeOutset(1.8 * self._fall_feather, 1.8 * self._fall_feather)
                canvas.drawRect(edge, self._fall_mask)
            canvas.restore()

    def _draw_fall(self, canvas, word, card, hero, departure, progress):
        inverted, time = departure.inverted, departure.time
        fg, accent = self._palettes[inverted][1], self._inks[inverted]
        color, tint = (accent, fg) if hero else (fg, accent)
        if word.whiten:
            color = tint = WHITE
        canvas.save()
        self._place_voice(canvas, departure.voice)
        self._place_word(canvas, word, card, departure.pose)
        alpha = departure.alpha * (1.0 - smoothstep((progress - 0.25) / 0.75))
        motion = min(1.0, self._animation / DEFAULT_ANIMATION)
        drop = self.h * (0.65 + 0.35 * motion) / (departure.voice[0] * card.sy * departure.pose[1])
        self._draw_letters(canvas, word, self._room(word, card, *departure.pose), departure.view,
                           self._hold(word, time), self._rebound(word, time), time, color, tint, alpha,
                           accent, self._letter_amp(word, time), fall=(progress, drop, card.seed))
        canvas.restore()

    def _stage(self, card, voice):
        """The lyric stage plus room for halos: clipping at the stage itself cuts bloom and sparks along a straight edge."""
        pad = TUNING.glow_pad_em * voice[0] * max(word.size for word in card.words)
        return self._clip.makeOutset(pad, pad)

    def _draw_lyrics(self, canvas, leads, focus, t_s, fg, accent):
        for lane, card in enumerate(leads):
            voice = self._voice_pose(card, lane, len(leads))
            out_voice, opacity = self._out_pose(card, voice, t_s)
            fading = opacity < 1.0
            clip = self._stage(card, voice)
            canvas.save()
            canvas.clipRect(clip)
            if fading:
                canvas.saveLayerAlpha(clip, round(255 * opacity))
            self._place_voice(canvas, out_voice)
            for i, word in enumerate(card.words):
                if not fading or not (word.fragments and word.glyphs):
                    self._draw_word(canvas, word, card, i == card.hero, word is focus, t_s, fg, accent)
            if fading:
                canvas.restore()
            if fading and any(word.fragments and word.glyphs and t_s < word.end for word in card.words):
                canvas.save()
                self._place_voice(canvas, voice)
                for i, word in enumerate(card.words):
                    if word.fragments and word.glyphs:
                        self._draw_word(canvas, word, card, i == card.hero, word is focus, t_s, fg, accent)
                canvas.restore()
            canvas.restore()

    def _out_pose(self, card, voice, t):
        if not card.out_end or t <= card.out_start:
            return voice, 1.0
        eased = smoothstep((t - card.out_start) / (card.out_end - card.out_start))
        shrink = 0.12 * min(1.5, self._animation / DEFAULT_ANIMATION) * eased
        scale, x, y = voice
        cx, cy = card.out_center
        return (scale * (1.0 - shrink), x + scale * shrink * cx, y + scale * shrink * cy), 1.0 - eased

    def _voice_pose(self, card, lane, count):
        if count == 1:
            return 1.0, 0.0, 0.0
        # Keep simultaneous voices in distinct vertical lanes.
        room = (self.bottom - self.top) / count
        center_x = (self.left + self.right) / 2
        center_y = self.top + (lane + 0.5) * room
        scale = min(1.0, room * 0.86 / card.height)
        return scale, center_x * (1.0 - scale), center_y - scale * (card.top + card.height / 2)

    @staticmethod
    def _place_voice(canvas, pose):
        scale, x, y = pose
        canvas.translate(x, y)
        canvas.scale(scale, scale)

    def _text(self, canvas, blob, x, color, alpha):
        self._ink.setColor(skia.ColorSetARGB(round(255 * _clamp(alpha * self._alpha_scale)), *color))
        canvas.drawTextBlob(blob, x, 0, self._ink)

    def _draw_visible_ink(self, canvas, word, t, color, alpha):
        if t >= word.full_ink_at:
            self._text(canvas, word.blob, 0, color, alpha)
            return
        for part in word.syllables:
            elapsed = t - part.begin
            if elapsed < 0:
                continue
            if elapsed >= part.duration:
                self._text(canvas, part.blob, part.x, color, alpha)
                continue
            bounds = part.bounds
            # The first sampled frame already carries ink. The mask then opens upwards.
            opened = 0.42 + 0.58 * EASE_OUT(elapsed / part.duration)
            self._mask.setLTRB(part.x + bounds.left() - 2, bounds.bottom() - opened * bounds.height(),
                               part.x + bounds.right() + 2, bounds.bottom() + 2)
            canvas.save()
            canvas.clipRect(self._mask, skia.ClipOp.kIntersect, True)
            self._text(canvas, part.blob, part.x, color, alpha)
            canvas.restore()

    def _view(self, word, t, *, extras=True):
        """The word's per-letter Oleaje pose at `t` (one simulation sample per group per frame), or None when it has no motion."""
        group = word.group
        if group is None:
            return None
        key = id(group), t, extras
        views = self._frame.get(key)
        if views is None:
            views = self._frame[key] = sample(group, t, extras and group.sim.want_trail)
        return views.get(word.index)

    @staticmethod
    def _resting(view):
        """Every letter on its anchor and nothing trailing: the rigid word draws the identical pixels, only cheaper."""
        return (not view.trail and not view.ghosts and max(view.flash) < 0.03
                and all(abs(v) < 5e-4 for v in (*view.dx, *view.dy, *view.rot))
                and all(abs(v - 1.0) < 5e-4 for v in (*view.sx, *view.sy)))

    @staticmethod
    def _rebound(word, t):
        if not word.rebound_peaks or t >= word.beats[-1] + REBOUND_WINDOW_S:
            return None
        values = []
        for s, peak in zip(word.letter_syl, word.rebound_peaks):
            syllable = word.syllables[s]
            elapsed = t - syllable.begin
            value = 0.0
            if peak is not None and 0.0 < elapsed < REBOUND_WINDOW_S:
                gate = smoothstep(elapsed / REBOUND_ATTACK_S)
                pace = 0.35 + 0.65 * syllable.duration / 0.10
                value = motion.bump((elapsed - peak) * REBOUND_RATE, motion.D_MIN, REBOUND.settle) * gate * pace
            values.append(value)
        return tuple(values) if any(values) else None

    @staticmethod
    def _hold(word, t):
        """Per letter 0..1 of a wave travelling across a long-held syllable (None when no letter is in one)."""
        if not any(word.letter_hold):
            return None
        out = []
        for hold in word.letter_hold:
            bump = 0.0
            if hold is not None:
                begin, end, j, n = hold
                u = t - begin
                fade = smoothstep((u - 0.3) / 0.3) * (1 - smoothstep((u - (end - begin) + 0.3) / 0.3))
                if fade > 0.0:
                    front = ((u / HOLD_CYCLE_S) % 1.0) * (n + 1.5) - 0.75
                    bump = fade * math.exp(-((front - j) / 0.85) ** 2)
            out.append(bump)
        return out if max(out) > 0.01 else None

    @staticmethod
    def _room(word, card, sx, sy, dx, dy):
        """Free space left around the word's ink once the whole-word pose is applied, in em of the letters' own space:
        (left, right, ink left px, ink right px, up, down, ink half-height up, down). A huge word has next to none."""
        if not (word.fit_x and word.fit_y):
            return ()
        size = word.size
        fx, fy = word.fit_x, word.fit_y
        across, down = size * card.sx * sx, size * card.sy * sy
        return (max(0.0, (fx[0] * sx + dx - fx[2]) / across), max(0.0, (fx[3] - fx[1] * sx - dx) / across),
                fx[0] / card.sx + word.width / 2, fx[1] / card.sx + word.width / 2,
                max(0.0, (fy[0] * sy + dy - fy[2]) / down), max(0.0, (fy[3] - fy[1] * sy - dy) / down),
                max(0.1, -fy[0] / (size * card.sy)), max(0.1, fy[1] / (size * card.sy)))

    def _crack_path(self, card, word, i, lt):
        """A jagged fissure through letter `i` (or None): top to bottom with a side branch, seeded so it never changes between frames."""
        h = lambda k: hash01(card.seed, word.index, i, k)  # noqa: E731
        if h(0) >= 0.3 + 0.5 * word.crack:
            return None
        bounds, size = word.syllables[word.letter_syl[i]].bounds, word.size
        top, bottom, steps = bounds.top() - 0.03 * size, bounds.bottom() + 0.03 * size, 5 + int(3 * h(3))
        x0, x1 = lt.x + lt.w * (0.2 + 0.6 * h(1)), lt.x + lt.w * (0.2 + 0.6 * h(2))
        main = []
        for j in range(steps + 1):
            f = j / steps
            wobble = 0.0 if j in (0, steps) else (1 if j % 2 else -1) * lt.w * (0.06 + 0.12 * h(10 + j))
            main.append((x0 + (x1 - x0) * f + wobble, top + (bottom - top) * f))
        branch = None
        if h(4) < 0.4 + 0.4 * word.crack:
            bx, by = main[steps // 2]
            side = 1.0 if h(5) > 0.5 else -1.0
            branch = [(bx, by), (bx + side * lt.w * (0.15 + 0.1 * h(6)), by + (bottom - top) * 0.07),
                      (bx + side * lt.w * (0.32 + 0.2 * h(7)), by + (bottom - top) * 0.2 * (0.6 + h(8)))]
        return main, branch

    def _crack_progress(self, word, t, i):
        """Open each fissure after its syllable's onset, before the word breaks apart."""
        start = word.syllables[word.letter_syl[i]].begin + 0.05 * (i % 3)
        return smoothstep((t - start) / 0.20)

    def _draw_crack(self, canvas, crack, progress, size, ink):
        """Carve the fissure out of the letter drawn so far in the current layer (works on transparent frames too), plus a lit edge."""
        width = max(1.2, 0.026 * size)
        lit = lerp_rgb(ink, WHITE, 0.6)
        for line in crack:
            if line is None:
                continue
            path = skia.Path()
            lengths = [math.dist(a, b) for a, b in zip(line, line[1:])]
            goal, covered = progress * sum(lengths), 0.0
            path.moveTo(*line[0])
            for (a, b), length in zip(zip(line, line[1:]), lengths):
                if covered >= goal:
                    break
                f = min(1.0, (goal - covered) / length)
                path.lineTo(a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
                covered += length
            self._carve.setStrokeWidth(width * (0.55 if line is crack[1] else 1.0))
            canvas.drawPath(path, self._carve)
            self._edge.setStrokeWidth(max(1.0, width * 0.35))
            self._edge.setColor(skia.ColorSetARGB(110, *lit))
            canvas.save()
            canvas.translate(width * 0.7, width * 0.5)
            canvas.drawPath(path, self._edge)
            canvas.restore()

    @staticmethod
    def _reach_view(view, reach, inked):
        """`view` with every offset, trail and echo copy scaled by the room the letters have: a huge word has none, so its trails collapse
        onto the letters. `inked`: per letter, whether it is fully revealed (only those leave copies)."""
        return replace(view, ghosts=[(g[0], g[1] * reach, g[2] * reach, g[3] * reach, 1.0 + (g[4] - 1.0) * reach, g[5])
                                     for g in view.ghosts if inked[g[0]]],
                       trail=[([d * reach for d in tr[0]], [d * reach for d in tr[1]], [d * reach for d in tr[2]],
                               [1.0 + (d - 1.0) * reach for d in tr[3]], [1.0 + (d - 1.0) * reach for d in tr[4]], tr[5],
                               [m and ok for m, ok in zip(tr[6], inked)]) for tr in view.trail],
                       dx=[d * reach for d in view.dx], dy=[d * reach for d in view.dy], rot=[d * reach for d in view.rot],
                       sx=[1.0 + (d - 1.0) * reach for d in view.sx], sy=[1.0 + (d - 1.0) * reach for d in view.sy],
                       vx=[v * reach if ok else 0.0 for v, ok in zip(view.vx, inked)], vy=[v * reach if ok else 0.0 for v, ok in zip(view.vy, inked)])

    @staticmethod
    def _letter_pose(word, i, lt, room, view, hold, rebound, amp):
        """Letter `i`'s final pose (dx, dy in em, rot in rad, sx, sy, wave): the simulation plus the syllable rebound and the held-syllable
        wave, kept inside the word's room. An Oleaje-assigned word is only bound by that room; the rest also has a short reach."""
        size = word.size
        reach, turn, lo, hi = (4.0, 3.2, -0.9, 1.5) if word.oleaje else (REACH_EM, 0.45, -0.4, 0.5)
        wave = hold[i] if hold else 0.0
        bounce = rebound[i] if rebound else 0.0
        dx = max(-reach, min(reach, view.dx[i] * amp))
        dy = max(-reach, min(reach, (view.dy[i] - REBOUND.lift * bounce) * amp)) - 0.10 * wave * amp
        rot = max(-turn, min(turn, view.rot[i] * amp))
        swell = REBOUND.swell * bounce
        sx = 1.0 + max(lo, min(hi, (view.sx[i] - 1.0 + swell) * amp)) + 0.08 * wave * amp
        sy = 1.0 + max(lo, min(hi, (view.sy[i] - 1.0 + swell) * amp)) + 0.08 * wave * amp
        if room:  # never leave the slot: a huge word has hardly any room, so it pops by scale and rotation within it
            rl, rr, il, ir, ru, rd, up, down = room
            hw = lt.w / (2 * size)
            left, right = rl + max(0.0, lt.x - il) / size, rr + max(0.0, ir - lt.x - lt.w) / size
            sx, sy = min(sx, 1.0 + min(left, right) / max(hw, 1e-6)), min(sy, 1.0 + min(ru, rd) / max(up, down))
            gx, gu, gd = hw * max(0.0, sx - 1.0), up * max(0.0, sy - 1.0), down * max(0.0, sy - 1.0)
            dx = max(min(0.0, gx - left), min(max(0.0, right - gx), dx))
            dy = max(min(0.0, gu - ru), min(max(0.0, rd - gd), dy))
            rot *= min(1.0, min(ru, rd, left, right) / 0.12)
        return dx, dy, rot, sx, sy, wave

    def _draw_letters(self, canvas, word, room, view, hold, rebound, t, color, tint, alpha, accent, amp, fall=None):
        """The word letter by letter, each at its own Oleaje pose; a letter exists from its syllable's onset, never before."""
        size, cy = word.size, -CENTER_Y * word.size
        reach = min(1.0, min(room[0], room[1], room[4], room[5]) / REACH_EM) if room else 1.0  # 0 = no free space: trails stay home
        if fall is None and (view.trail or view.ghosts):  # only copy letters that are already fully inked
            inked = [t >= word.syllables[s].begin + word.syllables[s].duration for s in word.letter_syl]
            kin = self._reach_view(view, reach, inked)
            rest = LetterState(0.0, 0.0, 1.0, 0.0, 1.0, accent, 0.0, 0.0)
            _draw_kin_extras(canvas, kin, [rest] * len(inked), [rest] * len(inked), word.glyph_blobs, [lt.x for lt in word.glyphs],
                             word.glyphs, 0.0, cy, size, alpha * min(1.0, amp), _scratch())
        for i, (lt, blob) in enumerate(zip(word.glyphs, word.glyph_blobs)):
            syllable = word.syllables[word.letter_syl[i]]
            elapsed = t - syllable.begin
            if elapsed < 0 and (fall is None or syllable.begin > word.end):
                continue
            dx, dy, rot, sx, sy, wave = self._letter_pose(word, i, lt, room, view, hold, rebound, amp)
            ink = lerp_rgb(color, tint, max(min(1.0, view.flash[i] * 0.9), 0.5 * wave))
            cx = lt.x + lt.w / 2
            canvas.save()
            canvas.translate(cx + dx * size, cy + dy * size)
            if rot:
                canvas.rotate(math.degrees(rot))
            canvas.scale(sx, sy)
            canvas.translate(-cx, -cy)
            if fall is not None:
                self._fall_letter(canvas, word, i, lt, blob, ink, alpha * _clamp(view.alpha[i]), view, reach, amp, fall)
                canvas.restore()
                continue
            if elapsed < syllable.duration:  # same upward reveal as the rigid word, in this letter's own moving frame
                bounds = syllable.bounds
                opened = 0.42 + 0.58 * EASE_OUT(elapsed / syllable.duration)
                self._mask.setLTRB(lt.x - size, bounds.bottom() - opened * bounds.height(), lt.x + lt.w + size, bounds.bottom() + 2)
                canvas.clipRect(self._mask, skia.ClipOp.kIntersect, True)
            crack = word.cracks[i] if word.cracks else None
            opened = self._crack_progress(word, t, i) if crack else 0.0
            if opened > 0.01:  # a layer around this letter only, so the fissure can be cut out of it
                bounds = syllable.bounds
                canvas.saveLayer(skia.Rect.MakeLTRB(lt.x - 0.2 * size, bounds.top() - 0.1 * size, lt.x + lt.w + 0.2 * size, bounds.bottom() + 0.1 * size))
            if view.sep[i] * reach > 0.01 and opened <= 0.01:  # a fragment letter: two halves pushed apart along a cut
                _body_split(canvas, blob, lt.x, 0.0, size, lt.w, ink, _clamp(alpha * max(0.0, min(1.0, view.alpha[i])) * self._alpha_scale),
                            view.sep[i] * reach * min(1.0, amp), view.cut[i], _scratch())
            else:
                self._text(canvas, blob, lt.x, ink, alpha * max(0.0, min(1.0, view.alpha[i])))
            if opened > 0.01:
                self._draw_crack(canvas, crack, opened, size, ink)
                canvas.restore()
            canvas.restore()

    def _fall_letter(self, canvas, word, i, lt, blob, ink, alpha, view, reach, amp, fall):
        if not lt.ch.strip():
            return
        progress, drop, seed = fall
        size = word.size
        separation = max(0.0, view.sep[i] * reach * min(1.0, amp))
        crack = word.cracks[i] if word.cracks else None
        if separation > 0.01:
            cut = view.cut[i]
        elif crack is not None:
            (x0, y0), (x1, y1) = crack[0][0], crack[0][-1]
            cut = math.atan2(y1 - y0, x1 - x0)
        else:
            cut = math.pi * hash01(seed, word.index, i, 61)
        cuts = word.departure.cuts
        if i not in cuts:
            cuts[i] = _split_paths(self.fonts.font(size), lt.ch, lt.x, 0.0, size, lt.w, cut)
        pieces = []
        for j, side in enumerate((1, -1)):
            speed = hash01(seed, word.index, i, 62 + j)
            dx = side * size * (0.16 + 0.30 * speed) * progress
            dy = drop * ((0.15 + 0.10 * speed) * progress + (0.82 + 0.30 * speed) * progress ** 2)
            rotation = side * (18.0 + 32.0 * speed) * progress
            pieces.append((dx * amp, dy, rotation * amp))
        _body_split(canvas, blob, lt.x, 0.0, size, lt.w, ink, alpha, separation + 0.20 * amp * progress,
                    cut, _scratch(), pieces=pieces, paths=cuts[i])

    def _word_impact(self, word, t, strength):
        first = word.beats[0] if word.beats else word.begin
        press, rebound = _impact(t - first, min(0.20, (word.end - first) * 0.5))
        strength *= word.pace
        index = bisect_right(word.beats, t) - 1
        if index > 0:
            onset = word.beats[index]
            next_onset = word.beats[index + 1] if index + 1 < len(word.beats) else word.end
            short_press, short_rebound = _impact(t - onset, min(0.115, next_onset - onset))
            press = max(press, short_press * 0.42)
            rebound = max(rebound, short_rebound * 0.42)
        return press * strength, rebound * strength

    def _word_pose(self, word, card, focused, t):
        current = not card.approx and t < word.end
        alpha = 1.0
        strength = self._animation
        motion = strength * self.options.semantic if focused else 0.0
        dx = dy = echo = 0.0
        sx = sy = 1.0
        if strength and current:
            press, rebound = self._word_impact(word, t, strength)
            sx += 0.14 * rebound - 0.21 * press
            sy += 0.24 * rebound - 0.30 * press
            if self.landscape:
                dx -= word.size * (0.19 * press - 0.06 * rebound)
            else:
                dy += word.size * (0.22 * press - 0.08 * rebound)
        if motion > 0 and current:
            u = _clamp((t - word.begin) / max(0.05, word.end - word.begin))
            envelope = math.sin(math.pi * u)
            amount = envelope * motion
            if word.category == "love":
                sx += 0.19 * amount
                sy += 0.14 * amount
            elif word.category == "fire":
                dy -= word.size * 0.42 * u * amount
                sy += 0.22 * amount
            elif word.category == "sadness":
                dy += word.size * 0.27 * amount
                sy -= 0.26 * amount
                alpha *= 1 - 0.12 * amount
            elif word.category == "celestial":
                dy -= word.size * 0.30 * amount
            elif word.category == "loneliness":
                sx -= 0.30 * amount
                sy -= 0.23 * amount
            elif word.category == "time":
                echo = 0.48 * amount
            elif word.category == "anger":
                impulse = math.sin(math.pi * min(u * 4.0, 1.0)) * motion
                sx += 0.26 * impulse
                sy -= 0.24 * impulse
            elif word.category == "freedom":
                sx += 0.32 * amount
                dy -= word.size * 0.22 * amount
        if (sx, sy, dx, dy) != (1.0, 1.0, 0.0, 0.0):
            sx, dx = _fit_axis(sx, dx, *word.fit_x)
            sy, dy = _fit_axis(sy, dy, *word.fit_y)
        return (sx, sy, dx, dy), alpha, echo

    @staticmethod
    def _place_word(canvas, word, card, pose):
        sx, sy, dx, dy = pose
        if (sx, sy, dx, dy) == (1.0, 1.0, 0.0, 0.0):
            canvas.translate(word.x, word.y)
            canvas.scale(card.sx, card.sy)
        else:
            cx, cy = word.x + word.width * card.sx / 2, word.y - word.size * card.sy * 0.36
            canvas.translate(cx + dx, cy + dy)
            canvas.scale(sx * card.sx, sy * card.sy)
            canvas.translate(-word.width / 2, word.size * 0.36)

    def _letter_amp(self, word, t):
        return (self._animation / DEFAULT_ANIMATION * (1.0 if word.oleaje else 0.5 + 0.5 * word.pace)
                * (1.0 - smoothstep((t - word.end - EXIT_RIPPLE_S) / EXIT_SETTLE_S)))

    def _word_fx_params(self, word, color, bg):
        """The word's WordFX params in Chroma's two inks: letters (and the particles that follow them) take `color`, the glow keeps the
        word's own hue pulled toward `color` until it reads on `bg`. No word-level blur and no ghost trail: on a ~400 px word they cost
        about 250 and 70 ms a frame, the letters stay sharp, and Oleaje's own trails and echoes already cover the trail.
        Cached: it only depends on the word and the phrase's palette."""
        key = id(word), color, bg
        if key not in self._fx_params:
            p = word.fx.params
            own = word.recipe == "soft_heart" or word.recipe in PAINTED  # tenderness glows gold, a sky word the color of its light
            hue = TINTS[word.recipe] if own else p.glow_color or p.color_from
            glow = next((tuple(int(c) for c in cand) for cand in (lerp_rgb(hue, color, m) for m in (0.0, 0.3, 0.6, 1.0))
                         if contrast(cand, bg) >= 1.4), color)
            if _backdrop_dark_factor(bg) == 0.0:  # on a light background pulling toward the dark ink smudges: a vivid aura instead
                h, s, _ = colorsys.rgb_to_hsv(*(c / 255 for c in hue))
                if s < 0.15:
                    h, s, _ = colorsys.rgb_to_hsv(*(c / 255 for c in color))
                if s >= 0.15:
                    vivid = [tuple(round(255 * c) for c in colorsys.hsv_to_rgb(h, max(s, 0.85), v)) for v in (1.0, 0.85, 0.7)]
                    glow = next((c for c in vivid if contrast(c, bg) >= 1.4), vivid[-1])
            if word.recipe in OVER or word.recipe in PAINTED or word.recipe == "cloud":  # its own effect replaces WordFX's own particles, which blot a huge word with white discs
                p = replace(p, particles=0, sparkle=0)
            self._fx_params[key] = replace(p, color_from=color, color_to=color, osc_hz=0.0, tint_spread="", spacing_em=0.0, blur_em=0.0, trail=0.0, glow_color=glow)
        return self._fx_params[key]

    def _fx_kin(self, word, room, view, hold, rebound, t, amp, whiten=False):
        """The word's per-letter pose as the `KinView` WordFX draws with: Chroma's own bounded poses, plus each letter's reveal in `alpha`
        (nothing before its syllable's onset, then it fades in over the syllable's reveal window)."""
        n = len(word.glyphs)
        reveal = []
        for s in word.letter_syl:
            syllable = word.syllables[s]
            elapsed = t - syllable.begin
            reveal.append(0.0 if elapsed < 0 else 1.0 if elapsed >= syllable.duration else 0.42 + 0.58 * EASE_OUT(elapsed / syllable.duration))
        # WordFX lerps a letter toward white by 0.7 * flash, so purity / 0.7 reaches pure white
        flash = [smoothstep((t - b) / d) / 0.7 for b, d in word.purge.windows] if whiten else [0.0] * n
        if view is None:
            zero = [0.0] * n
            return KinView(zero, zero, zero, [1.0] * n, [1.0] * n, reveal, flash, zero, zero, zero, zero, [], [], False, False)
        reach = min(1.0, min(room[0], room[1], room[4], room[5]) / REACH_EM) if room else 1.0
        inked = [t >= word.syllables[s].begin + word.syllables[s].duration for s in word.letter_syl]
        base = self._reach_view(view, reach, inked) if view.trail or view.ghosts else view
        poses = [self._letter_pose(word, i, lt, room, view, hold, rebound, amp) for i, lt in enumerate(word.glyphs)]
        # the kick's own flash is dropped: it reads as a scan-like shine sweeping over dark letters
        return replace(base, flash=flash, dx=[p[0] for p in poses], dy=[p[1] for p in poses], rot=[p[2] for p in poses],
                       sx=[p[3] for p in poses], sy=[p[4] for p in poses],
                       alpha=[r * max(0.0, min(1.0, a)) for r, a in zip(reveal, view.alpha)],
                       sep=[d * reach * min(1.0, amp) for d in view.sep])

    def _draw_fx_word(self, canvas, word, room, view, hold, rebound, t, color, alpha, amp):
        """The word through Oleaje's own letter renderer: glow, chromatic split, fracture, grain, trails, motifs, particles and sparkles
        on top of the simulated letters (same `draw_word_fx` the editor and the Oleaje studio use)."""
        bg = self._palettes[self._inverted_at(t)][0]
        params = self._word_fx_params(word, color, bg)
        onsets = [word.syllables[s].begin for s in word.letter_syl]
        under, over, body, spot = None, None, None, word.spot
        if spot is not None and spot.recipe in PAINTED and color not in glitch.GHOSTS:  # the letters take the colors of their sky
            strength = self._effect_strength()
            light = _backdrop_dark_factor(bg) == 0.0

            def under(i, x, y):
                self._letterfx.aura(canvas, spot, i, x, y, t, strength)

            def body(i, x, y, rgb, a):
                return self._letterfx.paint(canvas, spot, i, x, y, rgb, a, t, strength, light=light, bg=bg)
        elif spot is not None and spot.recipe in LETTER_FLAMES and color not in glitch.GHOSTS:
            strength = self._effect_strength()

            def under(i, x, y):
                self._letterfx.ignite(canvas, spot, i, x, y, t, strength)
        elif spot is not None and spot.recipe == "cloud" and color not in glitch.GHOSTS:  # the letters deform into cloud
            strength = self._effect_strength()
            tint = _backdrop_dark_factor(bg) > 0.0

            def body(i, x, y, rgb, a):
                return self._letterfx.morph(canvas, spot, i, x, y, rgb, a, t, strength, tint=tint)

            def over(i, x, y):
                self._letterfx.weather(canvas, spot, i, x, y, t, strength)
        draw_word_fx(canvas, self.fonts, replace(word.fx, params=params), word.glyphs, 0.0, 0.0, word.size, t,
                     rms=self.wordfx.rms_at(t), reduce=self.options.reduced or not self._animation, strain=self.wordfx.strain_at(t),
                     onsets=onsets, wipe_alpha=_clamp(alpha * self._alpha_scale), adapted_params=params,
                     dark_factor=_backdrop_dark_factor(None if self.options.transparent else bg), under=under, over=over, body=body,
                     kin=self._fx_kin(word, room, view, hold, rebound, t, amp,
                                      word.purge is not None and word.whiten and color not in glitch.GHOSTS
                                      and _backdrop_dark_factor(bg) > 0.0))

    def _draw_word(self, canvas, word, card, hero, focused, t, fg, accent):
        if not self._word_visible(word, card, t):
            return
        color = accent if hero else fg
        pose, alpha, echo = self._word_pose(word, card, focused, t)
        canvas.save()
        self._place_word(canvas, word, card, pose)
        if echo > 0 and t >= word.full_ink_at:
            self._text(canvas, word.blob, -word.size * 0.14, accent, echo)
        settled = t >= word.end + EXIT_RIPPLE_S + EXIT_SETTLE_S
        view = self._view(word, t) if self._animation and not settled else None
        hold = self._hold(word, t) if self._animation else None
        rebound = self._rebound(word, t) if view is not None else None
        cracking = bool(word.cracks) and t < word.end
        if (self._animation and word.fx is not None and word.letter_syl and not word.cracks and self.options.semantic > 0
                and not card.approx and not card.background):
            self._draw_fx_word(canvas, word, self._room(word, card, *pose), view, hold, rebound, t, color, alpha, self._letter_amp(word, t))
        elif view is not None and (hold or rebound or cracking or not self._resting(view)):
            self._draw_letters(canvas, word, self._room(word, card, *pose), view, hold, rebound, t, color, fg if hero else accent,
                               alpha, accent, self._letter_amp(word, t))
        elif card.approx:
            self._text(canvas, word.blob, 0, color, 1.0)
        else:
            self._draw_visible_ink(canvas, word, t, color, alpha)
        canvas.restore()
