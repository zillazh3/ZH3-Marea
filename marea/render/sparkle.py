"""The small light that rides the leading edge of the karaoke fill. A pure function of the song time, so preview, seeks, loops
and export all draw the same thing."""
import skia

from marea.engine.curves import clamp01, smoothstep
from marea.wordfx.anim import noise1

FADE_IN_S, FADE_OUT_S = 0.10, 0.18
CORE_EM = 0.055  # radius of the white core (about 4 px on 1080p lyrics)
HALO = 4.5  # halo radius, in cores
DIE_BLOOM = 0.5  # how much it swells while it fades out
FLICKER, FLICKER_HZ = 0.12, 4.0
TAIL = ((0.02, 0.45, 0.85), (0.04, 0.28, 0.70), (0.06, 0.15, 0.55))  # afterimages: (seconds behind, alpha, radius)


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


def _dot(canvas, x: float, y: float, radius: float, rgb, alpha: float, stops) -> None:
    if alpha <= 0.004 or radius <= 0.0:
        return
    colors = [skia.ColorSetARGB(round(255 * min(1.0, alpha * a)), *rgb) for _, a in stops]
    paint = skia.Paint(AntiAlias=True, BlendMode=skia.BlendMode.kPlus,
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
    if tail and not calm:  # the faster the fill, the further behind the afterimages are; standing still they vanish into the head
        for back, ta, tr in TAIL:
            px = edge_x(x, total, front_at(parts, widths, t - back), band)
            apart = smoothstep((head - px) / (2.0 * radius))
            _dot(canvas, px, y, radius * tr * 2.0, tint, a * ta * apart, ((0.0, 1.0), (1.0, 0.0)))
    _dot(canvas, head, y, radius * HALO, tint, a * 0.8, ((0.0, 1.0), (0.25, 0.55), (0.55, 0.18), (1.0, 0.0)))
    _dot(canvas, head, y, radius * 2.0, (255, 255, 255), a, ((0.0, 1.0), (0.3, 0.75), (0.6, 0.2), (1.0, 0.0)))
