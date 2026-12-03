"""The room behind the strips (slow low-poly paper facets, out of focus) and the chorus paper wave."""
import math

import numpy as np
import skia

from marea.wordfx._math import lerp_rgb

SEED = 2718


class Facets:
    """Two layers of facets baked once at quarter resolution (blur included); each frame only drifts them."""

    def __init__(self, size, colors, light, still: bool, shade=(0.74, 0.62)):
        self.w, self.h = size
        self.still = still
        rng = np.random.default_rng(SEED)
        w, h = max(8, round(self.w * 0.3)), max(8, round(self.h * 0.3))
        base = colors[0]
        tints = [lerp_rgb(color, (0, 0, 0), shade[1]) for color in colors]  # shade: how far (base, facets) darken
        self._far = self._bake(rng, (w, h), lerp_rgb(base, (0, 0, 0), shade[0]), tints, light, cell=min(w, h) / 3.2, keep=1.0, alpha=255, sigma=w * 0.022)
        self._near = self._bake(rng, (w, h), None, [lerp_rgb(c, (255, 255, 255), 0.1) for c in colors], light,
                                cell=min(w, h) / 2.0, keep=0.22, alpha=70, sigma=w * 0.05)
        self._sampling = skia.SamplingOptions(skia.FilterMode.kLinear)
        self._rect = skia.Rect.MakeLTRB(-0.09 * self.w, -0.09 * self.h, 1.09 * self.w, 1.09 * self.h)

    @staticmethod
    def _bake(rng, size, base, tints, light, *, cell, keep, alpha, sigma):
        w, h = size
        cols, rows = int(w / cell) + 3, int(h / cell) + 3
        xs = (np.arange(cols) - 1) * cell + rng.uniform(-0.36, 0.36, (rows, cols)) * cell
        ys = (np.arange(rows)[:, None] - 1) * cell + rng.uniform(-0.36, 0.36, (rows, cols)) * cell
        surface = skia.Surface(w, h)
        canvas = surface.getCanvas()
        canvas.clear(skia.ColorTRANSPARENT if base is None else skia.ColorSetRGB(*base))
        paint = skia.Paint(AntiAlias=True)
        for r in range(rows - 1):
            for c in range(cols - 1):
                quad = ((r, c), (r, c + 1), (r + 1, c + 1), (r + 1, c))
                split = ((0, 1, 2), (0, 2, 3)) if (r + c) % 2 else ((0, 1, 3), (1, 2, 3))
                for triangle in split:
                    if rng.random() > keep:
                        continue
                    tint = tints[int(rng.integers(len(tints)))]
                    # each facet leans its own way; the single light decides how bright it reads
                    lean = rng.uniform(-0.5, 0.5, 2)
                    lit = float(-lean[0] * light[0] - lean[1] * light[1])
                    rgb = lerp_rgb(tint, (255, 255, 255) if lit > 0 else (0, 0, 0), min(0.2, abs(lit) * 0.36))
                    paint.setColor(skia.ColorSetARGB(alpha, *rgb))
                    path = skia.Path()
                    path.addPoly([skia.Point(float(xs[quad[i]]), float(ys[quad[i]])) for i in triangle], True)
                    canvas.drawPath(path, paint)
        out = skia.Surface(w, h)
        out.getCanvas().drawImage(surface.makeImageSnapshot(), 0, 0, skia.SamplingOptions(skia.FilterMode.kLinear),
                                  skia.Paint(ImageFilter=skia.ImageFilters.Blur(sigma, sigma, skia.TileMode.kClamp)))
        return out.makeImageSnapshot()

    def draw(self, canvas, t: float):
        t = 0.0 if self.still else t
        for image, speed, travel in ((self._far, 1.0, 0.022), (self._near, 1.7, 0.05)):
            canvas.save()
            canvas.translate(self.w / 2 + travel * self.w * math.sin(0.11 * speed * t),
                             self.h / 2 + travel * self.h * math.sin(0.083 * speed * t + 1.7))
            canvas.rotate(1.3 * math.sin(0.057 * speed * t + 0.6))
            canvas.translate(-self.w / 2, -self.h / 2)
            canvas.drawImageRect(image, self._rect, self._sampling)
            canvas.restore()


class Wave:
    """The chorus moment: a band of accordion pleats of paper crossing the frame."""

    PLEATS, STEPS = 14, 10

    def __init__(self, size, paper_rgb, tint_rgb, sheet_paint):
        self.w, self.h = size
        self.band = 0.95 * self.w
        self._tones = (lerp_rgb(paper_rgb, (255, 255, 255), 0.25), lerp_rgb(paper_rgb, tint_rgb, 0.16))
        self._fold = skia.Paint(AntiAlias=True)
        self._paint = skia.Paint(AntiAlias=True)
        self._line = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=max(1.0, 0.003 * min(size)))
        self._sheet = sheet_paint
        self._path = skia.Path()

    def _edge(self, x0, k, y, p):
        width = self.band / self.PLEATS
        return x0 + k * width + 0.45 * width * math.sin(5.2 * y / self.h + 0.55 * k + 9.0 * p) + 0.12 * self.w * (0.5 - y / self.h)

    def _pleat(self, path, x0, k, ys, p, start):
        """Outline of pleat `k`, from the fraction `start` of its width to its right edge."""
        path.rewind()
        for n, y in enumerate(ys):
            left = self._edge(x0, k, y, p)
            x = left + start * (self._edge(x0, k + 1, y, p) - left)
            path.lineTo(x, y) if n else path.moveTo(x, y)
        for y in reversed(ys):
            path.lineTo(self._edge(x0, k + 1, y, p) + 1.0, y)
        path.close()

    def draw(self, canvas, progress: float):
        """`progress` 0..1: from fully off the left edge to fully off the right one."""
        if not 0.0 < progress < 1.0:
            return
        eased = progress * progress * (3.0 - 2.0 * progress)
        margin = 0.2 * self.w
        x0 = -self.band - margin + eased * (self.w + self.band + 2 * margin)
        ys = [self.h * (j / self.STEPS * 1.04 - 0.02) for j in range(self.STEPS + 1)]
        for k in range(self.PLEATS):
            path = self._path
            self._pleat(path, x0, k, ys, progress, 0.0)
            body = math.sin(math.pi * (k + 0.5) / self.PLEATS)  # the band thins out towards both ends
            self._paint.setColor(skia.ColorSetARGB(round(255 * min(1.0, body * 1.5)), *self._tones[k % 2]))
            canvas.drawPath(path, self._paint)
            if self._sheet is not None and body > 0.5:
                canvas.drawPath(path, self._sheet)
            for share, alpha in ((0.55, 26), (0.28, 38), (0.1, 48)):  # each pleat turns away from the light: stepped shade
                self._pleat(path, x0, k, ys, progress, 1.0 - share)
                self._fold.setColor(skia.ColorSetARGB(round(alpha * body), 30, 22, 40))
                canvas.drawPath(path, self._fold)
            self._pleat(path, x0, k, ys, progress, 0.0)
            self._line.setColor(skia.ColorSetARGB(round(150 * body), 255, 253, 248))
            canvas.drawPath(path, self._line)
