"""Pliegue handwriting: the path of the pen inside each glyph, the ink it leaves behind and the nib that writes.

A glyph is rasterized once and thinned to its center line; the line is walked in handwriting order (parts left to right, each
from its top-left end, dots last). Writing a letter is a thick round stroke along that path, clipped to the glyph, so any font
can be written. Everything drawn here is a closed-form function of how far the pen is, so seeking and export match.
"""
from bisect import bisect_right
from dataclasses import dataclass
import math

import numpy as np
import skia

from marea.engine.curves import smoothstep
from marea.wordfx.anim import hash01

RASTER_PX = 80  # em size a glyph is thinned at
PEN_UP = 0.5  # time cost of moving the lifted pen, relative to writing the same distance
_NEIGHBORS = ((-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1))  # (dx, dy)
_CACHE = {}  # (family, glyph id) -> Strokes; outlives renderers, which are rebuilt on every option change


@dataclass(frozen=True, slots=True)
class Strokes:
    """One glyph in em units, origin on the baseline."""
    lines: tuple  # polylines of (x, y), in writing order
    marks: tuple  # path length at every point, one tuple per line, accumulated across lines
    length: float
    width: float  # pen width that covers the glyph
    outline: skia.Path

    def partial(self, p: float):
        """(path of the pen so far, tip) for progress `p` in 0..1."""
        reach = max(0.0, min(1.0, p)) * self.length
        path, tip = skia.Path(), self.lines[0][0]
        done = 0.0  # path length where the last inked line ended
        for line, marks in zip(self.lines, self.marks):
            if marks[0] > reach:  # pen up: it glides to the next line without inking
                f = smoothstep((reach - done) / max(1e-9, marks[0] - done))
                tip = (tip[0] + (line[0][0] - tip[0]) * f, tip[1] + (line[0][1] - tip[1]) * f)
                break
            done = marks[-1]
            n = bisect_right(marks, reach)
            path.moveTo(*line[0])
            for point in line[1:n]:
                path.lineTo(*point)
            tip = line[n - 1]
            if n < len(line):
                f = (reach - marks[n - 1]) / max(1e-9, marks[n] - marks[n - 1])
                (x0, y0), (x1, y1) = line[n - 1], line[n]
                tip = (x0 + (x1 - x0) * f, y0 + (y1 - y0) * f)
                path.lineTo(*tip)
            elif n == 1:
                path.lineTo(*line[0])
        return path, tip


def _thin(mask):
    """Zhang-Suen thinning -> (center line mask, passes it took, about the widest half stroke in pixels)."""
    image = np.pad(mask.astype(np.uint8), 1)
    passes = 0
    while True:
        changed = False
        for step in (0, 1):
            p2, p3, p4 = image[:-2, 1:-1], image[:-2, 2:], image[1:-1, 2:]
            p5, p6, p7 = image[2:, 2:], image[2:, 1:-1], image[2:, :-2]
            p8, p9 = image[1:-1, :-2], image[:-2, :-2]
            ring = (p2, p3, p4, p5, p6, p7, p8, p9)
            count = sum(ring)
            turns = sum((a == 0) & (b == 1) for a, b in zip(ring, ring[1:] + ring[:1]))
            sides = (p2 & p4 & p6, p4 & p6 & p8) if step == 0 else (p2 & p4 & p8, p2 & p6 & p8)
            drop = (image[1:-1, 1:-1] == 1) & (count >= 2) & (count <= 6) & (turns == 1) & (sides[0] == 0) & (sides[1] == 0)
            if drop.any():
                image[1:-1, 1:-1][drop] = 0
                changed = True
        if not changed:
            return image[1:-1, 1:-1].astype(bool), passes
        passes += 1


def _components(points):
    left = set(points)
    while left:
        seen, queue = set(), [left.pop()]
        while queue:
            x, y = queue.pop()
            seen.add((x, y))
            for dx, dy in _NEIGHBORS:
                near = (x + dx, y + dy)
                if near in left:
                    left.remove(near)
                    queue.append(near)
        yield seen


def _walk(part):
    """The pixels of one connected part as pen strokes."""
    def neighbors(p):
        return [(p[0] + dx, p[1] + dy) for dx, dy in _NEIGHBORS if (p[0] + dx, p[1] + dy) in part]

    left, lines = set(part), []
    while left:
        # start where a hand would: at a loose end (else next to what is already written), the most top-left one
        starts = ([p for p in left if len(neighbors(p)) <= 1] or [p for p in left if any(n not in left for n in neighbors(p))]
                  or left)
        point = min(starts, key=lambda p: (p[0] + 0.6 * p[1], p))
        line = [n for n in neighbors(point) if n not in left][:1] + [point]
        left.discard(point)
        while True:
            ahead = [n for n in neighbors(point) if n in left]
            if not ahead:
                break
            before = line[max(0, len(line) - 4)]
            hx, hy = point[0] - before[0], point[1] - before[1]  # keep going the way the pen was going
            point = max(ahead, key=lambda n: ((n[0] - point[0]) * hx + (n[1] - point[1]) * hy, -n[0], -n[1]))
            line.append(point)
            left.discard(point)
        lines.append(line)
    return lines


def _smooth(line):
    """Takes the pixel staircase out of a walked line; its ends stay put."""
    for _ in range(3):
        line = line[:1] + [((a[0] + 2 * b[0] + c[0]) / 4, (a[1] + 2 * b[1] + c[1]) / 4)
                           for a, b, c in zip(line, line[1:], line[2:])] + line[len(line) - 1:] * (len(line) > 1)
    return line


def _build(font, glyph) -> Strokes | None:
    path = font.getPath(glyph)
    if path is None:
        return None
    box = path.getBounds()
    if box.width() <= 0 or box.height() <= 0:
        return None
    x0, y0 = math.floor(box.left()) - 2, math.floor(box.top()) - 2
    surface = skia.Surface(math.ceil(box.right()) - x0 + 2, math.ceil(box.bottom()) - y0 + 2)
    canvas = surface.getCanvas()
    canvas.clear(skia.ColorTRANSPARENT)
    canvas.translate(-x0, -y0)
    canvas.drawPath(path, skia.Paint(AntiAlias=True, Color=skia.ColorWHITE))
    mask = surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)[..., 3] > 110
    core, passes = _thin(mask)
    ys, xs = np.nonzero(core)
    if len(xs) == 0:
        return None
    parts = sorted(_components(zip(xs.tolist(), ys.tolist())), key=lambda part: min(part))
    longest = max(len(part) for part in parts)
    parts.sort(key=lambda part: len(part) < 0.3 * longest)  # dots and accents once the body is done (stable sort)
    lines, marks, length = [], [], 0.0
    for part in parts:
        walked = _walk(part)
        # drop thinning spurs: the round stroke through the junction already covers them
        walked = [line for line in walked if len(line) > passes + 2] or [max(walked, key=len)]
        for line in walked:
            line = _smooth(line)
            line = line[::2] + ([line[-1]] if len(line) % 2 == 0 else [])
            if len(line) == 1:
                line = [line[0], (line[0][0] + 1, line[0][1] + 1)]
            points = tuple(((x + x0 + 0.5) / RASTER_PX, (y + y0 + 0.5) / RASTER_PX) for x, y in line)
            if lines:  # the pen travels (faster than it writes) to where the next line starts
                length += PEN_UP * math.dist(lines[-1][-1], points[0])
            run = [length]
            for (ax, ay), (bx, by) in zip(points, points[1:]):
                run.append(run[-1] + math.hypot(bx - ax, by - ay))
            length = run[-1] + 1e-4
            lines.append(points)
            marks.append(tuple(run))
    outline = skia.Path(path)
    outline.transform(skia.Matrix.Scale(1 / RASTER_PX, 1 / RASTER_PX))
    return Strokes(tuple(lines), tuple(marks), length, (2.0 * passes + 5.0) / RASTER_PX, outline)


def strokes(fonts, family: str, glyph: int) -> Strokes | None:
    """Pen path of `glyph` in the bold face of `fonts`; None for blank glyphs."""
    key = (family, glyph)
    if key not in _CACHE:
        _CACHE[key] = _build(fonts.font(float(RASTER_PX)), glyph)
    return _CACHE[key]


class InkPainter:
    """The ink and the nib. Paints are built once; sizes are in em unless said otherwise."""

    def __init__(self, blur):
        self._blur = blur
        self._pen = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeCap=skia.Paint.kRound_Cap,
                               StrokeJoin=skia.Paint.kRound_Join)
        self._dot = skia.Paint(AntiAlias=True)
        self._nib = skia.Paint(AntiAlias=True)
        self._metal = skia.Paint(AntiAlias=True)  # keeps a shader: skia-python cannot unset one either
        self._nib_shadow = skia.Paint(AntiAlias=True)  # keeps a blur: skia-python cannot unset one
        # the pen in its own coordinates (tip at the origin, barrel up), shaded across its width like a cylinder
        lacquer = self._sheen(0.047, ((14, 15, 20), (40, 43, 54), (128, 134, 152), (34, 36, 46), (9, 9, 13)))
        steel = self._sheen(0.037, ((92, 80, 54), (196, 177, 128), (250, 240, 208), (172, 150, 100), (88, 74, 46)))
        nib = skia.Path()
        nib.moveTo(0.0, 0.0)
        nib.cubicTo(0.01, -0.04, 0.037, -0.09, 0.034, -0.135)
        nib.lineTo(0.028, -0.175)
        nib.lineTo(-0.028, -0.175)
        nib.lineTo(-0.034, -0.135)
        nib.cubicTo(-0.037, -0.09, -0.01, -0.04, 0.0, 0.0)
        grip = skia.Path()
        grip.addPoly([skia.Point(*p) for p in ((-0.029, -0.17), (0.029, -0.17), (0.04, -0.31), (-0.04, -0.31))], True)
        barrel = skia.Path()
        barrel.moveTo(-0.044, -0.34)
        barrel.lineTo(0.044, -0.34)
        barrel.cubicTo(0.05, -0.55, 0.046, -0.75, 0.03, -0.9)
        barrel.quadTo(0.0, -0.94, -0.03, -0.9)
        barrel.cubicTo(-0.046, -0.75, -0.05, -0.55, -0.044, -0.34)
        band, ring, clip = skia.Path(), skia.Path(), skia.Path()
        band.addRect(skia.Rect.MakeLTRB(-0.046, -0.345, 0.046, -0.305))
        ring.addRect(skia.Rect.MakeLTRB(-0.043, -0.74, 0.043, -0.725))
        clip.addRoundRect(skia.Rect.MakeLTRB(0.016, -0.73, 0.031, -0.46), 0.007, 0.007)
        self._parts = ((nib, steel), (grip, lacquer), (barrel, lacquer), (band, steel), (ring, steel), (clip, steel))
        self._silhouette = skia.Path()
        for part in (nib, grip, band, barrel):
            self._silhouette.addPath(part)

    @staticmethod
    def _sheen(half, colors):
        return skia.GradientShader.MakeLinear([skia.Point(-half, 0.0), skia.Point(half, 0.0)],
                                              [skia.ColorSetRGB(*rgb) for rgb in colors], [0.0, 0.2, 0.38, 0.65, 1.0])

    def _circle(self, canvas, x, y, r, rgb, alpha):
        self._dot.setColor(skia.ColorSetARGB(round(255 * max(0.0, min(1.0, alpha))), *rgb))
        canvas.drawCircle(x, y, r, self._dot)

    def write(self, canvas, glyph: Strokes, p: float, rgb, alpha: float, gloss: float):
        """The part of a glyph the pen has covered, in glyph em coordinates, with the wet bead under the tip."""
        path, tip = glyph.partial(p)
        canvas.save()
        canvas.clipPath(glyph.outline, True)
        self._pen.setStrokeWidth(glyph.width)
        self._pen.setColor(skia.ColorSetARGB(round(255 * alpha), *rgb))
        canvas.drawPath(path, self._pen)
        canvas.restore()
        self._circle(canvas, tip[0], tip[1], 0.028 + 0.012 * gloss, rgb, alpha)
        self._circle(canvas, tip[0] - 0.01, tip[1] - 0.012, 0.01 * gloss, (255, 255, 255), 0.85 * alpha)

    def pool(self, canvas, glyph: Strokes, amount: float, rgb, alpha: float):
        """Where the pen lingered, ink gathers at the end of the stroke."""
        x, y = glyph.lines[-1][-1]
        self._circle(canvas, x, y, 0.34 * glyph.width + 0.012 * amount, rgb, alpha)  # a swelling, not a full stop

    def drip(self, canvas, glyph: Strokes, u: float, amount: float, rgb, alpha: float):
        """A drop that runs down from the lowest point of the glyph and stops, `u` seconds after it was written."""
        if u <= 0.0 or amount <= 0.0:
            return
        x, y = max((point for line in glyph.lines for point in line), key=lambda point: point[1])
        run = 1.0 - (1.0 - min(1.0, u / 1.6)) ** 3
        end = y + 0.26 * amount * run
        self._pen.setStrokeWidth(0.026)
        self._pen.setColor(skia.ColorSetARGB(round(235 * alpha), *rgb))
        canvas.drawLine(x, y, x, end, self._pen)
        self._circle(canvas, x, end, 0.027 + 0.012 * run, rgb, alpha)
        self._circle(canvas, x - 0.009, end - 0.009, 0.008, (255, 255, 255), 0.6 * alpha)

    def splatter(self, canvas, x, y, size, u: float, amount: float, rgb, seed: int):
        """Droplets thrown where a strong word begins; they land at once and stay. Pixel coordinates."""
        if u <= 0.0 or amount <= 0.0:
            return
        land = smoothstep(min(1.0, u / 0.1))
        for n in range(round(3 + 9 * amount)):
            a, b, c = (hash01(seed, n, salt) for salt in (91, 92, 93))
            angle = math.pi * (0.45 + 1.1 * a)  # thrown backwards, away from where the word is going
            reach = size * (0.12 + 0.45 * b) * land
            self._circle(canvas, x + math.cos(angle) * reach, y + math.sin(angle) * reach * 0.9,
                         size * (0.008 + 0.03 * c * c) * amount ** 0.5, rgb, 0.85)

    def nib(self, canvas, x, y, size, alpha: float, lift: float = 0.0):
        """A fountain pen with its tip at (x, y), leaning right; `lift` is how far off the paper it is, in `size` units.
        Pixel coordinates."""
        if alpha <= 0.01:
            return
        canvas.save()
        canvas.translate(x, y)
        canvas.scale(size, size)
        self._nib_shadow.setColor(skia.ColorSetARGB(round(55 * alpha), 0, 0, 0))
        self._nib_shadow.setMaskFilter(self._blur(1.5))
        canvas.save()
        canvas.translate(0.02 + 0.3 * lift, 0.015 + lift)  # the shadow stays on the paper while the pen rises
        canvas.rotate(48.0)
        canvas.drawPath(self._silhouette, self._nib_shadow)
        canvas.restore()
        canvas.rotate(38.0)
        for part, shader in self._parts:
            self._metal.setShader(shader)
            self._metal.setAlphaf(alpha)
            canvas.drawPath(part, self._metal)
        self._nib.setColor(skia.ColorSetARGB(round(210 * alpha), 44, 34, 18))  # slit and breather hole
        canvas.drawRect(skia.Rect.MakeLTRB(-0.0025, -0.11, 0.0025, -0.008), self._nib)
        canvas.drawCircle(0.0, -0.115, 0.008, self._nib)
        self._nib.setColor(skia.ColorSetARGB(round(90 * alpha), 255, 255, 255))  # specular line
        canvas.drawRoundRect(skia.Rect.MakeLTRB(-0.022, -0.86, -0.012, -0.37), 0.005, 0.005, self._nib)
        canvas.restore()
