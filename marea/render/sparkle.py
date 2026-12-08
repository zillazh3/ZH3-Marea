"""The small light that rides the leading edge of the karaoke fill. A pure function of the song time, so preview, seeks, loops
and export all draw the same thing."""
import colorsys
import math

import skia

from marea.engine.curves import clamp01, smoothstep
from marea.wordfx.anim import noise1

FADE_IN_S, FADE_OUT_S = 0.10, 0.18
CORE_EM = 0.055  # radius of the white core (about 4 px on 1080p lyrics)
DIE_BLOOM = 0.5  # how much it swells while it fades out
FLICKER, FLICKER_HZ = 0.12, 4.0
TRAIL_S = 0.5  # seconds of fill the double trail covers, so its length follows the fill speed
STRAND_APART_EM, STRAND_WAVE_EM, WAVE_LEN_EM, WAVE_HZ = 0.14, 0.06, 1.1, 0.8  # how the two strands drift from a straight line
STRAND_STEPS = 16


def life(t: float, begin: float, end: float) -> tuple[float, float]:
    """(alpha, swell) of the sparkle of a word whose light stays from `begin` to `end`; alpha 0 outside it and its fade."""
    if t <= begin or t >= end + FADE_OUT_S:
        return 0.0, 1.0
    alpha = smoothstep((t - begin) / FADE_IN_S)
    if t <= end:
        return alpha, 1.0
    k = (t - end) / FADE_OUT_S
    return alpha * (1.0 - smoothstep(k)), 1.0 + DIE_BLOOM * k


def front_at(parts, widths, t: float) -> float:
    """0..1 of the word's width already sung at `t`: the same linear fill the engine gives each syllable or letter."""
    total = sum(widths)
    if total <= 0.0:
        return 0.0
    return sum(w * (clamp01((t - u.b) / (u.e - u.b)) if u.e > u.b else float(t >= u.b)) for u, w in zip(parts, widths)) / total


def edge_x(x: float, width: float, front: float, band: float) -> float:
    """Middle of the wipe's soft edge (see Scene._wipe): where the fill visibly is."""
    return x + front * (width + band) - band / 2


def soft_color(tint) -> tuple[int, int, int]:
    """The glow tint with its hue brought out, so the light still reads over white letters. A gray tint stays gray."""
    h, s, _ = colorsys.rgb_to_hsv(*(c / 255 for c in tint))
    return tuple(round(c * 255) for c in colorsys.hsv_to_rgb(h, min(0.7, s * 3.0), 1.0))


def strand_y(y: float, x: float, along: float, side: int, size: float, t: float) -> float:
    """Height of one of the two strands at `x`, `along` 0 (the head, where both meet) .. 1 (the tip). The wave is fixed to the
    text, so the strands read as the path the light left, and sways slowly."""
    wave = math.sin(2 * math.pi * (x / (WAVE_LEN_EM * size) + WAVE_HZ * t) + side * 1.9)
    return y + smoothstep(along * 2.5) * size * (side * STRAND_APART_EM + STRAND_WAVE_EM * wave)


def _strand(canvas, back: float, head: float, y: float, side: int, size: float, t: float, half: float, blur: float, rgb,
            alpha: float) -> None:
    """A soft tapered ribbon from `head` (full) to `back` (nothing)."""
    if alpha <= 0.004:
        return
    points = []
    for i in range(STRAND_STEPS + 1):
        along = i / STRAND_STEPS
        x = head + (back - head) * along
        points.append((x, strand_y(y, x, along, side, size, t), half * (1.0 - along) ** 0.7))
    path = skia.Path()
    path.moveTo(points[0][0], points[0][1] - points[0][2])
    for x, py, w in points[1:]:
        path.lineTo(x, py - w)
    for x, py, w in reversed(points):
        path.lineTo(x, py + w)
    path.close()
    colors = [skia.ColorSetARGB(round(255 * min(1.0, alpha * a)), *rgb) for a in (0.0, 0.5, 1.0)]
    canvas.drawPath(path, skia.Paint(AntiAlias=True, MaskFilter=skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, blur),
                                     Shader=skia.GradientShader.MakeLinear([(back, y), (head, y)], colors, [0.0, 0.45, 1.0])))


def _dot(canvas, x: float, y: float, radius: float, rgb, alpha: float, stops, blend=skia.BlendMode.kPlus) -> None:
    if alpha <= 0.004 or radius <= 0.0:
        return
    colors = [skia.ColorSetARGB(round(255 * min(1.0, alpha * a)), *rgb) for _, a in stops]
    paint = skia.Paint(AntiAlias=True, BlendMode=blend,
                       Shader=skia.GradientShader.MakeRadial((x, y), radius, colors, [p for p, _ in stops]))
    canvas.drawCircle(x, y, radius, paint)


def draw(canvas, parts, widths, x: float, y: float, size: float, band: float, begin: float, end: float, t: float, tint,
         alpha: float, scale: float = 1.0, tail: bool = True, calm: bool = False) -> None:
    """`x`: left of the word; `y`: height of the light; `band`: px of the wipe's soft edge; `end`: when the light leaves the word.
    `calm` (reduced motion): no flicker and no tail."""
    a, swell = life(t, begin, end)
    a *= alpha
    if a <= 0.004:
        return
    if not calm:
        a *= 1.0 + FLICKER * noise1(int(begin * 1000), t * FLICKER_HZ)
    total = sum(widths)
    head = edge_x(x, total, front_at(parts, widths, t), band)
    radius = CORE_EM * size * scale * swell
    colour = soft_color(tint)
    if tail and not calm:  # standing still the strands fold into the head
        back = edge_x(x, total, front_at(parts, widths, max(begin, t - TRAIL_S)), band)
        if head - back > 1.0:
            for side in (-1, 1):
                _strand(canvas, back, head, y, side, size, t, radius * 1.1, radius * 0.7, colour, a * 1.1)
                _strand(canvas, back, head, y, side, size, t, radius * 0.45, radius * 0.4, (255, 255, 255), a * 0.75)
    _dot(canvas, head, y, radius * 6.0, colour, a * 0.4, ((0.0, 1.0), (0.3, 0.5), (1.0, 0.0)), skia.BlendMode.kSrcOver)
    _dot(canvas, head, y, radius * 3.0, (255, 255, 255), a * 0.6, ((0.0, 1.0), (0.3, 0.55), (1.0, 0.0)))
