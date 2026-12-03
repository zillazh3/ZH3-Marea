"""A word that breaks: the paper tears in jerks, syllable by syllable, while it is sung and, when it ends, the pieces fly off,
leaving a hole.

The geometry is built once from the layout (jagged edges in the spaces around the word, cuts between its letters so no glyph is
split). Everything after that is a closed-form function of the song time, so seeking and export match.
"""
import math

import skia

from marea.engine.curves import smoothstep
from marea.wordfx._math import lerp_rgb
from marea.wordfx.anim import hash01

DELAY_S = 0.08  # after the word ends, so it has been read
FLY_S = 1.5
FADE_S = 0.5
BURST_S = 0.08  # how fast the paper gives way at each jerk
SHED_S = 0.5  # how long the fibres of one jerk fall
STEPS = 14


def _smooth(v):
    return smoothstep(max(0.0, min(1.0, v)))


class Tear:
    """`cuts`: x of every tear line, left to right, in strip coordinates; the first and last bound the word, the others are
    (x, clearance) gaps between its letters."""

    def __init__(self, word, row, left, right, inner, half, size, seed):
        self.word, self.row, self.size, self.seed = word, row, size, seed
        self.left, self.right = left, right
        self.start = word.begin
        self.time = word.end + DELAY_S
        self.jerks = self._jerks(word, seed)
        top, bottom = -half - 0.06 * size, half + 0.06 * size
        # outer tears are ragged; inner ones only as wild as the space between the two letters allows
        lines = ([self._line(left, top, bottom, 0.055 * size, 0)]
                 + [self._line(x, top, bottom, min(0.04 * size, 0.45 * room), 1 + i) for i, (x, room) in enumerate(inner)]
                 + [self._line(right, top, bottom, 0.055 * size, 9)])
        self.lines = lines
        sides = [[(x, max(-half, min(half, y))) for x, y in line] for line in lines]
        self.paths = [self._shard(a, b, half, 20 + i) for i, (a, b) in enumerate(zip(sides, sides[1:]))]
        self.rips = [(self._open(a), self._open(b)) for a, b in zip(sides, sides[1:])]
        self.centers = [((a[0][0] + a[-1][0] + b[0][0] + b[-1][0]) / 4, 0.0) for a, b in zip(lines, lines[1:])]
        self.hole = self._polygon(lines[0] + lines[-1][::-1])
        self.edges = [self._open(lines[0]), self._open(lines[-1])]

    @staticmethod
    def _jerks(word, seed):
        """((time, next time, share of the tear), ...): one jerk per syllable, as big as the time the syllable lasts; a long
        single syllable gets two more of its own."""
        length = word.end - word.begin
        last = max(word.begin, word.end - BURST_S)
        onsets = [begin for _, begin, _ in word.syllables] or [word.begin]
        if len(onsets) < 2 and length > 0.35:
            onsets += [word.begin + length * (share + 0.12 * (hash01(seed, 5, n) - 0.5)) for n, share in enumerate((0.4, 0.72))]
        onsets = [word.begin] + sorted(min(onset, last) for onset in onsets[1:])
        return tuple((a, b, (b - a) / length) for a, b in zip(onsets, onsets[1:] + [word.end]))

    def progress(self, t):
        """0..1 of the tear: half of each syllable's share gives way at its onset, the rest creeps while it is held."""
        total = 0.0
        for onset, after, share in self.jerks:
            if t > onset:
                total += share * 0.5 * (_smooth((t - onset) / BURST_S) + min(1.0, (t - onset) / max(0.01, after - onset)))
        return min(1.0, total)

    def _line(self, x, top, bottom, amplitude, salt):
        points = []
        for n in range(STEPS + 1):
            wobble = 0.0 if n in (0, STEPS) else (hash01(self.seed, salt * 100 + n) - 0.5) * 2.0 * amplitude
            points.append((x + wobble, top + (bottom - top) * n / STEPS))
        return points

    def _shard(self, a, b, half, salt):
        def edge(x0, x1, y, row):
            return [(x0 + (x1 - x0) * n / 7, y + (hash01(self.seed, salt, row * 10 + n) - 0.5) * 0.07 * self.size)
                    for n in range(1, 7)]
        return self._polygon(edge(a[0][0], b[0][0], -half, 1) + b + edge(b[-1][0], a[-1][0], half, 2) + a[::-1])

    @staticmethod
    def _polygon(points):
        path = skia.Path()
        path.addPoly([skia.Point(*p) for p in points], True)
        return path

    @staticmethod
    def _open(points):
        path = skia.Path()
        path.addPoly([skia.Point(*p) for p in points], False)
        return path

    def slit(self, t):
        """The tear lines as far as they have opened at `t` (before the pieces leave), or () if the paper is still whole."""
        if not self.start < t < self.time:
            return ()
        progress = self.progress(t)
        paths = []
        for n, line in enumerate(self.lines):
            # the outer tears open first; the cuts between letters only give way in the last third
            outer = n in (0, len(self.lines) - 1)
            reach = (progress if outer else max(0.0, (progress - 0.66) / 0.34)) * STEPS
            if reach <= 0.0:
                continue
            whole = int(reach)
            points = line[:whole + 1]
            if whole < STEPS:
                (x0, y0), (x1, y1), f = line[whole], line[whole + 1], reach - whole
                points = points + [(x0 + (x1 - x0) * f, y0 + (y1 - y0) * f)]
            if n % 2:  # every other tear runs from the bottom up
                top, bottom = line[0][1], line[-1][1]
                points = [(x, top + bottom - y) for x, y in points]
            paths.append(self._open(points))
        return paths

    def torn(self, t):
        return t >= self.time

    def flying(self, t):
        return self.time <= t < self.time + FLY_S

    def motion(self, i, u, strength):
        """(dx, dy, degrees, scale, flip, alpha) of piece `i`, `u` seconds after it let go. `flip` < 0 shows its back."""
        size = self.size
        middle = (self.left + self.right) / 2
        away = -1.0 if self.centers[i][0] < middle else 1.0
        if len(self.paths) == 1:
            away = 1.0 if hash01(self.seed, 3) > 0.5 else -1.0
        a, b, c = (hash01(self.seed, i, salt) for salt in (11, 12, 13))
        push = 1.0 - math.exp(-4.0 * u)  # a quick snap away, then the air takes over
        dx = away * size * strength * (0.35 * push + (0.9 + 0.7 * a) * u * u) + 0.22 * size * math.sin((5.0 + 3.0 * b) * u) * u
        dy = -size * strength * (0.45 * push + (1.5 + 0.8 * b) * u - (0.75 + 0.4 * c) * u * u)
        degrees = away * strength * (14.0 * push + (55.0 + 70.0 * c) * u) + 9.0 * math.sin(8.0 * u + a * 6.0) * min(1.0, u * 3)
        flip = math.cos((3.6 + 3.2 * a) * max(0.0, u - 0.12))
        scale = 1.0 + (0.16 + 0.22 * b) * u
        alpha = 1.0 - _smooth((u - (FLY_S - FADE_S)) / FADE_S)
        return dx, dy, degrees, scale, flip, alpha


class TearPainter:
    """Draws slits, hole edges, flying pieces and crumbs. Paints are built once."""

    def __init__(self, paper_rgb, ink_rgb, face, blur):
        self._face = face
        self._fibre_rgb = lerp_rgb(paper_rgb, (255, 255, 255), 0.75)
        self._back = skia.Paint(AntiAlias=True, Color=skia.ColorSetRGB(*(round(c * k) for c, k in zip(paper_rgb, (0.88, 0.85, 0.80)))))
        self._gap = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, Color=skia.ColorSetARGB(215, *ink_rgb))
        self._fibre = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, Color=skia.ColorSetARGB(245, *self._fibre_rgb),
                                 PathEffect=skia.DiscretePathEffect.Make(6.0, 1.8, 7))
        self._shadow = skia.Paint(AntiAlias=True)
        self._crumb = skia.Paint(AntiAlias=True)
        self._ink = skia.Paint(AntiAlias=True)
        self._layer = skia.Paint()
        self._blur = blur
        self._path = skia.Path()

    def slits(self, canvas, tear, t):
        """In strip coordinates: a dark gap with a torn white lip, growing while the word is sung."""
        progress = tear.progress(t)
        for path in tear.slit(t):  # the gap widens as the tension builds
            self._fibre.setStrokeWidth(max(1.4, 0.045 * tear.size * (0.5 + progress)))
            canvas.drawPath(path, self._fibre)
            self._gap.setStrokeWidth(max(1.0, 0.018 * tear.size * (0.4 + 1.6 * progress)))
            canvas.drawPath(path, self._gap)

    def hole_edges(self, canvas, tear):
        self._fibre.setStrokeWidth(max(1.6, 0.055 * tear.size))
        for path in tear.edges:
            canvas.drawPath(path, self._fibre)

    def pieces(self, canvas, tear, t, strength, origin_x, origin_y, letters, ink_rgb, sheet):
        """In screen coordinates; `origin` is the strip's flat (0, 0). `letters`: [(strip x of the blob's panel, blob)]."""
        u = t - tear.time
        size = tear.size
        for i, path in enumerate(tear.paths):
            dx, dy, degrees, scale, flip, alpha = tear.motion(i, u, strength)
            if alpha <= 0.003:
                continue
            cx, cy = tear.centers[i]
            squash = math.copysign(max(0.1, abs(flip)), flip)
            canvas.save()
            canvas.translate(origin_x + cx + dx, origin_y + cy + dy)
            canvas.rotate(degrees)
            canvas.scale(scale, scale * squash)
            canvas.translate(-cx, -cy)
            if alpha < 0.997:
                self._layer.setAlphaf(alpha)
                canvas.saveLayer(path.getBounds().makeOutset(size, size), self._layer)
            lift = min(1.0, u * 2.5)
            self._shadow.setColor(skia.ColorSetARGB(round(85 - 30 * lift), 0, 0, 0))
            self._shadow.setMaskFilter(self._blur((0.06 + 0.12 * lift) * size))
            canvas.save()
            canvas.translate(0.1 * size * lift, (0.08 + 0.3 * lift) * size / (squash or 1.0))
            canvas.drawPath(path, self._shadow)
            canvas.restore()
            front = squash > 0
            canvas.drawPath(path, self._face if front else self._back)
            canvas.save()
            canvas.clipPath(path, True)
            self._ink.setColor(skia.ColorSetRGB(*ink_rgb))
            if not front:  # the back: the ink only shows through the paper
                self._ink.setAlphaf(0.2)
            for x, blob in letters:
                canvas.drawTextBlob(blob, x, 0, self._ink)
            if sheet is not None:
                canvas.drawPath(path, sheet)
            canvas.restore()
            self._fibre.setStrokeWidth(max(1.2, 0.028 * size))
            for rip in tear.rips[i]:  # white fibres only where the paper tore
                canvas.drawPath(rip, self._fibre)
            if alpha < 0.997:
                canvas.restore()
            canvas.restore()
        self._crumbs(canvas, tear, u, strength, origin_x, origin_y)

    def shed(self, canvas, tear, t, origin_x, origin_y):
        """A few fibres drop at every jerk of the tear."""
        size, seed = tear.size, tear.seed
        for j, (onset, _, _) in enumerate(tear.jerks):
            u = t - onset
            if not 0.0 < u < SHED_S:
                continue
            for n in range(5):
                a, b, c = (hash01(seed, 100 + j * 10 + n, salt) for salt in (21, 22, 23))
                x = origin_x + (tear.left if n % 2 else tear.right) + (a - 0.5) * 1.4 * size * u
                y = origin_y + (b - 0.5) * size + size * (-0.5 * u + 2.8 * u * u)
                self._flake(canvas, x, y, (0.02 + 0.03 * c) * size, 9.0 * u + a * 6.0, 1.0 - _smooth((u - 0.3) / 0.2))

    def _crumbs(self, canvas, tear, u, strength, origin_x, origin_y):
        if u > 0.9:
            return
        size, seed = tear.size, tear.seed
        for n in range(14):
            a, b, c = (hash01(seed, n, salt) for salt in (21, 22, 23))
            x = origin_x + (tear.left if n % 2 else tear.right) + (a - 0.5) * 3.2 * size * u * strength
            y = origin_y + (b - 0.5) * size + size * strength * (-(1.0 + 1.6 * c) * u + 2.6 * u * u)
            turn = 9.0 * u * (a - 0.5) * 6.0 + a * 6.0
            self._flake(canvas, x, y, (0.025 + 0.04 * c) * size, turn, 1.0 - _smooth((u - 0.5) / 0.4))

    def _flake(self, canvas, x, y, r, turn, alpha):
        path = self._path
        path.rewind()
        for k in range(3):
            angle = turn + k * 2.094
            point = (x + r * math.cos(angle), y + r * math.sin(angle))
            path.lineTo(*point) if k else path.moveTo(*point)
        path.close()
        self._crumb.setColor(skia.ColorSetARGB(round(255 * alpha), *self._fibre_rgb))
        canvas.drawPath(path, self._crumb)
