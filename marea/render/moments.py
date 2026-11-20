"""Skia overlay of a cinematic moment: emotion grade, vignette and letterbox bars, drawn over the background and under the lyrics.

Everything here is cheap on purpose and no new blur pass is added (measured on the GPU at 1080x1920: ~1.8 ms/frame for a whole moment). The
saturation shift is one colour-matrix layer around the background (a `kSaturation` blend rect cost 10x more), the tint is one soft-light rect,
the vignette is one shader built once whose alpha is set per frame, the bars are two rects. All paints are reused, and every value comes from a
`MomentState` sampled at song time, so preview and export draw the same pixels.
"""
from __future__ import annotations

import math
import random

import skia

from marea.model.moments import TUNING, MomentState
from marea.render.cinematic import _color_matrix

_SPRITE = 48  # px of the soft-dot sprite
_TINT_BOOST = 2.2  # soft-light is subtle at low alpha: the tint alpha is grade * this


class MomentLayer:
    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self._rect = skia.Rect.MakeWH(w, h)
        self._bar_rect = skia.Rect.MakeEmpty()
        self._layer = skia.Paint()
        self._tint = skia.Paint(BlendMode=skia.BlendMode.kSoftLight)
        self._bar = skia.Paint(Color=skia.ColorBLACK)
        shader = skia.GradientShader.MakeRadial(
            (w / 2.0, h / 2.0), 0.62 * math.hypot(w, h),
            [skia.ColorSetARGB(0, 0, 0, 0), skia.ColorSetARGB(255, 0, 0, 0)], [0.30, 1.0])
        self._vig = skia.Paint(Shader=shader)
        self._leak = skia.Paint(BlendMode=skia.BlendMode.kScreen)
        self._leak_rgb: tuple | None = None
        self._leak_r = TUNING.leak_radius * max(w, h)
        # particles: static parameters drawn once (setup, never per frame); the frame only evaluates them at song time
        rnd, big = random.Random(0x6D617265), max(w, h)
        T = TUNING
        self._dots = [(rnd.random(), rnd.random(), rnd.uniform(*T.particle_radius) * big, rnd.uniform(*T.particle_rise),
                       rnd.uniform(0.0, 6.2832), rnd.uniform(0.15, 0.45), rnd.uniform(0.0, 6.2832), rnd.uniform(0.35, 1.0))
                      for _ in range(T.particles)]  # x0, y0, radius, rise, sway phase, sway speed, twinkle phase, own alpha
        self._dot = skia.Paint(BlendMode=skia.BlendMode.kPlus, AntiAlias=False)
        self._dot_rect = skia.Rect.MakeEmpty()
        self._dot_src = skia.Rect.MakeWH(_SPRITE, _SPRITE)
        self._dot_img: skia.Image | None = None
        self._dot_rgb: tuple | None = None
        self._dot_opts = skia.SamplingOptions(skia.FilterMode.kLinear)

    def begin_grade(self, canvas: skia.Canvas, st: MomentState) -> bool:
        """Open the saturation layer (below 1 desaturates: sad; above 1 enriches: joy). The caller draws the background, then `canvas.restore()`."""
        if abs(st.sat - 1.0) <= 0.004:
            return False
        self._layer.setColorFilter(_color_matrix(round(st.sat * 50.0) / 50.0, 1.0))  # quantised: the filters are cached
        canvas.saveLayer(self._rect, self._layer)
        return True

    def _draw_leaks(self, canvas: skia.Canvas, st: MomentState, t_s: float):
        """Two big soft glows of the emotion colour drifting slowly along sine paths of song time (peak tier only, always faint)."""
        if self._leak_rgb != st.rgb:  # the gradient shader is built once per colour; the motion is a canvas translate
            r, g, b = st.rgb
            self._leak.setShader(skia.GradientShader.MakeRadial(
                (0.0, 0.0), self._leak_r, [skia.ColorSetARGB(255, r, g, b), skia.ColorSetARGB(0, r, g, b)]))
            self._leak_rgb = st.rgb
        self._leak.setAlphaf(min(1.0, st.leak))
        for phase, fx, fy in ((0.0, 0.13, 0.09), (2.4, 0.07, 0.11)):
            x = self.w * (0.5 + 0.55 * math.sin(t_s * fx + phase))
            y = self.h * (0.5 + 0.55 * math.sin(t_s * fy + phase * 1.7))
            canvas.save()
            canvas.translate(x, y)
            canvas.drawCircle(0.0, 0.0, self._leak_r, self._leak)
            canvas.restore()

    def _sprite(self, rgb: tuple) -> skia.Image:
        """One soft round dot in the emotion colour, built when the colour changes (not per frame)."""
        if self._dot_rgb != rgb:
            r, g, b = rgb
            surf = skia.Surface(_SPRITE, _SPRITE)
            paint = skia.Paint(Shader=skia.GradientShader.MakeRadial(
                (_SPRITE / 2.0, _SPRITE / 2.0), _SPRITE / 2.0,
                [skia.ColorSetARGB(255, r, g, b), skia.ColorSetARGB(110, r, g, b), skia.ColorSetARGB(0, r, g, b)], [0.0, 0.45, 1.0]))
            surf.getCanvas().drawCircle(_SPRITE / 2.0, _SPRITE / 2.0, _SPRITE / 2.0, paint)
            self._dot_img, self._dot_rgb = surf.makeImageSnapshot(), rgb
        return self._dot_img

    def _draw_particles(self, canvas: skia.Canvas, st: MomentState, t_s: float):
        """Soft embers rising slowly and swaying: x and y are closed-form in song time (wrapping vertically), so any frame can be drawn alone."""
        img = self._sprite(st.rgb)
        w, h, rect, paint = self.w, self.h, self._dot_rect, self._dot
        sway = TUNING.particle_sway * w
        for x0, y0, rad, rise, ph, sp, tw, own in self._dots:
            y = (y0 - rise * t_s) % 1.0
            edge = min(1.0, 5.0 * y, 5.0 * (1.0 - y))  # fade near the top and the bottom so the wrap never pops
            a = st.particles * own * edge * (0.65 + 0.35 * math.sin(t_s * 1.7 + tw))
            if a < 0.01:
                continue
            x = w * x0 + sway * math.sin(t_s * sp + ph)
            paint.setAlphaf(min(1.0, a))
            rect.setLTRB(x - rad, y * h - rad, x + rad, y * h + rad)
            canvas.drawImageRect(img, self._dot_src, rect, self._dot_opts, paint)

    def draw(self, canvas: skia.Canvas, st: MomentState, bar_cap_px: float, t_s: float = 0.0):
        """Tint, vignette and bars over the graded background. `bar_cap_px`: tallest letterbox bar that still keeps the header, lyrics and
        watermark clear (see Scene._moment_geometry)."""
        rect = self._rect
        if st.grade > 0.004:
            r, g, b = st.rgb
            self._tint.setColor(skia.ColorSetARGB(round(min(1.0, st.grade * _TINT_BOOST) * 255), r, g, b))
            canvas.drawRect(rect, self._tint)
        if st.leak > 0.004:
            self._draw_leaks(canvas, st, t_s)
        if st.particles > 0.004:
            self._draw_particles(canvas, st, t_s)
        if st.vignette > 0.004:
            self._vig.setAlphaf(min(1.0, st.vignette))
            canvas.drawRect(rect, self._vig)
        if st.letterbox > 1e-4 and bar_cap_px > 0.5:
            # bars grow with the envelope (eased), scaled down as a whole when the safe area is tighter than the nominal height
            bar = st.letterbox * self.h * min(1.0, bar_cap_px / (TUNING.letterbox * self.h))
            if bar >= 0.5:
                r = self._bar_rect
                r.setLTRB(0, 0, self.w, bar)
                canvas.drawRect(r, self._bar)
                r.setLTRB(0, self.h - bar, self.w, self.h)
                canvas.drawRect(r, self._bar)
