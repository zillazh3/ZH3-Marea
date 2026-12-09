"""Two soft trails of light that ride the karaoke fill through a word, brightest at the front. A pure function of the song time,
so preview, seeks, loops and export all draw the same thing."""
import colorsys
import math

import numpy as np
import skia

from marea.engine.curves import clamp01, smoothstep

FADE_IN_S, FADE_OUT_S = 0.14, 0.30
TRAIL_S = 0.3  # seconds of fill each trail covers, so its length follows the fill speed
SMOOTH_S = 0.2  # the motion is averaged over this long around the instant: speed changes and pauses ease instead of stepping
WIDTH_EM = 0.028  # half width of the coloured ribbon (about 2 px on 1080p lyrics)
FRONT_EM = 0.35  # length of the brighter front end
TRAILS = ((-0.11, 0.0), (0.11, 2.4))  # (em from the middle of the x-height, phase of its wave): one trail each
WAVE_EM, WAVE_LEN_EM, WAVE_HZ = 0.022, 1.0, 0.6  # the slight bend that keeps them from reading as ruled lines
STEPS = 16
WHITE = (255, 255, 255)
# One mesh per trail. Rows across it, in ribbon widths (dense in the middle, for the white core):
_ACROSS = np.array([-5.0, -2.25, -0.9, 0.0, 0.9, 2.25, 5.0])
# Columns along it, 0 = head .. 1 = tail, denser towards the head; the extra first column closes the pointed nose.
_ALONG = np.linspace(0.0, 1.0, STEPS + 1) ** 1.4
_TAPER = np.concatenate(([0.0], (1.0 - _ALONG) ** 0.6 * np.minimum(1.0, 0.45 + _ALONG / 0.12)))
_ROWS, _COLUMNS = len(_ACROSS), STEPS + 2
_TRIANGLES = [i for c in range(_COLUMNS - 1) for r in range(_ROWS - 1) for a in (c * _ROWS + r,)
              for i in (a, a + 1, a + _ROWS, a + 1, a + _ROWS + 1, a + _ROWS)]


def _profile(half: float, sigma: float) -> np.ndarray:
    """Alpha across a ribbon `half` wide under a Gaussian blur of `sigma` (in ribbon widths): the look of a blur filter without
    paying for one every frame."""
    out = np.array([0.5 * (math.erf((d + half) / (sigma * 1.4142)) - math.erf((d - half) / (sigma * 1.4142))) for d in _ACROSS])
    out[0] = out[-1] = 0.0
    return out


# Layers of a trail, back to front: (profile across, only the bright front end, white, alpha along from its start to the nose,
# stops). The last one is added as light on top of the others.
_LAYERS = ((_profile(1.0, 0.7), False, False, (0.0, 0.25, 0.7, 1.0), (0.0, 0.45, 0.8, 1.0)),
           (_profile(0.45, 0.3), False, True, (0.0, 0.1, 0.65, 1.0), (0.0, 0.5, 0.8, 1.0)),
           (_profile(1.8, 1.6), True, False, (0.0, 0.5, 1.0), (0.0, 0.6, 1.0)),
           (_profile(0.8, 0.6), True, True, (0.0, 0.6, 1.0), (0.0, 0.6, 1.0)))


def life(t: float, begin: float, end: float) -> float:
    """Alpha of the trails of a word whose light stays from `begin` to `end`; 0 outside it and its fade."""
    if t <= begin or t >= end + FADE_OUT_S:
        return 0.0
    alpha = smoothstep((t - begin) / FADE_IN_S)
    return alpha if t <= end else alpha * (1.0 - smoothstep((t - end) / FADE_OUT_S))


def front_at(parts, widths, t: float, fill=None) -> float:
    """0..1 of the word's width already sung at `t`: the fill the engine gives each syllable or letter. `fill(part, t)` is the
    engine's own (its style's curve); without it the fill is linear."""
    total = sum(widths)
    if total <= 0.0:
        return 0.0
    if fill is not None:
        return sum(w * fill(u, t) for u, w in zip(parts, widths)) / total
    return sum(w * (clamp01((t - u.b) / (u.e - u.b)) if u.e > u.b else float(t >= u.b)) for u, w in zip(parts, widths)) / total


def smooth_front(parts, widths, t: float, fill=None) -> float:
    """`front_at` averaged around `t`. It looks ahead as much as behind, so it does not lag, and it never goes backwards."""
    return sum((5 - abs(k)) * front_at(parts, widths, t + k / 8 * SMOOTH_S, fill) for k in range(-4, 5)) / 25


def edge_x(x: float, width: float, front: float, band: float) -> float:
    """Middle of the wipe's soft edge (see Scene._wipe): where the fill visibly is."""
    return x + front * (width + band) - band / 2


def soft_color(tint) -> tuple[int, int, int]:
    """The glow tint with its hue brought out, so the light still reads over white letters. A gray tint stays gray."""
    h, s, _ = colorsys.rgb_to_hsv(*(c / 255 for c in tint))
    return tuple(round(c * 255) for c in colorsys.hsv_to_rgb(h, min(0.7, s * 3.0), 1.0))


def draw(canvas, parts, widths, x: float, y: float, size: float, band: float, begin: float, end: float, t: float, tint,
         alpha: float, scale: float = 1.0, calm: bool = False, fill=None) -> None:
    """`x`: left of the word; `y`: middle of its x-height; `band`: px of the wipe's soft edge; `end`: when the light leaves the
    word. `calm` (reduced motion): straight trails, no wave. `fill`: see `front_at`."""
    opacity = life(t, begin, end) * min(1.0, alpha * 1.3)
    if opacity <= 0.004:
        return
    total, r = sum(widths), WIDTH_EM * size * scale
    head = edge_x(x, total, smooth_front(parts, widths, t, fill), band)
    back = edge_x(x, total, smooth_front(parts, widths, t - TRAIL_S, fill), band)
    if head - back < 1.0:
        return
    nose = head + 1.8 * r
    xs = np.concatenate(([nose], head + (back - head) * _ALONG))
    near = max(back, head - FRONT_EM * size)
    colour = np.array(soft_color(tint), dtype=float)
    premult, cover = np.zeros((_COLUMNS, _ROWS, 3)), np.zeros((_COLUMNS, _ROWS))
    for across, front, white, alphas, stops in _LAYERS:
        start = near if front else back
        along = np.interp((xs - start) / (nose - start), stops, alphas) * np.minimum(1.0, _TAPER * (2.4 if front else 1.2))  # the front burns brighter
        a = np.clip(along[:, None] * across[None, :] * opacity, 0.0, 1.0)
        if front and white:
            glow = (((a * 255 + 0.5).astype(np.uint32) << 24) | 0xFFFFFF).ravel().tolist()
            continue
        premult = a[..., None] * (np.array(WHITE, dtype=float) if white else colour) + premult * (1.0 - a)[..., None]
        cover = a + cover * (1.0 - a)
    rgb = (premult / np.maximum(cover, 1e-6)[..., None] + 0.5).astype(np.uint32)
    colors = (((cover * 255 + 0.5).astype(np.uint32) << 24) | (rgb[..., 0] << 16) | (rgb[..., 1] << 8) | rgb[..., 2]).ravel().tolist()
    height = _ACROSS[None, :] * r * np.maximum(0.35, _TAPER)[:, None]
    paint, light = skia.Paint(Color=skia.ColorWHITE), skia.Paint(Color=skia.ColorWHITE, BlendMode=skia.BlendMode.kPlus)
    columns = xs.tolist()
    for offset, phase in TRAILS:  # the two trails share their colours; only height and wave differ
        bend = 0.0 if calm else WAVE_EM * size * np.sin(2 * math.pi * (xs / (WAVE_LEN_EM * size) + WAVE_HZ * t) + phase)
        ys = (y + offset * size + np.reshape(bend, (-1, 1)) + height).tolist()  # the wave is fixed to the text
        points = [skia.Point(px, py) for px, column in zip(columns, ys) for py in column]
        for vertex_colors, how in ((colors, paint), (glow, light)):
            canvas.drawVertices(skia.Vertices(skia.Vertices.kTriangles_VertexMode, points, None, vertex_colors, _TRIANGLES), how)
