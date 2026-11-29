"""Backing vocals as an echo fused into the background: giant, faint, soft words behind the lead, styled by the song's mood.

Each word is blurred once into a half-resolution premultiplied-BGRA image (the surface's native format, so blitting it is cheap on the CPU
raster; large translucent fills are not) and then only blitted with a transform and an alpha. Everything is a closed form of `t`.
"""
import math
from collections import OrderedDict

import skia

from marea.render.atmosphere import PRESETS
from marea.wordfx._math import lerp_rgb
from marea.wordfx.anim import hash01
from marea.wordfx.contrast import contrast

FADE_IN_S, FADE_OUT_S = 0.35, 0.5
CACHE = 32  # word images kept (a few live cards; each is small)
SCALE = 0.5  # the images are rendered at this fraction of the frame
_SAMPLING = skia.SamplingOptions(skia.FilterMode.kLinear)

# mood -> blur (em), strength of the effect, how far the tint pulls the ink
STYLES = {
    "love": (0.040, 1.0), "fire": (0.030, 1.0), "rain": (0.022, 1.0), "void": (0.055, 1.0),
    "memory": (0.035, 1.0), "freedom": (0.030, 1.0), "euphoria": (0.022, 1.0), "stellar": (0.040, 1.0),
}
assert set(STYLES) == set(PRESETS)


def _smooth(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


class _Slot:
    __slots__ = ("word", "x", "y", "size", "ink", "images", "phase")

    def __init__(self, word, x, y, size, ink, phase):
        self.word, self.x, self.y, self.size, self.ink, self.images, self.phase = word, x, y, size, ink, {}, phase


class Echo:
    def __init__(self, fonts, size, mood, amount, seed, reduced):
        self.fonts, self.w, self.h = fonts, int(size[0]), int(size[1])
        self.mood, self.amount, self.seed, self.reduced = mood, amount, seed, reduced
        self.blur, _ = STYLES[mood]
        self._layouts = {}
        self._images = OrderedDict()
        self._paint = skia.Paint()

    # ---- layout (once per card) ---------------------------------------------------------------------------------------------
    def _layout(self, card):
        key = id(card)
        if key in self._layouts:
            return self._layouts[key]
        w, h, fonts = self.w, self.h, self.fonts
        avail = w * 0.92
        size = min(w * 0.62, h * 0.40)
        for _ in range(30):
            space = fonts.text(" ", size)[1]
            rows, widths = [[]], [0.0]
            for word in card.words:
                width = fonts.text(word.text, size)[1]
                if rows[-1] and widths[-1] + space + width > avail:
                    rows.append([])
                    widths.append(0.0)
                x = widths[-1] + (space if rows[-1] else 0.0)
                rows[-1].append((word, x, width))
                widths[-1] = x + width
            height = len(rows) * size * 0.92
            if max(widths) <= avail and len(rows) <= 3 and height <= h * 0.6:
                break
            size *= 0.9 if len(rows) > 3 else min(0.95, avail / max(max(widths), 1.0), h * 0.6 / height)
        top = min(max(h * (0.30 + 0.40 * hash01(card.seed, 1, 0)) - height / 2, h * 0.04), h * 0.96 - height)
        slots = []
        for r, (row, width) in enumerate(zip(rows, widths)):
            x0 = (w - width) / 2
            for word, x, _ in row:
                slots.append(_Slot(word, x0 + x, top + (r + 0.86) * size * 0.92, size, None, hash01(card.seed, 2, word.index)))
        self._layouts[key] = slots
        if len(self._layouts) > 4 * CACHE:  # the layouts of long-gone cards
            self._layouts.pop(next(iter(self._layouts)))
        return slots

    def _image(self, slot, tint):
        """(image, left, top, width, height in frame px) of the word blurred once in `tint`."""
        key = (id(slot), tint)
        hit = self._images.get(key)
        if hit is not None:
            self._images.move_to_end(key)
            return hit
        blob, _ = self.fonts.text(slot.word.text, slot.size)
        ink = skia.Rect.MakeEmpty()
        self.fonts.font(slot.size).measureText(slot.word.text, bounds=ink)
        pad = 0.2 * slot.size
        iw, ih = ink.width() + 2 * pad, ink.height() + 2 * pad
        surface = skia.Surface(max(1, math.ceil(iw * SCALE)), max(1, math.ceil(ih * SCALE)))
        canvas = surface.getCanvas()
        canvas.scale(SCALE, SCALE)
        canvas.translate(pad - ink.left(), pad - ink.top())
        paint = skia.Paint(AntiAlias=True, Color=skia.ColorSetRGB(*tint),
                           MaskFilter=skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, max(0.5, self.blur * slot.size)))
        canvas.drawTextBlob(blob, 0, 0, paint)
        hit = (surface.makeImageSnapshot(), slot.x + ink.left() - pad, slot.y + ink.top() - pad, iw, ih)
        self._images[key] = hit
        if len(self._images) > CACHE:
            self._images.popitem(last=False)
        return hit

    def tint(self, ink, bg):
        """The mood's color, pulled toward the ink until it is distinct from the background."""
        tint = lerp_rgb(PRESETS[self.mood].tint, ink, 0.25)
        for mix in (0.0, 0.3, 0.6, 1.0):
            candidate = lerp_rgb(tint, ink, mix)
            if contrast(candidate, bg) >= 1.6:
                return tuple(int(c) for c in candidate)
        return tuple(ink)

    # ---- drawing --------------------------------------------------------------------------------------------------------------
    def draw(self, canvas, cards, t, ink, bg, energy):
        """`cards` are the backing-vocal cards alive around `t` (including FADE_OUT_S after they end)."""
        tint = self.tint(ink, bg)
        base = 0.08 + 0.16 * self.amount
        for card in cards:
            fout = 1.0 if t < card.end else (0.0 if self.reduced else 1.0 - _smooth((t - card.end) / FADE_OUT_S))
            if fout <= 0.0:
                continue
            for slot in self._layout(card):
                word = slot.word
                age = t - word.begin
                if age < 0:
                    continue
                fin = 1.0 if self.reduced else _smooth(age / FADE_IN_S)
                self._style(canvas, slot, tint, base * fin * fout, age, t, energy)

    def _blit(self, canvas, slot, tint, alpha, sx=1.0, sy=1.0, dx=0.0, dy=0.0):
        if alpha < 0.01:
            return
        image, x, y, w, h = self._image(slot, tint)
        cx, cy = x + w / 2 + dx, y + h / 2 + dy
        self._paint.setAlphaf(min(1.0, alpha))
        canvas.drawImageRect(image, skia.Rect.MakeXYWH(cx - w * sx / 2, cy - h * sy / 2, w * sx, h * sy), _SAMPLING, self._paint)

    def _style(self, canvas, slot, tint, a, age, t, en):
        w, h, mood = self.w, self.h, self.mood
        move = 0.0 if self.reduced else 1.0
        ph = slot.phase * math.tau
        if mood == "love":  # a soft bloom that breathes
            b = 1 + 0.03 * math.sin(math.tau * t / 4.0 + ph) * move
            self._blit(canvas, slot, tint, a * 0.55, b * 1.07, b * 1.07)
            self._blit(canvas, slot, tint, a, b, b)
        elif mood == "fire":  # heat: rises and flickers
            rise = -min(age, 4.0) * 0.012 * h * move
            flick = 1 - (0.14 + 0.1 * en) * (0.5 + 0.5 * math.sin(t * 13 + ph)) * move
            self._blit(canvas, slot, tint, a * 0.5 * flick, 1.0, 1.12, 0, rise - 0.025 * h)
            self._blit(canvas, slot, tint, a * flick, 1.0, 1.04, 0, rise)
        elif mood == "rain":  # stretched, with the word dripping down in fading copies
            fall = min(age, 6.0) * 0.006 * h * move
            for k in range(3):
                self._blit(canvas, slot, tint, a * (1.0 - 0.32 * k) * (1.0 if k == 0 else 0.7), 1.0, 1.12, 0, fall + k * 0.022 * h)
        elif mood == "void":  # barely there
            self._blit(canvas, slot, tint, a * 0.55, 1 + 0.012 * math.sin(math.tau * t / 9.0 + ph) * move, 1.0)
        elif mood == "memory":  # a photo trail: older copies drift back and fade
            drift = 0.018 * w * (0.6 + 0.4 * math.sin(math.tau * t / 7.0 + ph) * move)
            for k, fade in enumerate((1.0, 0.5, 0.25)):
                self._blit(canvas, slot, tint, a * fade, 1.0, 1.0, -k * drift, k * drift * 0.5)
        elif mood == "freedom":  # wind-stretched, leaning with the breeze
            lean = min(age, 5.0) * 0.012 * w * move
            for k, fade in enumerate((1.0, 0.5, 0.25)):
                self._blit(canvas, slot, tint, a * fade, 1.16, 1.0, lean - k * 0.035 * w, 0)
        elif mood == "euphoria":  # pumps with the song
            pump = 1 + 0.07 * en * (0.5 + 0.5 * math.sin(t * 6.0 + ph)) * move
            self._blit(canvas, slot, tint, a * (0.8 + 0.4 * en), pump, pump)
        else:  # stellar: a glow with a slow shimmer
            self._blit(canvas, slot, tint, a * (0.8 + 0.2 * math.sin(t * 1.7 + ph) * move), 1.0, 1.0)
