"""Dibujo skia de los efectos por palabra. La escena abre la capa y aplica después su máscara de cantado (kDstIn):
aquí se dibujan las letras en su color final, sin fondo ni máscara. Todo es función de (t, FxParams, índice de letra)."""
import math
import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import lru_cache

import skia

from marea.wordfx import config
from marea.wordfx._math import lerp_rgb, smoothstep
from marea.wordfx.anim import LetterState, echoes, particles, strain_boost, word_letter_states
from marea.wordfx.contrast import adapt_params
from marea.wordfx.fxtypes import CarrierWord, FxParams, FxWord

HALO_SIGMA = 0.035  # em; halo suave de cada mota
GRAIN_VARIANTS = 16
GRAIN_TILE = 128
CENTER_Y = 0.35  # em sobre la línea base: centro vertical en el que giran/escalan las letras
CHROMA_MIN_PX = 0.3
BLUR_MIN_PX = 0.4


@dataclass(frozen=True, slots=True)
class Letter:
    ch: str
    x: float  # px desde el borde izquierdo de la palabra
    w: float  # avance en px


_SAMP_DEFAULT = skia.SamplingOptions()
_SAMP_LINEAR = skia.SamplingOptions(skia.FilterMode.kLinear)


@lru_cache(maxsize=256)
def _blur_mask(sigma_q: float):
    return skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, sigma_q)


@lru_cache(maxsize=128)
def _word_blur_filter(sigma_q: float):
    return skia.ImageFilters.Blur(sigma_q, sigma_q)


@lru_cache(maxsize=512)
def _tint_cf(argb_int: int):
    return skia.ColorFilters.Blend(argb_int, skia.BlendMode.kSrcIn)


@lru_cache(maxsize=2048)
def _letters_cached(fonts, text: str, size: float) -> tuple[Letter, ...]:
    """Cached glyph advances per character (un-kerned, matching `Scene._glyphs`)."""
    out, x = [], 0.0
    for ch in text:
        w = fonts.text(ch, size)[1]
        out.append(Letter(ch, x, w))
        x += w
    return tuple(out)


def letters_for(fonts, text: str, size: float) -> list[Letter]:
    """Geometría por carácter: anchos acumulados, sin kerning (misma convención que Scene._glyphs)."""
    return list(_letters_cached(fonts, text, size))


@lru_cache(maxsize=2048)
def _word_blobs(fonts, text: str, size: float) -> tuple[skia.TextBlob, ...]:
    return tuple(fonts.text(ch, size)[0] for ch in text)


GLOW_SPRITE_MAX_PX = 128.0  # a glow is a heavy blur: letters bigger than this get a sprite of this size, drawn scaled up


@lru_cache(maxsize=240)  # ~0.3 MB max per sprite (128 px letters), across 3 spread tiers
def _glow_sprite(fonts, ch: str, size: float, w: float, sigma_em: float, asc: float, desc: float,
                 rgb: tuple[int, int, int] | None = None) -> tuple[skia.Image, float, float]:
    """Pre-blurred glyph sprite cached by its full geometry (zero per-frame blur cost); config changes just miss the cache.
    Returns (image, pad in full-size px, k). The image is `k` times the letter's size: k < 1 only for letters over `GLOW_SPRITE_MAX_PX`
    (a 400 px word would otherwise blur and draw ~1 Mpx per letter per frame), and then it is already painted in `rgb`, because a
    colour filter makes Skia's scaled image draw ~20x slower. Small letters keep the white sprite that `_draw_glow_sprite` tints."""
    k = min(1.0, GLOW_SPRITE_MAX_PX / size)
    sigma = sigma_em * size * k
    pad = math.ceil(3 * sigma)
    surf = skia.Surface(math.ceil(w * k) + 2 * pad, math.ceil((asc + desc) * size * k) + 2 * pad)
    surf.getCanvas().drawTextBlob(fonts.text(ch, size * k)[0], pad, pad + asc * size * k, skia.Paint(
        AntiAlias=True, Color=skia.ColorSetRGB(*rgb) if k < 1.0 and rgb is not None else skia.ColorWHITE,
        MaskFilter=skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, sigma)))
    return surf.makeImageSnapshot(), pad / k, k


def _glow_image(fonts, ch: str, size: float, w: float, tier: int, rgb: tuple[int, int, int]) -> tuple[skia.Image, float, float]:
    fx = config.FX
    # Big letters bake the colour into the sprite (cached per colour, quantized to 8 levels so a drifting colour cannot thrash the cache).
    baked = tuple(min(255, round(c / 8) * 8) for c in rgb) if size > GLOW_SPRITE_MAX_PX else None
    return _glow_sprite(fonts, ch, size, w, fx.glow_sigmas[tier], fx.glow_asc, fx.glow_desc, baked)


def _draw_glow_sprite(canvas, sprite, x: float, y: float, paint, rgb: tuple[int, int, int], alpha: float) -> None:
    """Draw a `_glow_image` sprite in `rgb` at `alpha`, its top-left corner (pad included) at (x, y). `paint` is never shared between sizes."""
    img, _, k = sprite
    paint.setAlphaf(alpha)
    if k >= 1.0:
        paint.setColorFilter(_tint_cf(_argb(rgb, 1.0)))
        canvas.drawImage(img, x, y, _SAMP_LINEAR, paint)
    else:
        canvas.drawImageRect(img, skia.Rect.MakeXYWH(x, y, img.width() / k, img.height() / k), _SAMP_LINEAR, paint)


def _glow_tier(glow_spread: float) -> int:
    if glow_spread < 0.30:
        return 0
    if glow_spread < 0.60:
        return 1
    return 2


def _backdrop_dark_factor(backdrop: tuple[int, int, int] | None) -> float:
    """Return 1.0 on dark backdrops and ramp smoothly to 0.0 on bright backgrounds (>= 0.38 luma)."""
    if backdrop is None:
        return 1.0
    luma = (0.2126 * backdrop[0] + 0.7152 * backdrop[1] + 0.0722 * backdrop[2]) / 255.0
    if luma >= 0.38:
        return 0.0
    return (0.38 - luma) / 0.38


class _RenderScratch:
    """Thread-local reusable Skia Paint, Path, and Rect objects to eliminate per-draw allocations."""
    __slots__ = ("fill", "stroke", "halo", "core", "body", "body_plus", "layer", "rect", "path1", "path2")

    def __init__(self) -> None:
        self.fill = skia.Paint(AntiAlias=True)
        self.stroke = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style)
        self.halo = skia.Paint(AntiAlias=True)
        self.core = skia.Paint(AntiAlias=True)
        self.body = skia.Paint(AntiAlias=True)
        self.body_plus = skia.Paint(AntiAlias=True, BlendMode=skia.BlendMode.kPlus)
        self.layer = skia.Paint()
        self.rect = skia.Rect.MakeEmpty()
        self.path1 = skia.Path()
        self.path2 = skia.Path()


_TLS = threading.local()


def _scratch() -> _RenderScratch:
    sc = getattr(_TLS, "scratch", None)
    if sc is None:
        sc = _RenderScratch()
        _TLS.scratch = sc
    return sc


def _argb(c, a: float) -> int:
    return skia.ColorSetARGB(round(min(1.0, max(0.0, a)) * 255), *c)


@lru_cache(maxsize=GRAIN_VARIANTS)
def _grain_tile(variant: int) -> skia.Image:
    """Tesela de ruido; se cachea por variante (memoización pura: mismo variant, misma imagen)."""
    surf = skia.Surface(GRAIN_TILE, GRAIN_TILE)
    surf.getCanvas().drawPaint(skia.Paint(
        Shader=skia.PerlinNoiseShader.MakeFractalNoise(0.9, 0.9, 1, float(variant * 7 + 1))))
    return surf.makeImageSnapshot()


def _body(canvas, blob, lx, base, size, w, color, fr, chroma, flip, h_slant, sc: _RenderScratch):
    """Tinta de una letra: 1 o 2 mitades (fractura) x 1 o 3 canales (cromática). Dentro ya no hay alpha propio si hay capa."""
    halves = (0,) if fr < 0.01 else (-1, 1)
    cx, cy = lx + w / 2, base - CENTER_Y * size
    path = sc.path1
    body_p, plus_p = sc.body, sc.body_plus
    for h in halves:
        canvas.save()
        if h:
            canvas.translate(h * fr * config.FX.fracture_gap * size / 2, 0)
            canvas.rotate(h * fr * config.FX.fracture_rot_deg * flip, cx, cy)
            s, top, bot, pad = h_slant * size, base - 1.3 * size, base + 0.5 * size, 0.5 * size
            edge = lx - pad if h < 0 else lx + w + pad
            path.rewind()
            path.moveTo(edge, top)
            path.lineTo(cx + s, top)
            path.lineTo(cx - s, bot)
            path.lineTo(edge, bot)
            path.close()
            canvas.clipPath(path, doAntiAlias=True)
        if chroma:
            r, g, b = color
            for c, off in (((r, 0, 0), -chroma), ((0, g, 0), 0.0), ((0, 0, b), chroma)):
                plus_p.setColor(_argb(c, 1.0))
                canvas.drawTextBlob(blob, lx + off, base, plus_p)
        else:
            body_p.setColor(_argb(color, 1.0))
            canvas.drawTextBlob(blob, lx, base, body_p)
        canvas.restore()


def _enter(canvas, st: LetterState, cx, cy, size, dx_extra: float = 0.0, dy_extra: float = 0.0):
    canvas.save()
    canvas.translate(cx + (st.dx + dx_extra) * size, cy + (st.dy + dy_extra) * size)
    if st.rot_deg:
        canvas.rotate(st.rot_deg)
    if st.stretch:  # squash & stretch keeps the area: width / (1 + s), height * (1 + s)
        canvas.scale(st.scale / (1.0 + st.stretch), st.scale * (1.0 + st.stretch))
    elif st.scale != 1.0:
        canvas.scale(st.scale, st.scale)
    canvas.translate(-cx, -cy)


def _kin_pose(st: LetterState, dx: float, dy: float, rot: float, sx: float, sy: float) -> LetterState:
    """`st` moved, turned and squashed by a kinetic pose (offsets in em, rot in radians). The pose's (sx, sy) becomes the existing uniform
    scale sqrt(sx*sy) plus the area-preserving stretch sqrt(sy/sx), so `_enter` reproduces it exactly."""
    s = math.sqrt(sx * sy) if sx > 0.0 and sy > 0.0 else 0.0
    q = math.sqrt(sy / sx) if sx > 1e-6 and sy > 0.0 else 1.0
    return LetterState(st.dx + dx, st.dy + dy, st.scale * s, st.rot_deg + math.degrees(rot), st.alpha, st.color, st.blur_em, st.glow,
                       (1.0 + st.stretch) * q - 1.0)  # direct constructor: dataclasses.replace is 10x slower and this runs per letter per trail pose


def _kin_states(states: list[LetterState], kin) -> list[LetterState]:
    out = []
    for i, st in enumerate(states):
        p = _kin_pose(st, kin.dx[i], kin.dy[i], kin.rot[i], kin.sx[i], kin.sy[i])
        a = 0.0 if p.scale < 0.01 else min(1.0, max(0.0, st.alpha * kin.alpha[i]))
        f = kin.flash[i]
        out.append(LetterState(p.dx, p.dy, p.scale, p.rot_deg, a, lerp_rgb(st.color, (255, 255, 255), f * 0.7) if f > 0.03 else st.color,
                               p.blur_em, p.glow, p.stretch))
    return out


def _split_rect(rect, cx, cy, radius, side):
    rect.setLTRB(cx - radius, cy if side > 0 else cy - radius, cx + radius, cy + radius if side > 0 else cy)


def _split_paths(font, ch, lx, base, size, w, cut):
    """Prepare the same half-plane cuts as `_body_split` for a split whose angle stays fixed."""
    body = font.getPath(font.textToGlyphs(ch)[0])
    if body is None:
        return None
    body.offset(lx, base)
    cx, cy = lx + w / 2, base - CENTER_Y * size
    matrix = skia.Matrix.RotateDeg(math.degrees(cut), (cx, cy))
    rect = skia.Rect.MakeEmpty()
    paths = []
    for side in (1, -1):
        _split_rect(rect, cx, cy, 1.4 * size, side)
        half = skia.Path.Rect(rect)
        half.transform(matrix)
        try:
            paths.append(skia.Op(body, half, skia.PathOp.kIntersect_PathOp))
        except RuntimeError:  # bitmap and malformed glyphs can still use the text clip path
            return None
    return tuple(paths)


def _body_split(canvas, blob, lx, base, size, w, color, alpha, sep_em, cut, sc: _RenderScratch, *, pieces=None, paths=None):
    """A letter broken in two halves along a line at angle `cut` through its centre; `sep_em` pushes them apart and tilts them."""
    cx, cy = lx + w / 2, base - CENTER_Y * size
    r = 1.4 * size
    sc.body.setColor(_argb(color, alpha))
    for i, sg in enumerate((1, -1)):
        canvas.save()
        if pieces is not None:
            dx, dy, rotation = pieces[i]
            canvas.translate(dx, dy)
            canvas.rotate(rotation, cx, cy)
        canvas.rotate(math.degrees(cut), cx, cy)
        canvas.translate(0, sg * sep_em * size * 0.5)
        canvas.rotate(math.degrees(sg * sep_em * 0.48), cx, cy)
        if paths is None:
            _split_rect(sc.rect, cx, cy, r, sg)
            canvas.clipRect(sc.rect, doAntiAlias=True)
        canvas.rotate(-math.degrees(cut), cx, cy)
        if paths is None:
            canvas.drawTextBlob(blob, lx, base, sc.body)
        else:
            canvas.drawPath(paths[i], sc.body)
        canvas.restore()


def draw_kin_anchors(canvas, overlay, size: float) -> None:
    """Studio overlay: a cross on every letter's anchor and a dashed line to where the letter is now (line-local em -> px)."""
    cross, line = skia.Paint(AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=1.0, Color=skia.Color(255, 255, 255, 150)), skia.Paint(
        AntiAlias=True, Style=skia.Paint.kStroke_Style, StrokeWidth=1.0, Color=skia.Color(255, 255, 255, 90), PathEffect=skia.DashPathEffect.Make([4.0, 4.0], 0.0))
    arm = 0.07 * size
    for hx, hy, x, y in overlay:
        for ax, ay, px, py in zip(hx, hy, x, y):
            ax, ay, px, py = ax * size, ay * size, px * size, py * size
            canvas.drawLine(ax - arm, ay, ax + arm, ay, cross)
            canvas.drawLine(ax, ay - arm, ax, ay + arm, cross)
            if abs(px - ax) + abs(py - ay) > 1.0:
                canvas.drawLine(ax, ay, px, py, line)


def _draw_kin_extras(canvas, kin, base_states, states, blobs, xs, letters, base, cy, size, wipe_alpha, sc: _RenderScratch) -> None:
    """Kinetic trails, motion blur and echo ghosts: body-coloured copies behind the letters, at most 8 trail poses and 3 blur copies."""
    n = len(states)

    def copy(i, st, a):
        if a >= 0.004:
            _enter(canvas, st, xs[i] + letters[i].w / 2, cy, size)
            sc.body.setColor(_argb(states[i].color, a))
            canvas.drawTextBlob(blobs[i], xs[i], base, sc.body)
            canvas.restore()

    sc.stroke.setBlendMode(skia.BlendMode.kSrcOver)  # shared paint: never inherit the additive blend of an earlier frame's motifs
    for ghost_i, gdx, gdy, grot, gscale, ga in kin.ghosts:
        st = base_states[ghost_i]
        pose = replace(st, dx=st.dx + gdx, dy=st.dy + gdy, rot_deg=st.rot_deg + math.degrees(grot), scale=st.scale * gscale)
        a = ga * wipe_alpha * states[ghost_i].alpha
        if a >= 0.004:
            _enter(canvas, pose, xs[ghost_i] + letters[ghost_i].w / 2, cy, size)
            sc.stroke.setColor(_argb(states[ghost_i].color, a))
            sc.stroke.setStrokeWidth(1.4 * size / 120.0 / max(0.2, pose.scale))
            canvas.drawTextBlob(blobs[ghost_i], xs[ghost_i], base, sc.stroke)
            canvas.restore()
    for tdx, tdy, tr, tsx, tsy, fade, moving in kin.trail:
        k = (0.40 if kin.echo else 0.24) * fade * wipe_alpha  # half as many poses as the prototype's, each about twice as strong
        for i in range(n):
            if moving[i]:
                copy(i, _kin_pose(base_states[i], tdx[i], tdy[i], tr[i], tsx[i], tsy[i]), k * states[i].alpha)
    if kin.blur:
        for i in range(n):
            vx, vy = kin.vx[i], kin.vy[i]
            if vx * vx + vy * vy > 9.0:  # faster than 3 em/s
                for j in (1, 2, 3):
                    copy(i, _kin_pose(base_states[i], kin.dx[i] - vx * j * 0.012, kin.dy[i] - vy * j * 0.012, kin.rot[i], kin.sx[i], kin.sy[i]),
                         0.16 / j * wipe_alpha * states[i].alpha)


def _star(path: skia.Path, x: float, y: float, rx: float, ry: float | None = None, waist: float = 0.0) -> None:
    ry = rx if ry is None else ry
    wx, wy = rx * waist, ry * waist
    path.rewind()
    path.moveTo(x, y - ry)
    path.quadTo(x + wx, y - wy, x + rx, y)
    path.quadTo(x + wx, y + wy, x, y + ry)
    path.quadTo(x - wx, y + wy, x - rx, y)
    path.quadTo(x - wx, y - wy, x, y - ry)
    path.close()


def _draw_glow_orb(
    canvas: skia.Canvas, px: float, py: float, r: float, color, a: float, sc: _RenderScratch, *,
    halo_mul: float, halo_a: float, body_mul: float, body_a: float,
    core_col, core_mul: float, core_a: float,
    halo_mode=skia.BlendMode.kSrcOver, body_mode=skia.BlendMode.kSrcOver, core_mode=skia.BlendMode.kSrcOver,
) -> None:
    """Draw layered outer-halo + translucent body + bright core orb using pooled paints."""
    sc.halo.setBlendMode(halo_mode)
    sc.halo.setColor(_argb(color, min(1.0, halo_a)))
    canvas.drawCircle(px, py, r * halo_mul, sc.halo)
    sc.fill.setBlendMode(body_mode)
    sc.fill.setColor(_argb(color, min(1.0, body_a)))
    canvas.drawCircle(px, py, r * body_mul, sc.fill)
    sc.core.setBlendMode(core_mode)
    sc.core.setColor(_argb(core_col, min(1.0, core_a)))
    canvas.drawCircle(px, py, core_mul, sc.core)


def _draw_teardrop(path: skia.Path, top_y: float, bot_y: float, waist_x: float, waist_y: float) -> None:
    path.rewind()
    path.moveTo(0.0, top_y)
    path.quadTo(waist_x, waist_y, 0.0, bot_y)
    path.quadTo(-waist_x, waist_y, 0.0, top_y)
    path.close()


def _draw_streak(
    canvas: skia.Canvas, x0: float, y0: float, x1: float, y1: float, r: float, color,
    stroke_w: float, stroke_a: float, core_col, core_a: float, core_r: float,
    sc: _RenderScratch, mode,
) -> None:
    """Draw motion-aligned luminous stroke + hot leading core."""
    sc.stroke.setBlendMode(mode)
    sc.stroke.setStrokeCap(skia.Paint.kRound_Cap)
    sc.stroke.setStrokeWidth(stroke_w)
    sc.stroke.setColor(_argb(color, stroke_a))
    canvas.drawLine(x0, y0, x1, y1, sc.stroke)
    sc.core.setBlendMode(mode)
    sc.core.setColor(_argb(core_col, min(1.0, core_a)))
    canvas.drawCircle(x0, y0, core_r, sc.core)


def _draw_spark(canvas: skia.Canvas, q, px: float, py: float, r: float, size: float,
                halo, dark_factor: float, sc: _RenderScratch, alpha_scale: float) -> None:
    a = min(1.0, q.alpha * alpha_scale)
    if a < 0.01:
        return
    style = getattr(q, "style", "") or "star"
    fill, halo_p, core, stroke, path = sc.fill, sc.halo, sc.core, sc.stroke, sc.path1
    halo_p.setMaskFilter(halo)
    plus_mode = skia.BlendMode.kPlus if dark_factor > 0.25 else skia.BlendMode.kSrcOver
    core_col = getattr(q, "core_color", None) or (255, 255, 255)

    if style == "celestial":
        halo_p.setBlendMode(plus_mode)
        halo_p.setColor(_argb(q.color, a * (0.30 + 0.16 * dark_factor)))
        canvas.drawCircle(px, py, r * 2.15, halo_p)
        arm = r * (0.72 + 0.45 * a)
        _star(path, px, py, arm, arm, waist=0.05)
        fill.setBlendMode(plus_mode)
        fill.setColor(_argb(q.color, min(1.0, a * 1.15)))
        canvas.drawPath(path, fill)
        if r >= 0.11 * size:
            d = arm * 0.40
            stroke.setBlendMode(plus_mode)
            stroke.setColor(_argb(core_col, a * 0.60))
            stroke.setStrokeWidth(max(0.7, r * 0.08))
            stroke.setStrokeCap(skia.Paint.kRound_Cap)
            canvas.drawLine(px - d, py - d, px + d, py + d, stroke)
            canvas.drawLine(px - d, py + d, px + d, py - d, stroke)
        core.setBlendMode(plus_mode)
        core.setColor(_argb(core_col, min(1.0, a * 1.25)))
        canvas.drawCircle(px, py, max(0.8, r * 0.26), core)
    elif style == "ember":
        halo_p.setBlendMode(plus_mode)
        halo_p.setColor(_argb(q.color, a * 0.50))
        canvas.drawCircle(px, py, r * 1.85, halo_p)
        vy = getattr(q, "vy_em", -0.5)
        _draw_streak(canvas, px, py, px, py - vy * 0.08 * size, r, q.color,
                     max(0.9, r * 0.50), a * 0.78, core_col, a * 1.2, max(0.9, r * 0.42), sc, plus_mode)
    elif style == "buoyant":
        halo_p.setBlendMode(plus_mode)
        halo_p.setColor(_argb(q.color, a * 0.38))
        canvas.drawCircle(px, py, r * 1.55, halo_p)
        _star(path, px, py, r * 0.85, r * (0.75 + 0.55 * a), waist=0.06)
        fill.setBlendMode(plus_mode)
        fill.setColor(_argb(q.color, min(1.0, a * 1.15)))
        canvas.drawPath(path, fill)
        core.setBlendMode(plus_mode)
        core.setColor(_argb(core_col, min(1.0, a * 1.15)))
        canvas.drawCircle(px, py, max(0.8, r * 0.30), core)
    elif style == "bokeh":
        _draw_glow_orb(
            canvas, px, py, r, q.color, a, sc,
            halo_mul=1.75, halo_a=a * 0.36, body_mul=0.88, body_a=a * 0.42,
            core_col=core_col, core_mul=max(0.8, r * 0.36), core_a=a * 0.68,
            halo_mode=plus_mode, body_mode=skia.BlendMode.kSrcOver, core_mode=plus_mode,
        )
    elif style == "flare":
        halo_p.setBlendMode(plus_mode)
        halo_p.setColor(_argb(q.color, a * 0.48))
        sc.rect.setLTRB(px - r * 1.9, py - r * 0.28, px + r * 1.9, py + r * 0.28)
        canvas.drawOval(sc.rect, halo_p)
        core.setBlendMode(plus_mode)
        core.setColor(_argb(core_col, a * 0.82))
        canvas.drawCircle(px, py, max(0.9, r * 0.52), core)
    else:
        halo_p.setBlendMode(skia.BlendMode.kSrcOver)
        halo_p.setColor(_argb(q.color, a * 0.7))
        canvas.drawCircle(px, py, r * 0.6, halo_p)
        _star(path, px, py, r * (0.5 + 0.5 * a))
        fill.setBlendMode(skia.BlendMode.kSrcOver)
        fill.setColor(_argb(q.color, min(1.0, a * 1.3)))
        canvas.drawPath(path, fill)


def _draw_particle(canvas: skia.Canvas, q, px: float, py: float, r: float, size: float,
                   halo, dark_factor: float, sc: _RenderScratch, alpha_scale: float = 1.0) -> None:
    """Render one emitted particle using pooled Skia Paint/Path scratch objects."""
    a = min(1.0, q.alpha * alpha_scale)
    if a < 0.01:
        return
    if q.kind == "spark":
        _draw_spark(canvas, q, px, py, r, size, halo, dark_factor, sc, alpha_scale)
        return

    fill, stroke, halo_p, core, path = sc.fill, sc.stroke, sc.halo, sc.core, sc.path1
    fill.setBlendMode(skia.BlendMode.kSrcOver)
    stroke.setBlendMode(skia.BlendMode.kSrcOver)
    halo_p.setBlendMode(skia.BlendMode.kSrcOver)
    halo_p.setMaskFilter(halo)
    core.setBlendMode(skia.BlendMode.kSrcOver)
    kind = q.kind

    if kind == "firefly":
        _draw_glow_orb(
            canvas, px, py, r, q.color, a, sc,
            halo_mul=2.6, halo_a=a * 0.45, body_mul=1.25, body_a=a * 0.85,
            core_col=(255, 250, 225), core_mul=r * 0.65, core_a=a * 1.15,
        )
    elif kind == "petal":
        canvas.save()
        canvas.translate(px, py)
        canvas.rotate(q.rot_deg)
        _draw_teardrop(path, -r * 1.35, r * 1.15, r * 0.95, -r * 0.15)
        halo_p.setColor(_argb(q.color, a * 0.35))
        canvas.drawCircle(0.0, 0.0, r * 1.4, halo_p)
        fill.setColor(_argb(q.color, a))
        canvas.drawPath(path, fill)
        canvas.restore()
    elif kind == "leaf":
        canvas.save()
        canvas.translate(px, py)
        canvas.rotate(q.rot_deg)
        _draw_teardrop(path, -r * 1.55, r * 1.35, r * 1.10, -r * 0.10)
        fill.setColor(_argb(q.color, a))
        canvas.drawPath(path, fill)
        stroke.setColor(_argb((255, 240, 210), a * 0.45))
        stroke.setStrokeWidth(max(0.7, r * 0.18))
        canvas.drawLine(0.0, -r * 1.15, 0.0, r * 1.25, stroke)
        canvas.restore()
    elif kind == "snow":
        canvas.save()
        canvas.translate(px, py)
        canvas.rotate(q.rot_deg)
        halo_p.setColor(_argb(q.color, a * 0.32))
        canvas.drawCircle(0.0, 0.0, r * 1.3, halo_p)
        stroke.setColor(_argb(q.color, a))
        stroke.setStrokeWidth(max(0.9, r * 0.24))
        stroke.setStrokeCap(skia.Paint.kRound_Cap)
        arm = r * 1.15
        for dx_u, dy_u in ((1.0, 0.0), (0.5, 0.8660254), (-0.5, 0.8660254)):
            dx, dy = dx_u * arm, dy_u * arm
            canvas.drawLine(-dx, -dy, dx, dy, stroke)
        if r >= 2.2:
            core.setColor(_argb((255, 255, 255), a))
            canvas.drawCircle(0.0, 0.0, r * 0.28, core)
        canvas.restore()
    elif kind == "ember":
        canvas.save()
        canvas.translate(px, py)
        canvas.rotate(q.rot_deg)
        halo_p.setBlendMode(skia.BlendMode.kPlus if dark_factor > 0.2 else skia.BlendMode.kSrcOver)
        halo_p.setColor(_argb(q.color, a * (0.46 + 0.16 * dark_factor)))
        canvas.drawCircle(0.0, 0.0, r * 2.4, halo_p)
        _draw_teardrop(path, -r * 1.65, r * 0.92, r * 0.92, r * 0.24)
        fill.setColor(_argb(q.color, a))
        canvas.drawPath(path, fill)
        core_col = getattr(q, "core_color", None) or (255, 245, 200)
        core.setBlendMode(skia.BlendMode.kPlus if dark_factor > 0.25 else skia.BlendMode.kSrcOver)
        core.setColor(_argb(core_col, min(1.0, a * 1.15)))
        canvas.drawCircle(0.0, r * 0.18, max(0.8, r * 0.48), core)
        canvas.restore()
    elif kind in ("raindrop", "tear", "crimson"):
        canvas.save()
        canvas.translate(px, py)
        canvas.rotate(q.rot_deg)
        stretch = 1.0 + min(0.45, abs(getattr(q, "vy_em", 0.0)) * 0.18) if kind == "raindrop" else 1.0
        top_mul = (2.05 if kind in ("tear", "crimson") else 1.65) * stretch
        if kind in ("tear", "crimson"):
            halo_p.setColor(_argb(q.color, a * 0.34))
            canvas.drawCircle(0.0, 0.0, r * 1.45, halo_p)
        _draw_teardrop(path, -r * top_mul, r * 1.12, r * 0.98, r * 0.22)
        fill.setColor(_argb(q.color, a * (0.94 if kind == "crimson" else 0.88)))
        canvas.drawPath(path, fill)
        glint = (255, 200, 210) if kind == "crimson" else (240, 250, 255)
        core.setColor(_argb(glint, a * 0.75))
        canvas.drawCircle(-r * 0.18, r * 0.35, r * 0.24, core)
        canvas.restore()
    elif kind in ("ripple", "stain"):
        rx, ry = r * 1.35, r * 0.36
        sc.rect.setLTRB(px - rx, py - ry, px + rx, py + ry)
        if kind == "stain":
            fill.setColor(_argb(q.color, a * 0.42))
            canvas.drawOval(sc.rect, fill)
        stroke.setColor(_argb(q.color, a * 0.80))
        stroke.setStrokeWidth(max(0.8, r * 0.08))
        canvas.drawOval(sc.rect, stroke)
    elif kind == "bubble":
        fill.setColor(_argb(q.color, a * 0.18))
        canvas.drawCircle(px, py, r * 1.05, fill)
        stroke.setColor(_argb(q.color, a * 0.85))
        stroke.setStrokeWidth(max(0.8, r * 0.22))
        canvas.drawCircle(px, py, r * 1.05, stroke)
        core.setColor(_argb((255, 255, 255), a * 0.9))
        canvas.drawCircle(px - r * 0.35, py - r * 0.35, r * 0.25, core)
    elif kind == "mist":
        halo_p.setMaskFilter(_blur_mask(round(max(1.5, r * 0.65), 2)))
        halo_p.setColor(_argb(q.color, a * 0.32))
        canvas.drawCircle(px - r * 0.32, py + r * 0.10, r * 1.18, halo_p)
        halo_p.setColor(_argb(q.color, a * 0.28))
        canvas.drawCircle(px + r * 0.34, py - r * 0.10, r * 0.96, halo_p)
    elif kind == "shard":
        canvas.save()
        canvas.translate(px, py)
        canvas.rotate(q.rot_deg)
        path.rewind()
        path.moveTo(0.0, -r * 1.50)
        path.lineTo(r * 0.85, r * 0.65)
        path.lineTo(-r * 0.55, r * 1.10)
        path.close()
        fill.setColor(_argb(q.color, a * 0.85))
        canvas.drawPath(path, fill)
        stroke.setColor(_argb((255, 255, 255), a * 0.85))
        stroke.setStrokeWidth(max(0.7, r * 0.16))
        canvas.drawLine(0.0, -r * 1.35, r * 0.65, r * 0.55, stroke)
        canvas.restore()
    elif kind == "wisp":
        vx, vy = getattr(q, "vx_em", 0.0), getattr(q, "vy_em", 0.0)
        sp = math.hypot(vx, vy)
        ux, uy = (vx / sp, vy / sp) if sp > 1e-4 else (0.0, -1.0)
        plus_w = skia.BlendMode.kPlus if dark_factor > 0.25 else skia.BlendMode.kSrcOver
        fill.setBlendMode(plus_w)
        for step, r_mul, a_mul in ((0.11, 0.38, 0.22), (0.055, 0.62, 0.44)):
            fill.setColor(_argb(q.color, a * a_mul))
            canvas.drawCircle(px - ux * step * size, py - uy * step * size, r * r_mul, fill)
        _draw_glow_orb(
            canvas, px, py, r, q.color, a, sc,
            halo_mul=1.85, halo_a=a * 0.38, body_mul=0.68, body_a=a * 0.88,
            core_col=getattr(q, "core_color", None) or (255, 255, 255),
            core_mul=max(0.8, r * 0.28), core_a=a * 0.95,
            halo_mode=plus_w, body_mode=plus_w, core_mode=plus_w,
        )
    elif kind == "seed":
        canvas.save()
        canvas.translate(px, py)
        canvas.rotate(q.rot_deg)
        stroke.setColor(_argb(q.color, a * 0.90))
        stroke.setStrokeWidth(max(0.7, r * 0.18))
        stroke.setStrokeCap(skia.Paint.kRound_Cap)
        canvas.drawLine(0.0, -r * 0.35, 0.0, r * 1.15, stroke)
        for ang in (-42.0, 0.0, 42.0):
            rad = math.radians(ang)
            canvas.drawLine(0.0, -r * 0.35, math.sin(rad) * r * 1.05, -r * 0.35 - math.cos(rad) * r * 1.05, stroke)
        canvas.restore()
    elif kind == "prism":
        plus_p = skia.BlendMode.kPlus if dark_factor > 0.25 else skia.BlendMode.kSrcOver
        canvas.save()
        canvas.translate(px, py)
        canvas.rotate(q.rot_deg)
        halo_p.setBlendMode(plus_p)
        halo_p.setColor(_argb(q.color, a * 0.38))
        canvas.drawCircle(0.0, 0.0, r * 1.7, halo_p)
        _star(path, 0.0, 0.0, r * 0.90, r * 1.45, waist=0.45)
        fill.setBlendMode(plus_p)
        fill.setColor(_argb(q.color, a * 0.88))
        canvas.drawPath(path, fill)
        core.setBlendMode(plus_p)
        core.setColor(_argb(getattr(q, "core_color", None) or (255, 250, 235), a))
        canvas.drawCircle(0.0, 0.0, max(0.7, r * 0.26), core)
        canvas.restore()
    elif kind == "candle":
        plus_p = skia.BlendMode.kPlus if dark_factor > 0.25 else skia.BlendMode.kSrcOver
        _draw_glow_orb(
            canvas, px, py, r, q.color, a, sc,
            halo_mul=2.1, halo_a=a * 0.45, body_mul=0.85, body_a=a * 0.82,
            core_col=getattr(q, "core_color", None) or (255, 242, 228),
            core_mul=max(0.8, r * 0.38), core_a=a,
            halo_mode=plus_p, core_mode=plus_p,
        )
    elif kind == "gale":
        canvas.save()
        canvas.translate(px, py)
        canvas.rotate(q.rot_deg)
        plus_p = skia.BlendMode.kPlus if dark_factor > 0.25 else skia.BlendMode.kSrcOver
        _draw_streak(canvas, r * 0.6, 0.0, -r * 2.2, 0.0, r, q.color,
                     max(0.8, r * 0.36), a * 0.72,
                     getattr(q, "core_color", None) or (242, 255, 215), a * 0.95, max(0.8, r * 0.40), sc, plus_p)
        canvas.restore()
    elif kind == "pollen":
        plus_p = skia.BlendMode.kPlus if dark_factor > 0.25 else skia.BlendMode.kSrcOver
        _draw_glow_orb(
            canvas, px, py, r, q.color, a, sc,
            halo_mul=1.9, halo_a=a * 0.42, body_mul=0.75, body_a=a * 0.92,
            core_col=getattr(q, "core_color", None) or (255, 250, 215),
            core_mul=max(0.7, r * 0.34), core_a=a,
            halo_mode=plus_p, core_mode=plus_p,
        )
    elif kind == "corona":
        plus_p = skia.BlendMode.kPlus if dark_factor > 0.25 else skia.BlendMode.kSrcOver
        halo_p.setBlendMode(plus_p)
        halo_p.setColor(_argb(q.color, a * 0.48))
        canvas.drawCircle(px, py, r * 2.3, halo_p)
        _star(path, px, py, r * 1.05, r * 0.65, waist=0.18)
        fill.setBlendMode(plus_p)
        fill.setColor(_argb(q.color, a * 0.86))
        canvas.drawPath(path, fill)
        core.setBlendMode(plus_p)
        core.setColor(_argb(getattr(q, "core_color", None) or (255, 252, 224), a))
        canvas.drawCircle(px, py, max(0.8, r * 0.35), core)
    elif kind == "starburst":
        plus_p = skia.BlendMode.kPlus if dark_factor > 0.25 else skia.BlendMode.kSrcOver
        vx, vy = getattr(q, "vx_em", 0.0), getattr(q, "vy_em", -0.5)
        halo_p.setBlendMode(plus_p)
        halo_p.setColor(_argb(q.color, a * 0.48))
        canvas.drawCircle(px, py, r * 2.0, halo_p)
        _draw_streak(canvas, px, py, px - vx * 0.14 * size, py - vy * 0.14 * size, r, q.color,
                     max(0.9, r * 0.42), a * 0.82,
                     getattr(q, "core_color", None) or (255, 248, 205), a * 1.15, max(0.9, r * 0.45), sc, plus_p)
    elif kind == "harvest":
        canvas.save()
        canvas.translate(px, py)
        canvas.rotate(q.rot_deg)
        halo_p.setColor(_argb(q.color, a * 0.30))
        canvas.drawCircle(0.0, 0.0, r * 1.5, halo_p)
        fill.setColor(_argb(q.color, a * 0.90))
        sc.rect.setLTRB(-r * 1.25, -r * 0.42, r * 1.25, r * 0.42)
        canvas.drawOval(sc.rect, fill)
        canvas.restore()
    elif kind == "equinox":
        _draw_glow_orb(
            canvas, px, py, r, q.color, a, sc,
            halo_mul=1.85, halo_a=a * 0.36, body_mul=0.82, body_a=a * 0.78,
            core_col=getattr(q, "core_color", None) or (240, 255, 250),
            core_mul=max(0.7, r * 0.30), core_a=a * 0.85,
        )
    elif kind == "spectral":
        plus_p = skia.BlendMode.kPlus if dark_factor > 0.25 else skia.BlendMode.kSrcOver
        _draw_glow_orb(
            canvas, px, py, r, q.color, a, sc,
            halo_mul=2.0, halo_a=a * 0.40, body_mul=0.80, body_a=a * 0.75,
            core_col=getattr(q, "core_color", None) or (248, 232, 255),
            core_mul=max(0.7, r * 0.32), core_a=a * 0.90,
            halo_mode=plus_p, core_mode=plus_p,
        )
    elif kind == "lantern":
        plus_p = skia.BlendMode.kPlus if dark_factor > 0.25 else skia.BlendMode.kSrcOver
        halo_p.setBlendMode(plus_p)
        halo_p.setColor(_argb(q.color, a * 0.48))
        canvas.drawCircle(px, py, r * 2.4, halo_p)
        fill.setBlendMode(skia.BlendMode.kSrcOver)
        fill.setColor(_argb(q.color, a * 0.88))
        sc.rect.setLTRB(px - r * 0.72, py - r * 0.95, px + r * 0.72, py + r * 0.95)
        canvas.drawRoundRect(sc.rect, r * 0.48, r * 0.48, fill)
        core.setBlendMode(plus_p)
        core.setColor(_argb(getattr(q, "core_color", None) or (255, 242, 198), min(1.0, a * 1.15)))
        canvas.drawCircle(px, py + r * 0.25, max(0.8, r * 0.38), core)
    else:
        halo_p.setColor(_argb(q.color, a * 0.5))
        canvas.drawCircle(px, py, r * 1.8, halo_p)
        fill.setColor(_argb(q.color, a))
        canvas.drawCircle(px, py, r, fill)


def _draw_motif(canvas: skia.Canvas, p, x: float, base: float, width: float, size: float,
                t: float, b0: float, b1: float, dark_factor: float, carrier: CarrierWord | None,
                wipe_alpha: float, reduce: bool, sc: _RenderScratch | None = None) -> None:
    """Render subtle, pooled word-level atmospheric motif behind glyphs without obscuring text."""
    if not p.motif or reduce or wipe_alpha <= 0.01 or width <= 0.0:
        return
    front_u = carrier.fill_front_u if carrier is not None else smoothstep(b0, b1, t)
    act = smoothstep(b0 - 0.15, b0 + 0.12, t) * (1.0 - 0.85 * smoothstep(b1, b1 + p.release_s, t))
    if carrier is not None:
        act *= min(1.0, max(0.0, carrier.line_act))
    if act < 0.01:
        return
    sc = sc or _scratch()
    plus_m = skia.BlendMode.kPlus if dark_factor > 0.25 else skia.BlendMode.kSrcOver
    a_base = act * wipe_alpha * (0.45 + 0.55 * dark_factor)
    gcol = p.glow_color if p.glow_color is not None else p.color_from
    motif = p.motif

    if motif == "threshold":
        slit_env = math.sin(math.pi * min(1.0, max(0.0, front_u)))
        a = a_base * slit_env * 0.45
        if a < 0.01:
            return
        px = x + front_u * width
        sc.halo.setBlendMode(plus_m)
        sc.halo.setMaskFilter(_blur_mask(round(0.08 * size, 2)))
        sc.halo.setColor(_argb(gcol, a * 0.65))
        sc.rect.setLTRB(px - 0.11 * size, base - 0.98 * size, px + 0.11 * size, base + 0.24 * size)
        canvas.drawOval(sc.rect, sc.halo)
        sc.stroke.setBlendMode(plus_m)
        sc.stroke.setStrokeCap(skia.Paint.kRound_Cap)
        sc.stroke.setStrokeWidth(max(0.9, 0.025 * size))
        sc.stroke.setColor(_argb((255, 252, 240), a))
        canvas.drawLine(px, base - 0.88 * size, px, base + 0.16 * size, sc.stroke)
    elif motif == "gust":
        a = a_base * 0.24 * min(1.0, front_u + 0.15)
        if a < 0.01:
            return
        span = width * min(1.0, max(0.15, front_u))
        sc.halo.setBlendMode(plus_m)
        sc.halo.setMaskFilter(_blur_mask(round(0.06 * size, 2)))
        sc.halo.setColor(_argb(gcol, a * 0.45))
        sc.rect.setLTRB(x - 0.08 * size, base - 0.62 * size, x + span + 0.10 * size, base - 0.14 * size)
        canvas.drawOval(sc.rect, sc.halo)
        sc.stroke.setBlendMode(plus_m)
        sc.stroke.setStrokeCap(skia.Paint.kRound_Cap)
        sc.stroke.setStrokeWidth(max(1.1, 0.036 * size))
        sc.stroke.setColor(_argb(gcol, a))
        canvas.drawLine(x - 0.08 * size, base - 0.15 * size, x + span, base - 0.34 * size, sc.stroke)
        canvas.drawLine(x + 0.05 * size, base - 0.42 * size, x + span + 0.10 * size, base - 0.60 * size, sc.stroke)
    elif motif == "corona":
        a = a_base * 0.24 * min(1.0, front_u + 0.2)
        if a < 0.01:
            return
        cx, cy_w = x + width * 0.5, base - CENTER_Y * size
        sc.halo.setBlendMode(plus_m)
        sc.halo.setMaskFilter(_blur_mask(round(0.22 * size, 2)))
        sc.halo.setColor(_argb(gcol, a))
        sc.rect.setLTRB(cx - width * 0.58, cy_w - 0.58 * size, cx + width * 0.58, cy_w + 0.58 * size)
        canvas.drawOval(sc.rect, sc.halo)
    elif motif == "equinox":
        a = a_base * 0.34
        if a < 0.01:
            return
        cx, y_eq = x + width * 0.5, base + 0.17 * size
        half_w = 0.5 * width * min(1.0, front_u + 0.15)
        sc.stroke.setBlendMode(plus_m)
        sc.stroke.setStrokeCap(skia.Paint.kRound_Cap)
        sc.stroke.setStrokeWidth(max(1.0, 0.032 * size))
        sc.stroke.setColor(_argb(p.color_from, a))
        canvas.drawLine(cx - half_w, y_eq, cx, y_eq, sc.stroke)
        sc.stroke.setColor(_argb(p.color_to, a))
        canvas.drawLine(cx, y_eq, cx + half_w, y_eq, sc.stroke)
        sc.core.setBlendMode(plus_m)
        sc.core.setColor(_argb((255, 250, 240), a * 1.15))
        canvas.drawCircle(cx, y_eq, max(1.0, 0.045 * size), sc.core)
    elif motif == "ripple":
        a = a_base * 0.30 * min(1.0, front_u + 0.1)
        if a < 0.01:
            return
        span = width * min(1.0, max(0.1, front_u))
        path, y0, amp = sc.path1, base + 0.16 * size, 0.022 * size
        path.rewind()
        steps = max(4, min(28, int(span / (0.12 * size))))
        for k in range(steps + 1):
            px = x + span * k / steps
            py = y0 + amp * math.sin(2.0 * math.pi * (px - x) / (0.9 * size) - 2.4 * t)
            path.moveTo(px, py) if k == 0 else path.lineTo(px, py)
        sc.stroke.setBlendMode(plus_m)
        sc.stroke.setStrokeCap(skia.Paint.kRound_Cap)
        sc.stroke.setStrokeWidth(max(1.0, 0.026 * size))
        sc.stroke.setColor(_argb(gcol, a))
        canvas.drawPath(path, sc.stroke)
    elif motif == "vigil":
        pulse = 0.85 + 0.15 * math.sin(2.8 * t)
        a = a_base * 0.24 * pulse * min(1.0, front_u + 0.2)
        if a < 0.01:
            return
        cx, y_v = x + width * 0.5, base + 0.10 * size
        sc.halo.setBlendMode(plus_m)
        sc.halo.setMaskFilter(_blur_mask(round(0.18 * size, 2)))
        sc.halo.setColor(_argb(gcol, a))
        sc.rect.setLTRB(cx - width * 0.52, y_v - 0.26 * size, cx + width * 0.52, y_v + 0.26 * size)
        canvas.drawOval(sc.rect, sc.halo)


def draw_word_particles(canvas: skia.Canvas, fx: FxWord, letters: Sequence[Letter], x: float, base: float, size: float,
                        t: float, reduce: bool = False, onsets: Sequence[float] | None = None,
                        backdrop: tuple[int, int, int] | None = None, carrier: CarrierWord | None = None,
                        wipe_alpha: float = 1.0, *, adapted_params: FxParams | None = None,
                        dark_factor: float | None = None, track_px: float = 0.0) -> None:
    """Render only the particle and sparkle pass for `fx` (used outside text wipe masks). `track_px`: extra gap after every letter (moments)."""
    n = len(letters)
    if reduce or n == 0 or wipe_alpha <= 0.003:
        return
    p = adapted_params if adapted_params is not None else adapt_params(fx.params, backdrop)
    if p.particles <= 0 and p.sparkle <= 0:
        return
    m = fx.match
    b0, b1 = m.begin_ms / 1000.0, m.end_ms / 1000.0
    eff_spacing = max(-0.006, min(0.014, p.spacing_em)) * carrier.fill_front_u if carrier is not None else p.spacing_em
    gap = eff_spacing * size + track_px
    c_letters = carrier.letters if (carrier is not None and len(carrier.letters) == n) else None
    c_onsets = [cl.onset_s for cl in c_letters] if c_letters else onsets
    front_u = carrier.fill_front_u if carrier is not None else None
    xs_em = [(L.x + i * gap) / size for i, L in enumerate(letters)]
    ws_em = [L.w / size for L in letters]
    halo = _blur_mask(round(HALO_SIGMA * size, 3))
    df = _backdrop_dark_factor(backdrop) if dark_factor is None else dark_factor
    sc = _scratch()
    for q in particles(p, xs_em, ws_em, t, b0, b1, reduce, onsets=c_onsets, fill_front_u=front_u):
        if q.alpha * wipe_alpha < 0.01:
            continue
        _draw_particle(canvas, q, x + q.x_em * size, base + q.y_em * size, q.r_em * size, size,
                       halo, df, sc, alpha_scale=wipe_alpha)


STREAK_Y_EM = 0.26  # em above the baseline: the middle of the x-height, so the line runs THROUGH the letters, not under them
_STREAK_TRAIL_STOPS = (0.0, 0.25, 0.5, 0.75, 1.0)  # samples of the fading trail (tail -> head)
_STREAK_FRONT_STOPS = (0.33, 0.66, 1.0)  # samples of the short taper in front of the head


def streak_alpha(p: FxParams, t: float, b0: float, b1: float) -> float:
    """Lifecycle 0..1 of the streak: appears with the attack, lives while the word is sung, fades out completely in the release."""
    rel = max(0.05, p.release_s)
    return smoothstep(b0 - 0.05, b0 + 0.10, t) * (1.0 - smoothstep(b1, b1 + rel, t))


def streak_geometry(x: float, width: float, size: float, front_u: float) -> tuple[float, float, float]:
    """(tail, head, tip) in px. The head rides the fill front; the tip tapers ahead of it, the tail trails behind it; both may
    overshoot the word's edges by `streak_overshoot_em` and no more, so the line never reaches a neighbouring word."""
    cfg = config.FX
    head = x + min(1.0, max(0.0, front_u)) * width
    ov = cfg.streak_overshoot_em * size
    return (max(x - ov, head - cfg.streak_trail_em * size), head, min(x + width + ov, head + cfg.streak_front_em * size))


def draw_word_streak(canvas: skia.Canvas, fx: FxWord, x: float, base: float, width: float, size: float, t: float,
                     front_u: float, *, res_scale: float = 1.0, wipe_alpha: float = 1.0,
                     adapted_params: FxParams | None = None, dark_factor: float | None = None) -> None:
    """Micro light streak: a very thin, faint horizontal line through the middle of the word, brightest at the fill head, with a
    short taper ahead of it and a longer trail behind that dissolves. Drawn on the overlay (outside the text wipe), never moves layout."""
    p = adapted_params if adapted_params is not None else fx.params
    cfg = config.FX
    if p.streak <= 0.0 or width <= 0.0 or wipe_alpha <= 0.003:
        return
    b0, b1 = fx.match.begin_ms / 1000.0, fx.match.end_ms / 1000.0
    df = 1.0 if dark_factor is None else dark_factor
    a = cfg.streak_opacity * p.streak * streak_alpha(p, t, b0, b1) * wipe_alpha * (0.4 + 0.6 * df)
    if a < 0.004:
        return
    tail, head, tip = streak_geometry(x, width, size, front_u)
    if tip - tail < 1.0:
        return
    gcol = p.glow_color if p.glow_color is not None else p.color_from
    col = lerp_rgb(gcol, (255, 255, 255), cfg.streak_white_mix)  # near-white core with only a hint of the FX colour
    span = tip - tail
    stops = [(tail + (head - tail) * s, a * s ** cfg.streak_decay) for s in _STREAK_TRAIL_STOPS]
    stops += [(head + (tip - head) * u, a * (1.0 - u) ** 2) for u in _STREAK_FRONT_STOPS]
    pos = [(sx - tail) / span for sx, _ in stops]
    pos[0], pos[-1] = 0.0, 1.0
    y = base - STREAK_Y_EM * size
    th = max(1.0, cfg.streak_thickness_px * res_scale)
    paint = skia.Paint(AntiAlias=True, BlendMode=skia.BlendMode.kPlus if df > 0.05 else skia.BlendMode.kSrcOver)
    for k, alpha_k in ((3.5, 0.22), (1.0, 1.0)):  # a faint soft bed under the thin core keeps the line from looking drawn
        paint.setShader(skia.GradientShader.MakeLinear(
            [(tail, 0), (tip, 0)], [_argb(col, min(1.0, sa * alpha_k)) for _, sa in stops], pos))
        canvas.drawRect(skia.Rect.MakeLTRB(tail, y - th * k / 2, tip, y + th * k / 2), paint)


def draw_word_fx(canvas: skia.Canvas, fonts, fx: FxWord, letters: Sequence[Letter], x: float, base: float, size: float,
                 t: float, rms: float = 0.0, reduce: bool = False, strain: float = 0.0, onsets: Sequence[float] | None = None,
                 backdrop: tuple[int, int, int] | None = None, carrier: CarrierWord | None = None,
                 origin_y: float | None = None, wipe_alpha: float = 1.0, include_particles: bool = True,
                 *, adapted_params: FxParams | None = None, dark_factor: float | None = None, track_px: float = 0.0, kin=None,
                 under=None, over=None, body=None) -> None:
    """`under(i, x, base)`: drawn beneath every letter, each in that letter's own pose (the letters' fire); `over`: the same, on top.
    `body(i, x, base, color, alpha)`: may draw a letter in its own shape instead of the glyph, returning True when it did.
    `track_px`: px extra tras cada letra (tracking de los momentos, se suma al espaciado del efecto).
    `onsets`: segundo en que se canta cada letra (según las sílabas); las letras entran y destellan a ese ritmo.
    `backdrop`: color medio del fondo detrás de la palabra; el color se corrige para que contraste con él (sin cambiar el tono).
    `kin`: `kinetic_bridge.KinView` with the word's per-letter kinetic pose, or None (then nothing below changes)."""
    n = len(letters)
    if n == 0 or wipe_alpha <= 0.003:
        return
    p = adapted_params if adapted_params is not None else adapt_params(fx.params, backdrop)
    m = fx.match
    b0, b1 = m.begin_ms / 1000.0, m.end_ms / 1000.0
    eff_spacing = max(-0.006, min(0.014, p.spacing_em)) * carrier.fill_front_u if carrier is not None else p.spacing_em
    gap = eff_spacing * size + track_px
    xs = [x + L.x + i * gap for i, L in enumerate(letters)]  # x absoluta de cada letra con el espaciado aplicado
    width = letters[-1].x + letters[-1].w + (n - 1) * gap
    blobs = _word_blobs(fonts, "".join(L.ch for L in letters), size)
    cy = origin_y if origin_y is not None else (base - CENTER_Y * size)
    chroma = (p.chromatic_em + 0.045 * strain_boost(p, strain)) * size
    chroma = chroma if abs(chroma) >= CHROMA_MIN_PX else 0.0
    fr = 0.0 if reduce or p.fracture <= 0.0 else p.fracture * smoothstep(b0, b1 + 0.15, t)

    grain = p.grain > 0.0
    sc = _scratch()
    # a layer smaller than the halo (plus how far kinetic letters travel) cuts it into a visible box
    pad = (3 * max(config.FX.glow_sigmas) + 0.15 + (max(map(abs, (*kin.dx, *kin.dy)), default=0.0) if kin is not None else 0.0)) * size
    box = skia.Rect.MakeLTRB(x - pad, base - config.FX.glow_asc * size - pad, x + width + pad, base + config.FX.glow_desc * size + pad)
    if grain:  # capa propia para que el ruido solo caiga sobre píxeles de letra (kSrcATop)
        canvas.saveLayer(box, None)

    c_letters = carrier.letters if (carrier is not None and len(carrier.letters) == n) else None
    line_act = carrier.line_act if carrier is not None else None
    line_end_s = carrier.line_end_s if carrier is not None else None
    states = word_letter_states(
        p, n, t, b0, b1, rms, reduce, strain, onsets, c_letters, line_act, line_end_s,
    )
    base_states = states
    if kin is not None:
        states = _kin_states(states, kin)

    body_paint = sc.body
    layer_paint = sc.layer
    if p.trail > 0.0 and not reduce:  # estela: copias sencillas en las posiciones pasadas
        any_ghost = c_letters is None or p.erode > 0.0 or any(cl.fill_p > 0.0 for cl in c_letters)
        if any_ghost:
            for delay, a0 in config.FX.ghosts:
                g_states = word_letter_states(
                    p, n, t - delay, b0, b1, rms, reduce, strain, onsets, c_letters, line_act, line_end_s,
                )
                for i in range(n):
                    if c_letters is not None and c_letters[i].fill_p <= 0.0 and p.erode <= 0.0:
                        continue
                    g = g_states[i]
                    a = g.alpha * a0 * p.trail
                    st = states[i]
                    if a < 0.004 or (g.dx, g.dy, g.scale, g.rot_deg) == (st.dx, st.dy, st.scale, st.rot_deg):
                        continue  # quieta: el fantasma caería justo debajo de la letra
                    _enter(canvas, g, xs[i] + letters[i].w / 2, cy, size)
                    body_paint.setColor(_argb(g.color, a))
                    canvas.drawTextBlob(blobs[i], xs[i], base, body_paint)
                    canvas.restore()

    go = smoothstep(b0, b0 + 0.12, t)
    for dx, dy, a0 in (echoes(p, t, reduce) if p.trail > 0.0 else ()):
        dx, dy = dx * go, dy * go
        for i, st in enumerate(states):
            a = st.alpha * a0
            if a < 0.004:
                continue
            _enter(canvas, st, xs[i] + letters[i].w / 2, cy, size, dx_extra=dx, dy_extra=dy)
            body_paint.setColor(_argb(st.color, a))
            canvas.drawTextBlob(blobs[i], xs[i], base, body_paint)
            canvas.restore()

    if kin is not None:
        _draw_kin_extras(canvas, kin, base_states, states, blobs, xs, letters, base, cy, size, wipe_alpha, sc)

    if under is not None:  # all of them before any letter body, so nothing of one letter's covers its neighbour
        for i, st in enumerate(states):
            if st.alpha * wipe_alpha >= 0.004:
                _enter(canvas, st, xs[i] + letters[i].w / 2, cy, size)
                under(i, xs[i], base)
                canvas.restore()

    df = _backdrop_dark_factor(backdrop) if dark_factor is None else dark_factor
    _draw_motif(canvas, p, x, base, width, size, t, b0, b1, df, carrier, wipe_alpha, reduce, sc=sc)
    if any(s.glow > 0.02 for s in states):
        tier = _glow_tier(p.glow_spread)
        glow_paint = skia.Paint()
        fx = config.FX
        # per-category gain x it builds toward the end of the word (peak near b1, the release settles it) x less on a bright background
        build = 1.0 if reduce else fx.glow_build_start + (1.0 - fx.glow_build_start) * smoothstep(b0, b1, t)  # reduced motion: steady glow
        gain = fx.glow_gain * p.glow_gain * build
        gain *= 1.0 - (1.0 - df) * (1.0 - fx.glow_bright_floor)
        add_inner = df > 0.05 and p.glow_spread >= 0.30 and not reduce
        big = size > GLOW_SPRITE_MAX_PX  # Skia draws a scaled image ~25x slower when it is rotated or added (kPlus): big glows skip both
        plus_paint = skia.Paint(BlendMode=skia.BlendMode.kSrcOver if big else skia.BlendMode.kPlus) if add_inner else None
        for i, st in enumerate(states):
            a = min(1.0, st.glow * 0.7 * gain) * st.alpha * wipe_alpha
            if c_letters is not None:
                a *= min(1.0, 4.0 * c_letters[i].fill_p)  # the halo follows the fill: unsung letters do not glow
            if a < 0.01:
                continue
            gcol = p.glow_color if p.glow_color is not None else st.color
            _enter(canvas, replace(st, rot_deg=0.0) if big else st, xs[i] + letters[i].w / 2, cy, size)
            sprite = _glow_image(fonts, letters[i].ch, size, letters[i].w, tier, gcol)
            _draw_glow_sprite(canvas, sprite, xs[i] - sprite[1], base - config.FX.glow_asc * size - sprite[1], glow_paint, gcol, a)
            if plus_paint is not None and st.glow > 0.25:
                a_plus = min(0.45, a * 0.42 * df * p.glow_spread)
                if a_plus >= 0.01:
                    inner_col = (255, 224, 150) if p.particle_kind == "ember" else lerp_rgb(gcol, (255, 255, 255), config.FX.glow_core_white)
                    sprite0 = _glow_image(fonts, letters[i].ch, size, letters[i].w, 0, inner_col)
                    _draw_glow_sprite(canvas, sprite0, xs[i] - sprite0[1], base - config.FX.glow_asc * size - sprite0[1], plus_paint, inner_col, a_plus)
            canvas.restore()

    sigma = states[0].blur_em * size * 0.5
    wblur = sigma * 2 > BLUR_MIN_PX
    if wblur:
        canvas.saveLayer(box, skia.Paint(ImageFilter=_word_blur_filter(round(sigma, 2))))
    for i, st in enumerate(states):
        eff_alpha = st.alpha * wipe_alpha
        if eff_alpha < 0.004:
            continue
        L = letters[i]
        _enter(canvas, st, xs[i] + L.w / 2, cy, size)
        flip = 1.0 if p.seed >> i & 1 else -1.0
        slant = (((p.seed >> (i + 3)) & 7) - 3.5) * 0.04
        chroma_i = chroma * c_letters[i].fill_p if c_letters is not None else chroma
        if body is not None and body(i, xs[i], base, st.color, eff_alpha):
            pass
        elif kin is not None and kin.sep[i] > 0.01:
            _body_split(canvas, blobs[i], xs[i], base, size, L.w, st.color, eff_alpha, kin.sep[i], kin.cut[i], sc)
        elif abs(chroma_i) >= CHROMA_MIN_PX:
            e = 0.4 * size + abs(chroma_i)
            sc.rect.setLTRB(xs[i] - e, base - 1.3 * size - e, xs[i] + L.w + e, base + 0.5 * size + e)
            layer_paint.setAlphaf(eff_alpha)
            canvas.saveLayer(sc.rect, layer_paint)
            _body(canvas, blobs[i], xs[i], base, size, L.w, st.color, fr, chroma_i, flip, slant, sc)
            canvas.restore()
        elif fr >= 0.01:
            layer_paint.setAlphaf(eff_alpha)
            canvas.saveLayer(None, layer_paint)
            _body(canvas, blobs[i], xs[i], base, size, L.w, st.color, fr, 0.0, flip, slant, sc)
            canvas.restore()
        else:
            body_paint.setColor(_argb(st.color, eff_alpha))
            canvas.drawTextBlob(blobs[i], xs[i], base, body_paint)
        canvas.restore()
    if wblur:
        canvas.restore()
    if over is not None:
        for i, st in enumerate(states):
            if st.alpha * wipe_alpha >= 0.004:
                _enter(canvas, st, xs[i] + letters[i].w / 2, cy, size)
                over(i, xs[i], base)
                canvas.restore()

    if include_particles and (p.particles > 0 or p.sparkle > 0):
        halo = _blur_mask(round(HALO_SIGMA * size, 3))
        c_onsets = [cl.onset_s for cl in c_letters] if c_letters else onsets
        front_u = carrier.fill_front_u if carrier is not None else None
        for q in particles(p, [(xi - x) / size for xi in xs], [L.w / size for L in letters], t, b0, b1, reduce,
                           onsets=c_onsets, fill_front_u=front_u):
            if q.alpha < 0.01:
                continue
            _draw_particle(canvas, q, x + q.x_em * size, base + q.y_em * size, q.r_em * size, size,
                           halo, df, sc)

    if grain:
        frame = int(t * 24) if t >= 0 else -int(-t * 24) - 1
        k = (p.seed ^ (frame * 0x9E3779B1)) & 0xFFFFFFFF
        tile = _grain_tile(k % GRAIN_VARIANTS)
        off = (k >> 8) % GRAIN_TILE
        shader = tile.makeShader(skia.TileMode.kRepeat, skia.TileMode.kRepeat, _SAMP_DEFAULT,
                                 skia.Matrix.Translate(off, (k >> 16) % GRAIN_TILE))
        canvas.drawRect(box, skia.Paint(
            Shader=shader, Alphaf=min(1.0, p.grain * 0.35), BlendMode=skia.BlendMode.kSrcATop))
        canvas.restore()
