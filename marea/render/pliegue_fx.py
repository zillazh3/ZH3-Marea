"""WordFX categories spoken in paper: what a semantic word does inside its Pliegue panel.

Every pose is a pure function of the seconds since the word's onset and is back at rest within SETTLE_S, so each word is readable
shortly after it becomes active. Amplitude (`amp`) already carries global intensity, hero/subtle and chorus damping. The showy
part (particles, the origami bird) is only for a line's hero; particles are closed-form too: no state is kept between frames.
"""
import math

import skia

from marea.engine.curves import smoothstep
from marea.wordfx.anim import hash01

SETTLE_S = 1.0
PARTICLE_S = 1.6  # the longest any particle or the bird stays after the onset
SUBTLE = 0.35  # amplitude of every semantic word that is not its line's hero
BEHAVIORS = {
    "water": "ripple",
    "fire": "burn", "anger": "burn",
    "air": "bird", "freedom": "bird",
    "sadness": "droop", "loss": "droop", "loneliness": "droop",
    "joy": "pop", "hope": "pop", "light": "pop", "spring": "pop", "summer": "pop",
    "fear": "crumple", "anguish": "crumple",
    "love": "hug", "tenderness": "hug", "desire": "hug",
}
GLYPH_LEVEL = {"ripple", "crumple", "droop"}


def behavior_of(categories) -> str | None:
    """The paper behavior of a word's first category that has one (categories come by priority); None = stays neutral."""
    for category in categories:
        found = BEHAVIORS.get(category.split(".")[0])
        if found:
            return found
    return None


def envelope(u: float) -> float:
    if u <= 0.0 or u >= SETTLE_S:
        return 0.0
    return smoothstep(u / 0.12) * (1.0 - smoothstep((u - 0.35) / (SETTLE_S - 0.35)))


def _arc(u: float) -> float:
    p = u / 0.9
    return math.sin(math.pi * p) if 0.0 < p < 1.0 else 0.0


def _impulse(v: float) -> float:
    """0 at rest, 1 at v = 1, then a soft tail: a kick that settles by itself."""
    return v * math.exp(1.0 - v) if v > 0.0 else 0.0


def word_pose(behavior, u: float, amp: float, size: float):
    """(dx, dy, degrees, scale_x, scale_y) of the whole word."""
    e = envelope(u) * amp
    if behavior == "bird":  # the word only rides the gust; the bird is the one that leaves
        arc = _arc(u) * amp
        return 0.14 * size * arc, -0.24 * size * arc, -5.0 * math.sin(2.0 * math.pi * min(1.0, u / 0.9)) * amp * (arc > 0), 1.0, 1.0
    if behavior == "droop":
        return 0.0, 0.05 * size * e, 2.0 * e, 1.0, 1.0
    if behavior == "pop":  # squash, spring up past its size, settle
        kick = _impulse(u / 0.14) * amp
        squash = 0.07 * math.exp(-((u - 0.03) / 0.035) ** 2) * amp
        grow = min(0.12, 0.085 * kick)  # the word spaces are the only room it has
        return 0.0, -0.12 * size * min(1.3, kick), 0.0, 1.0 + grow + squash, 1.0 + grow - squash
    if behavior == "hug":
        return 0.0, 0.0, 0.0, 1.0 - 0.05 * e, 1.0 + 0.04 * e
    if behavior == "burn":  # heat: a quick shiver of the whole word
        return 0.012 * size * math.sin(47.0 * u) * e, 0.0, 0.0, 1.0, 1.0 + 0.03 * math.sin(23.0 * u) * e
    return 0.0, 0.0, 0.0, 1.0, 1.0


def glyph_pose(behavior, u: float, amp: float, size: float, k: int, seed: int):
    """(dx, dy, degrees) of the k-th letter."""
    if behavior == "droop":  # the letters wilt one after another and straighten up again
        v = u - 0.07 * k
        e = smoothstep(max(0.0, min(1.0, v / 0.22))) * (1.0 - smoothstep(max(0.0, min(1.0, (u - 0.7) / 0.3)))) * amp
        return 0.0, 0.14 * size * e, (9.0 if k % 2 else 6.0) * e
    e = envelope(u) * amp
    if e <= 0.0:
        return 0.0, 0.0, 0.0
    if behavior == "ripple":  # a swell travelling through the word
        phase = 12.0 * u - 0.85 * k
        return 0.025 * size * e * math.cos(phase), 0.12 * size * e * math.sin(phase), 6.0 * e * math.cos(phase)
    if behavior == "crumple":  # tight jitter at 30 Hz that relaxes
        tick = int(u * 30.0)
        a, b, c = (hash01(seed, k * 131 + tick, salt) - 0.5 for salt in (1, 2, 3))
        return 0.10 * size * e * a, 0.10 * size * e * b, 18.0 * e * c
    return 0.0, 0.0, 0.0


def hug_fold(u: float, amp: float) -> float:
    """Extra fold (radians) of the panels next to a loved word: they close gently around it and reopen."""
    return 0.42 * _arc(u) * amp


def droop_level(u: float, amp: float) -> float:
    """Sag of the paper itself: comes in with the word and relaxes to nothing."""
    return envelope(u) * amp


class PaperFx:
    """Light, char, ripples and wrinkles drawn on the panel that holds the word. Paints are built once."""

    def __init__(self):
        unit = [(0, 0), (1, 0)]
        self._char = skia.Paint(Shader=skia.GradientShader.MakeLinear(unit, [skia.ColorSetARGB(255, 58, 30, 14),
                                                                              skia.ColorSetARGB(0, 120, 66, 30)]))
        self._ember = skia.Paint(Shader=skia.GradientShader.MakeLinear(
            unit, [skia.ColorSetARGB(255, 255, 150, 40), skia.ColorSetARGB(150, 235, 80, 20), skia.ColorSetARGB(0, 200, 40, 0)]))
        self._unit = skia.Rect.MakeWH(1, 1)
        self._soft = skia.Paint(AntiAlias=True)
        self._line = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style)
        self._band = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style)  # keeps a blur: never reused for sharp lines
        self._wash = skia.Paint()
        self._bit = skia.Paint(AntiAlias=True)
        self._glow = skia.Paint(AntiAlias=True, BlendMode=skia.BlendMode.kPlus)
        self._ring = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style)
        self._path = skia.Path()
        self._blurs = {}

    def blur(self, sigma: float):
        key = max(1, round(sigma))
        found = self._blurs.get(key)
        if found is None:
            found = self._blurs[key] = skia.MaskFilter.MakeBlur(skia.BlurStyle.kNormal_BlurStyle, key)
        return found

    def halo(self, canvas, rect, rgb, alpha: float, sigma: float):
        if alpha <= 0.01:
            return
        self._soft.setMaskFilter(self.blur(sigma))
        self._soft.setColor(skia.ColorSetARGB(min(255, round(255 * alpha)), *rgb))
        canvas.drawRoundRect(rect, rect.height() / 2, rect.height() / 2, self._soft)

    def _edges(self, canvas, paint, width, half, reach, alpha):
        paint.setAlphaf(min(1.0, alpha))
        for x, direction in ((0.0, 1.0), (width, -1.0)):
            canvas.save()
            canvas.translate(x, -half)
            canvas.scale(direction * reach, 2 * half)
            canvas.drawRect(self._unit, paint)
            canvas.restore()

    def under_text(self, canvas, behavior, width, half, size, word_rect, u, amp):
        e = envelope(u) * amp
        if behavior == "burn":  # the crease edges char and glow; the type stays intact above
            heat = smoothstep(u / 0.2)  # the char mark stays after the glow has gone
            flicker = 0.82 + 0.18 * math.sin(31.0 * u) * math.sin(13.0 * u + 1.0)
            self._edges(canvas, self._char, width, half, 0.40 * size, 0.62 * heat * min(1.0, amp + 0.25))
            self._edges(canvas, self._ember, width, half, 0.22 * size, 0.75 * e * flicker)
            self.halo(canvas, word_rect, (255, 140, 50), 0.55 * e * flicker, 0.3 * size)
        elif behavior == "pop":
            self.halo(canvas, word_rect, (255, 186, 92), 0.8 * e, 0.24 * size)
            if e > 0.01:  # warm rays opening from behind the word
                cx, cy = word_rect.centerX(), word_rect.centerY()
                self._ring.setStrokeWidth(0.05 * size)
                reach = smoothstep(min(1.0, u / 0.35))
                for n in range(10):
                    angle = n * math.pi / 5 + 0.3
                    c, d = math.cos(angle), math.sin(angle)
                    rx, ry = word_rect.width() / 2 + 0.2 * size, 0.55 * size
                    self._ring.setColor(skia.ColorSetARGB(round(190 * min(1.0, e)), 255, 176, 60))
                    canvas.drawLine(cx + c * rx * (0.7 + 0.5 * reach), cy + d * ry * (0.7 + 0.5 * reach),
                                    cx + c * (rx + 0.35 * size * reach), cy + d * (ry + 0.3 * size * reach), self._ring)
        elif behavior == "ripple" and u < PARTICLE_S:  # rings spreading on the paper from the word
            cx, cy = word_rect.centerX(), word_rect.centerY() + 0.25 * size
            for n in range(3):
                v = (u - 0.16 * n) / 0.9
                if 0.0 < v < 1.0:
                    rx = 0.3 * size + 2.4 * size * v
                    self._ring.setStrokeWidth(0.055 * size * (1.0 - v) + 1.0)
                    self._ring.setColor(skia.ColorSetARGB(round(200 * (1.0 - v) * min(1.0, amp)), 80, 150, 225))
                    canvas.drawOval(skia.Rect.MakeLTRB(cx - rx, cy - rx * 0.32, cx + rx, cy + rx * 0.32), self._ring)

    def over_text(self, canvas, behavior, width, half, size, u, amp):
        e = envelope(u) * amp
        if behavior == "droop":  # the paper loses its color while the word sags
            self._wash.setColor(skia.ColorSetARGB(round(80 * min(1.0, smoothstep(u / 0.25) * amp)), 96, 104, 118))
            canvas.drawRect(skia.Rect.MakeLTRB(0, -half, width, half), self._wash)
        if e <= 0.01:
            return
        if behavior == "ripple":
            self._band.setStrokeWidth(0.07 * size)
            self._band.setMaskFilter(self.blur(0.03 * size))
            for n in range(3):
                x = ((u * 1.25 + n / 3.0) % 1.0) * width
                self._band.setColor(skia.ColorSetARGB(round(95 * min(1.0, e)), 150, 205, 255))
                canvas.drawLine(x, -half * 0.94, x - 0.1 * size, half * 0.94, self._band)
        elif behavior == "crumple":  # irregular facets, each catching the light differently while the sheet is crumpled
            columns = max(3, round(width / (0.9 * size)))
            step = width / columns
            grid = [[(step * n + (hash01(int(width), n, row) - 0.5) * 0.7 * step * (0 < n < columns),
                      y + (hash01(int(width), n, row + 3) - 0.5) * 0.5 * half * (row == 1))
                     for n in range(columns + 1)] for row, y in enumerate((-half, 0.0, half))]
            for row in (0, 1):
                for n in range(columns):
                    lean = math.sin(n * 2.3 + row * 4.1 + int(u * 14.0) * 1.7)
                    self._bit.setColor(skia.ColorSetARGB(round(42 * min(1.0, e) * abs(lean)),
                                                         *((255, 252, 244) if lean > 0 else (36, 26, 18))))
                    self._polygon(canvas, (grid[row][n], grid[row][n + 1], grid[row + 1][n + 1], grid[row + 1][n]), self._bit)
            self._ring.setStrokeWidth(max(1.0, 0.01 * size))
            self._ring.setColor(skia.ColorSetARGB(round(48 * min(1.0, e)), 40, 28, 18))
            for n in range(1, columns):
                canvas.drawLine(*grid[0][n], *grid[1][n], self._ring)
                canvas.drawLine(*grid[1][n], *grid[2][n], self._ring)

    def _polygon(self, canvas, points, paint):
        path = self._path
        path.rewind()
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        path.close()
        canvas.drawPath(path, paint)

    # ---- particles (screen space, hero only) ----
    def particles(self, canvas, behavior, left, right, middle, size, u, amp, seed, colors):
        """`left`/`right`/`middle`: the word on screen. `colors`: cover colors for the confetti."""
        if not 0.0 < u < PARTICLE_S or amp <= 0.02:
            return
        draw = getattr(self, "_p_" + behavior, None) if behavior else None
        if draw is not None:
            draw(canvas, left, right, middle, size, u, min(1.3, amp), seed, colors)

    @staticmethod
    def _life(u, born, span):
        """(age 0..1, fade) of a particle born at `born` that lives `span`; None outside its life."""
        age = (u - born) / span
        if not 0.0 < age < 1.0:
            return None
        return age, min(1.0, age * 8.0) * (1.0 - smoothstep(max(0.0, (age - 0.6) / 0.4)))

    def _p_ripple(self, canvas, left, right, middle, size, u, amp, seed, colors):
        for n in range(round(22 * amp)):
            a, b, c = (hash01(seed, n, salt) for salt in (31, 32, 33))
            life = self._life(u, 0.35 * c, 0.75)
            if life is None:
                continue
            v = life[0] * 0.75
            x = left + (right - left) * a + (a - 0.5) * size * 2.2 * v
            y = middle - 0.3 * size - size * (3.6 + 2.4 * b) * v + size * 6.5 * v * v
            r = size * (0.03 + 0.045 * b)
            self._bit.setColor(skia.ColorSetARGB(round(235 * life[1]), 150, 205, 255))
            canvas.drawOval(skia.Rect.MakeLTRB(x - r, y - r * 1.5, x + r, y + r * 1.5), self._bit)
            self._bit.setColor(skia.ColorSetARGB(round(220 * life[1]), 255, 255, 255))
            canvas.drawCircle(x - r * 0.3, y - r * 0.5, r * 0.35, self._bit)

    def _p_burn(self, canvas, left, right, middle, size, u, amp, seed, colors):
        self._glow.setMaskFilter(self.blur(0.025 * size))
        for n in range(round(30 * amp)):
            a, b, c = (hash01(seed, n, salt) for salt in (41, 42, 43))
            life = self._life(u, 0.6 * c, 0.9)
            if life is None:
                continue
            v = life[0]
            x = left + (right - left) * a + size * 0.35 * math.sin(7.0 * v + b * 6.28) * v
            y = middle - 0.2 * size - size * (0.8 + 2.2 * b) * v
            r = size * (0.04 + 0.055 * c) * (1.0 - 0.55 * v)
            flicker = 0.7 + 0.3 * math.sin(40.0 * u + n)
            self._glow.setColor(skia.ColorSetARGB(round(255 * life[1] * flicker), 255, round(190 - 140 * v), 40))
            canvas.drawCircle(x, y, r * 1.7, self._glow)
            self._bit.setColor(skia.ColorSetARGB(round(240 * life[1] * flicker), 255, round(214 - 90 * v), 120))
            canvas.drawCircle(x, y, r * 0.55, self._bit)  # the hot core
            if n % 4 == 0:  # an ash flake tumbling up with the sparks
                w, h = r * 2.6, r * 2.0 * abs(math.cos(9.0 * u + b * 6.0)) + 1.0
                self._bit.setColor(skia.ColorSetARGB(round(190 * life[1]), 60, 44, 36))
                self._polygon(canvas, ((x - w, y), (x, y - h), (x + w, y + h * 0.4), (x, y + h)), self._bit)

    def _p_pop(self, canvas, left, right, middle, size, u, amp, seed, colors):
        center = (left + right) / 2
        tones = tuple(colors) + ((255, 196, 80), (255, 250, 240), (255, 120, 140))
        for n in range(round(36 * amp)):
            a, b, c = (hash01(seed, n, salt) for salt in (51, 52, 53))
            life = self._life(u, 0.06 * c, 1.15)
            if life is None:
                continue
            v = life[0] * 1.15
            angle = math.pi * (1.08 + 0.84 * a)  # upwards, fanned out
            speed = size * (4.2 + 4.2 * b)
            drag = (1.0 - math.exp(-3.0 * v)) / 3.0
            x = center + (a - 0.5) * (right - left) + math.cos(angle) * speed * drag + 0.12 * size * math.sin(11.0 * v + n) * v
            y = middle - 0.2 * size + math.sin(angle) * speed * drag + size * 2.3 * v * v
            w, h = size * (0.05 + 0.04 * c), size * (0.09 + 0.05 * c) * abs(math.cos(12.0 * v + b * 6.28)) + 1.0
            turn = 5.0 * v * (b - 0.5) + a * 6.28
            cos, sin = math.cos(turn), math.sin(turn)
            self._bit.setColor(skia.ColorSetARGB(round(255 * life[1]), *tones[n % len(tones)]))
            self._polygon(canvas, tuple((x + dx * cos - dy * sin, y + dx * sin + dy * cos)
                                        for dx, dy in ((-w, -h), (w, -h), (w, h), (-w, h))), self._bit)

    def _p_hug(self, canvas, left, right, middle, size, u, amp, seed, colors):
        for n in range(round(8 * amp)):
            a, b, c = (hash01(seed, n, salt) for salt in (61, 62, 63))
            life = self._life(u, 0.5 * c, 1.1)
            if life is None:
                continue
            v = life[0]
            x = left + (right - left) * a + size * 0.3 * math.sin(4.5 * v + b * 6.28)
            y = middle - 0.5 * size - size * (0.9 + 1.2 * b) * v
            r = size * (0.09 + 0.08 * c) * min(1.0, v * 6.0)
            sway = math.cos(5.0 * v + a * 6.28)
            # a folded heart: two halves, one catching the light
            for side, rgb in ((-1.0, (255, 112, 134)), (1.0, (206, 62, 96))):
                w = r * (0.55 + 0.45 * abs(sway)) * side
                path = self._path
                path.rewind()
                path.moveTo(x, y + r)
                path.cubicTo(x + w * 1.5, y + r * 0.1, x + w * 1.15, y - r * 1.05, x, y - r * 0.35)
                path.close()
                self._bit.setColor(skia.ColorSetARGB(round(245 * life[1]), *rgb))
                canvas.drawPath(path, self._bit)

    def _p_droop(self, canvas, left, right, middle, size, u, amp, seed, colors):
        for n in range(round(9 * amp)):
            a, b, c = (hash01(seed, n, salt) for salt in (71, 72, 73))
            life = self._life(u, 0.7 * c, 0.8)
            if life is None:
                continue
            v = life[0] * 0.8
            x = left + (right - left) * a
            y = middle + 0.35 * size + size * (0.4 * v + 3.4 * v * v)
            r = size * (0.045 + 0.04 * b)
            self._bit.setColor(skia.ColorSetARGB(round(220 * life[1]), 122, 156, 205))
            path = self._path
            path.rewind()
            path.moveTo(x, y - r * 3.0)
            path.quadTo(x + r * 1.5, y, x, y + r)
            path.quadTo(x - r * 1.5, y, x, y - r * 3.0)
            path.close()
            canvas.drawPath(path, self._bit)

    def _p_bird(self, canvas, left, right, middle, size, u, amp, seed, colors):
        """An origami bird unfolds out of the word, flaps along a rising arc and leaves."""
        start, span = 0.08, PARTICLE_S - 0.1
        v = (u - start) / span
        if not 0.0 < v < 1.0:
            return
        side = 1.0 if hash01(seed, 81) > 0.4 else -1.0
        p0 = ((left + right) / 2, middle - 0.4 * size)
        p1 = (p0[0] - side * 1.6 * size, p0[1] - 3.4 * size * amp)
        p2 = (p0[0] + side * 7.5 * size * amp, p0[1] - 4.6 * size * amp)
        t = v * v * (1.6 - 0.6 * v)  # slow take-off, then away
        x, y = ((1 - t) ** 2 * a + 2 * (1 - t) * t * b + t * t * c for a, b, c in zip(p0, p1, p2))
        dx, dy = (2 * (1 - t) * (b - a) + 2 * t * (c - b) for a, b, c in zip(p0, p1, p2))
        r = size * (0.2 + 0.72 * smoothstep(min(1.0, v * 4.0))) * (1.0 - 0.35 * smoothstep(max(0.0, (v - 0.6) / 0.4)))
        alpha = 1.0 - smoothstep(max(0.0, (v - 0.82) / 0.18))
        flap = math.sin(17.0 * u)
        canvas.save()
        canvas.translate(x, y)
        canvas.rotate(max(-35.0, min(35.0, math.degrees(math.atan2(dy, abs(dx) + 1e-6)) * 0.6)) * side)
        canvas.scale(side, 1.0)
        for points, rgb in (
                (((-0.1, 0.0), (0.15, -1.05 * flap - 0.1), (0.42, 0.02)), (196, 204, 222)),  # far wing
                (((-0.85, -0.42), (-0.2, 0.12), (0.5, 0.05)), (226, 230, 242)),  # tail and body
                (((-0.2, 0.12), (0.5, 0.05), (0.12, 0.34)), (188, 196, 216)),
                (((0.35, 0.06), (0.92, -0.5), (0.6, 0.02)), (240, 242, 250)),  # neck
                (((0.92, -0.5), (1.18, -0.4), (0.86, -0.34)), (214, 220, 236)),  # head
                (((-0.3, 0.04), (-0.12, -1.2 * flap + 0.05), (0.34, 0.08)), (252, 250, 246))):  # near wing
            self._bit.setColor(skia.ColorSetARGB(round(255 * alpha), *rgb))
            self._polygon(canvas, tuple((px * r, py * r) for px, py in points), self._bit)
        canvas.restore()
