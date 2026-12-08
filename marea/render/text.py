"""Fuentes y layout de texto de las líneas (CSS del prototipo expresado en em)."""
from collections import OrderedDict
from pathlib import Path

import skia

FONTS = Path(__file__).resolve().parent.parent.parent / "assets" / "fonts"

LINE_H = 1.25  # line-height
PAD_V = 0.4  # padding vertical de cada línea (em)
PAD_L = 1.0  # margen del lado de la voz (em)
PAD_R = 0.15  # margen del lado contrario (fracción del ancho de la línea)
BG_SCALE = 0.7  # tamaño de las voces de fondo
BG_PAD_TOP = 0.3  # em de la voz de fondo
LETTER_SPACING = -0.012  # em
_TEXT_CACHE_MAX = 2048


class Fonts:
    def __init__(self, family: str = ""):
        """family vacío = Inter Tight incluida; si no, una fuente instalada (cae a la incluida si no se encuentra)."""
        mgr = skia.FontMgr()
        self.bold = (family and mgr.matchFamilyStyle(family, skia.FontStyle.Bold())
                     or mgr.makeFromFile(str(FONTS / "InterTight-Bold.ttf")))
        self.regular = (family and mgr.matchFamilyStyle(family, skia.FontStyle.Normal())
                        or mgr.makeFromFile(str(FONTS / "InterTight-Regular.ttf")))
        self._font_cache: dict[tuple[float, bool], skia.Font] = {}
        self._text_cache: OrderedDict[tuple[str, float, bool], tuple[skia.TextBlob, float]] = OrderedDict()
        self._baseline_cache: dict[float, float] = {}
        self._x_height_cache: dict[float, float] = {}

    def font(self, size: float, bold: bool = True) -> skia.Font:
        key = (size, bold)
        f = self._font_cache.get(key)
        if f is None:
            f = skia.Font(self.bold if bold else self.regular, size)
            f.setSubpixel(True)
            f.setBaselineSnap(False)
            f.setLinearMetrics(True)
            f.setEdging(skia.Font.Edging.kAntiAlias)
            if len(self._font_cache) >= 256:
                self._font_cache.clear()
            self._font_cache[key] = f
        return f

    def text(self, s: str, size: float, bold: bool = True, track: float = 0.0) -> tuple[skia.TextBlob, float]:
        """(blob con letter-spacing aplicado, ancho) de un texto sin saltos de línea.
        `track`: px extra tras cada glifo (momentos): cambia en cada frame, así que no entra en la caché."""
        key = (s, size, bold)
        cached = None if track else self._text_cache.get(key)
        if cached is not None:
            self._text_cache.move_to_end(key)
            return cached
        font = self.font(size, bold)
        glyphs = font.textToGlyphs(s)
        ls, xs, x = LETTER_SPACING * size + track, [], 0.0
        for w in font.getWidths(glyphs):
            xs.append(x)
            x += w + ls
        res = (skia.TextBlob.MakeFromPosTextH(s, xs, 0, font), x)
        if track:
            return res
        self._text_cache[key] = res
        if len(self._text_cache) > _TEXT_CACHE_MAX:
            self._text_cache.popitem(last=False)
        return res

    def x_height(self, size: float) -> float:
        h = self._x_height_cache.get(size)
        if h is None:
            if len(self._x_height_cache) >= 128:
                self._x_height_cache.clear()
            h = self._x_height_cache[size] = self.font(size).getMetrics().fXHeight
        return h

    def baseline(self, size: float) -> float:
        """Distancia del borde superior de la caja de línea (line-height 1.25) a la línea base."""
        b = self._baseline_cache.get(size)
        if b is None:
            m = self.font(size).getMetrics()
            b = (LINE_H * size - (m.fDescent - m.fAscent)) / 2 - m.fAscent
            if len(self._baseline_cache) >= 128:
                self._baseline_cache.clear()
            self._baseline_cache[size] = b
        return b


def layout_block(words, fonts: Fonts, size: float, avail: float):
    """Salto de línea voraz entre palabras -> (filas [(palabra, x, ancho)], ancho de cada fila)."""
    if not words:
        return [], []
    space = fonts.text(" ", size)[1]
    rows, widths = [[]], [0.0]
    for w in words:
        ww = sum(fonts.text(p.text, size)[1] for p in w.parts)
        if rows[-1] and widths[-1] + space + ww > avail:
            rows.append([])
            widths.append(0.0)
        x = widths[-1] + (space if rows[-1] else 0.0)
        rows[-1].append((w, x, ww))
        widths[-1] = x + ww
    return rows, widths


def track_row(row, line_gap: float, extras: dict | None = None, cap: float = float("inf")):
    """Tracking de una fila: `line_gap` px tras cada glifo (letras y espacios entre palabras) + `extras[i]` px más en cada glifo de la palabra i.
    Cada palabra crece n·gap y empuja a las siguientes (nunca se encima); la fila se reparte alrededor de su centro y el crecimiento total no pasa de `cap`.
    -> [(palabra, x, ancho, gap por glifo)]; sin gap ni extras devuelve la fila tal cual."""
    if line_gap <= 0.0 and not extras:
        return [(w, x, ww, 0.0) for w, x, ww in row]
    gaps = [line_gap + (extras or {}).get(i, 0.0) for i in range(len(row))]
    ns = [sum(len(p.text) for p in w.parts) for w, _, _ in row]  # shortcut: por code point, como _glyphs; marcas combinantes cuentan de más (1 gap)
    total = sum(n * g for n, g in zip(ns, gaps)) + line_gap * max(0, len(row) - 1)
    k = min(1.0, max(0.0, cap) / total) if total > 0.0 else 1.0
    out, grown = [], 0.0
    for (w, x, ww), n, g in zip(row, ns, gaps):
        g *= k
        out.append((w, x + grown - total * k / 2.0, ww + n * g, g))
        grown += n * g + line_gap * k
    return out


CREDIT_SCALE = 0.42  # tamaño del crédito respecto a la letra
CREDIT_GAP_TOP = 1.1  # em de la letra entre el último verso y el crédito


def layout_credit(lines: list[tuple[str, str]], fonts: Fonts, size: float, avail: float):
    """Crédito bajo la letra («Written by A, B» / «Provided by Apple Music») ajustado a `avail` px.
    -> (filas [[(palabra, x, negrita)]] por cada línea de crédito, tamaño de letra, alto total en px)."""
    csize = CREDIT_SCALE * size
    space = fonts.text(" ", csize, False)[1]
    blocks = []
    for label, text in lines:
        rows, x = [[]], 0.0
        for word, bold in [(w, False) for w in label.split()] + [(w, True) for w in text.split()]:
            w = fonts.text(word, csize, bold)[1]
            if rows[-1] and x + space + w > avail:
                rows.append([])
                x = 0.0
            x += space if rows[-1] else 0.0
            rows[-1].append((word, x, bold))
            x += w
        blocks.append(rows)
    n_rows = sum(len(r) for r in blocks)
    height = CREDIT_GAP_TOP * size + n_rows * LINE_H * csize + (len(blocks) - 1) * 0.35 * csize + PAD_V * size if blocks else 0.0
    return blocks, csize, height


class ItemLayout:
    """Geometría de una línea para un ancho y un tamaño de letra dados."""

    def __init__(self, item, fonts: Fonts, size: float, width: float):
        self.size, self.width = size, width
        self.pad_l = PAD_L * size if not item.duet else PAD_R * width
        self.pad_r = PAD_R * width if not item.duet else PAD_L * size
        avail = width - self.pad_l - self.pad_r
        self.bg_size = BG_SCALE * size
        self.main, self.main_w = layout_block([w for w in item.words if not w.bg], fonts, size, avail)
        bg = [w for w in item.words if w.bg]
        self.bg, self.bg_w = layout_block(bg, fonts, self.bg_size, avail) if bg else ([], [])
        self.main_h = len(self.main) * LINE_H * size
        self.bg_h = (BG_PAD_TOP + len(self.bg) * LINE_H) * self.bg_size if bg else 0.0
        self.h_inactive = 2 * PAD_V * size + self.main_h
        self.h_active = self.h_inactive + self.bg_h
