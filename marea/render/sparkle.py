"""Two soft trails of light that ride the karaoke fill through a word, brightest at the front. A pure function of the song time,
so preview, seeks, loops and export all draw the same thing."""
import colorsys
import math

import skia

from marea.engine.curves import clamp01, smoothstep

FADE_IN_S, FADE_OUT_S = 0.14, 0.30
TRAIL_S = 0.5  # seconds of fill each trail covers, so its length follows the fill speed
SMOOTH_S = 0.2  # the motion is averaged over this long around the instant: speed changes and pauses ease instead of stepping
WIDTH_EM = 0.055  # half width of the coloured ribbon (about 4 px on 1080p lyrics)
FRONT_EM = 0.7  # length of the brighter front end
TRAILS = ((-0.17, 0.0), (0.17, 2.4))  # (em from the middle of the x-height, phase of its wave): one trail each
WAVE_EM, WAVE_LEN_EM, WAVE_HZ = 0.04, 1.4, 0.6  # the slight bend that keeps them from reading as ruled lines
STEPS = 18
WHITE = (255, 255, 255)


def life(t: float, begin: float, end: float) -> float:
    """Alpha of the trails of a word whose light stays from `begin` to `end`; 0 outside it and its fade."""
    if t <= begin or t >= end + FADE_OUT_S:
        return 0.0
    alpha = smoothstep((t - begin) / FADE_IN_S)
    return alpha if t <= end else alpha * (1.0 - smoothstep((t - end) / FADE_OUT_S))


def front_at(parts, widths, t: float) -> float:
    """0..1 of the word's width already sung at `t`: the same linear fill the engine gives each syllable or letter."""
    total = sum(widths)
    if total <= 0.0:
        return 0.0
    return sum(w * (clamp01((t - u.b) / (u.e - u.b)) if u.e > u.b else float(t >= u.b)) for u, w in zip(parts, widths)) / total


def smooth_front(parts, widths, t: float) -> float:
    """`front_at` averaged around `t`. It looks ahead as much as behind, so it does not lag, and it never goes backwards."""
    return sum((5 - abs(k)) * front_at(parts, widths, t + k / 8 * SMOOTH_S) for k in range(-4, 5)) / 25


def edge_x(x: float, width: float, front: float, band: float) -> float:
    """Middle of the wipe's soft edge (see Scene._wipe): where the fill visibly is."""
    return x + front * (width + band) - band / 2


def soft_color(tint) -> tuple[int, int, int]:
    """The glow tint with its hue brought out, so the light still reads over white letters. A gray tint stays gray."""
    h, s, _ = colorsys.rgb_to_hsv(*(c / 255 for c in tint))
    return tuple(round(c * 255) for c in colorsys.hsv_to_rgb(h, min(0.7, s * 3.0), 1.0))


def _ribbon(canvas, back, head, y, phase, size, t, half, blur, rgb, alphas, stops, wave, blend=skia.BlendMode.kSrcOver):
    """A soft ribbon from `back` (nothing) to a pointed nose at `head`."""
    if head - back < 1.0:
        return
    points = []
    for i in range(STEPS + 1):
        along = i / STEPS
        x = head + (back - head) * along
        bend = wave * size * math.sin(2 * math.pi * (x / (WAVE_LEN_EM * size) + WAVE_HZ * t) + phase)  # fixed to the text
        points.append((x, y + bend, half * (1.0 - along) ** 0.6 * min(1.0, 0.3 + along / 0.16)))
    path = skia.Path()
    path.moveTo(points[0][0], points[0][1] - points[0][2])
    for x, py, w in points[1:]:
        path.lineTo(x, py - w)
    for x, py, w in reversed(points):
        path.lineTo(x, py + w)
    path.lineTo(head + 1.5 * half, points[0][1])
    path.close()
    colors = [skia.ColorSetARGB(round(255 * clamp01(a)), *rgb) for a in alphas]
    canvas.drawPath(path, skia.Paint(AntiAlias=True, BlendMode=blend, MaskFilter=skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, blur),
                                     Shader=skia.GradientShader.MakeLinear([(back, y), (head + 1.5 * half, y)], colors, stops)))


def draw(canvas, parts, widths, x: float, y: float, size: float, band: float, begin: float, end: float, t: float, tint,
         alpha: float, scale: float = 1.0, calm: bool = False) -> None:
    """`x`: left of the word; `y`: middle of its x-height; `band`: px of the wipe's soft edge; `end`: when the light leaves the
    word. `calm` (reduced motion): straight trails, no wave."""
    a = life(t, begin, end) * min(1.0, alpha * 1.3)
    if a <= 0.004:
        return
    total, r = sum(widths), WIDTH_EM * size * scale
    head = edge_x(x, total, smooth_front(parts, widths, t), band)
    back = edge_x(x, total, smooth_front(parts, widths, t - TRAIL_S), band)
    near = max(back, head - FRONT_EM * size)
    colour, wave = soft_color(tint), 0.0 if calm else WAVE_EM
    for offset, phase in TRAILS:
        def ribbon(start, half, blur, rgb, alphas, stops, blend=skia.BlendMode.kSrcOver):
            _ribbon(canvas, start, head, y + offset * size, phase, size, t, half, blur, rgb, alphas, stops, wave, blend)

        ribbon(back, r, r * 0.7, colour, (0.0, 0.25 * a, 0.7 * a, a), [0.0, 0.45, 0.8, 1.0])
        ribbon(back, r * 0.45, r * 0.3, WHITE, (0.0, 0.1 * a, 0.65 * a, a), [0.0, 0.5, 0.8, 1.0])
        ribbon(near, r * 1.8, r * 1.6, colour, (0.0, 0.5 * a, a), [0.0, 0.6, 1.0])  # the front end burns brighter
        ribbon(near, r * 0.8, r * 0.6, WHITE, (0.0, 0.6 * a, a), [0.0, 0.6, 1.0], skia.BlendMode.kPlus)
