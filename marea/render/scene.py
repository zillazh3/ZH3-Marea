"""Escena de un clip: dibuja el estado del motor en un canvas de skia.

`Scene.render(canvas)` es lo único que llaman la preview y el export: el motor (marea.engine) avanza
el estado, aquí solo se dibuja. Todo se mide en px del lienzo; blur y glow vienen del motor en px de diseño
(letra de 42 px) y se escalan con `k = tamaño de letra / 42`.
"""
import functools
import math
import weakref
from typing import TYPE_CHECKING
from dataclasses import dataclass, replace

import numpy as np
import skia

from marea.engine.curves import smoothstep
from marea.engine.engine import Engine, Params
from marea.engine.tuning import TUNING
from marea.model.background import KEY_RGB, BackgroundConfig
from marea.model.chroma import ChromaOptions
from marea.model.pliegue import PliegueOptions
from marea.model.cinematic import CinematicConfig
from marea.model.moments import TUNING as MOMENT_TUNING, MomentPlan, MomentState
from marea.render import sparkle
from marea.render.background import Background
from marea.render import cloudform, waterform
from marea.render.atmosphere import heart_loop, letter_fire
from marea.render.cinematic import CinematicBackground, VideoBackground
from marea.render.letterfx import (EXITS, FAMILIES, FLASH_RGB, LETTER_FLAMES, PAINTED, REFORM_S, TINTS, UNFOCUS, LetterFx, Spot, exit_pace,
                                   exit_seconds, flash_level, standard_recipe)
from marea.render.moments import MomentLayer
from marea.render.profile import profile_for
from marea.render.text import (BG_PAD_TOP, CREDIT_GAP_TOP, LINE_H, PAD_L, PAD_R, PAD_V, Fonts, ItemLayout, layout_credit, track_row)
from marea.wordfx import config as fx_config
from marea.wordfx.contrast import adapt
from marea.wordfx.matcher import word_groups

if TYPE_CHECKING:
    from marea.model.loop import LoopSpec

DESIGN_PX = 42.0
FW = 0.5  # borde del wipe (em)
PROBE_HZ = 10
FW_SOFT = 1.3  # borde del wipe en letra por línea (em): degradado ancho, como Spicy Lyrics sin sílabas
ORIGIN_SYL, ORIGIN_CH = 0.81, 0.75  # transform-origin vertical (em desde el borde superior de la línea)
# (radius em, alpha) of the independent halos around the sung text, x TUNING.bloom_gain
BLOOM = ((0.28, 0.16), (0.06, 0.22))  # the everyday glow: a soft halo and a tight one
HAZE = ((0.45, 0.6), (1.1, 0.64))  # two wide ones that fog the picture, so every letter lights up already hazy
HAZE_BOOST = 0.5  # how much stronger the everyday glow gets with the haze
HAZE_ROOM_EM = 1.6 * max(r for r, _ in HAZE)  # margin a layer needs so the widest halo is not boxed in
FLIGHT_PAD_EM = 2.0  # em of extra word-layer room for the letters of a flight word as they take off
SKY_PAD_EM = 1.6  # em of extra bloom-layer room around a line with a sky word, whose sun would be boxed in
FLY_SCALE = 2.2  # the letter effects are sized for Chroma's huge words: enlarge them for this style's lines
FLY_PAD_EM = 3.0  # em of layer room for sparks, hearts and shooting stars leaving their line
KIN_PAD_EM = 3.0  # em of extra layer room around a line with kinetic words (same value as wordfx.kinetic_bridge.KIN_PAD_EM)
BLOOM_STEPS = 16  # the bloom fades with L.act in this many cached levels (1/16 of its alpha is invisible)
WHITE = skia.ColorSetARGB(255, 255, 255, 255)
LOOP_SNAP_TICKS = 120  # loop engine snapshot spacing: a backward seek (wrap, scrub) re-simulates at most this many frames


class _PhasedBackground:
    """A cover background seen `phase_s` seconds further along: an album keeps one continuous motion across songs, while the
    cinematic layer above it keeps evaluating its intervals on the song's own clock."""

    def __init__(self, base: Background, phase_s: float):
        self.base, self.phase_s = base, phase_s

    def draw(self, canvas: skia.Canvas, t: float):
        self.base.draw(canvas, t + self.phase_s)


# A keyer erases translucent text: over green, faint pixels turn into solid darker ones, so unsung words survive the key.
_KEY_SOLID = """
half4 main(half4 c) {
    if (c.a <= 0.0) return half4(0.0);
    half a = smoothstep(0.03, 0.35, c.a);
    half3 rgb = c.rgb / c.a * mix(0.55, 1.0, smoothstep(0.2, 0.9, c.a));
    return half4(rgb * a, a);
}
"""


@functools.cache
def _key_solid_paint() -> skia.Paint:
    return skia.Paint(ColorFilter=skia.RuntimeEffect.MakeForColorFilter(_KEY_SOLID).makeColorFilter(skia.Data(b"")))


@dataclass
class Style:
    font_frac: float = 0.066  # tamaño de letra / ancho del lienzo
    bloom: bool = True
    title: str = ""
    artist: str = ""
    font_family: str = ""  # vacío = Inter Tight incluida
    wm_text: str = "Zilla-ZH3"  # marca de agua; vacío = sin marca
    wm_side: str = "left"  # "left" | "right"
    wm_glyph: bool = False  # tres ondas junto al texto
    credit: bool = True  # «Written by… / Provided by…» al final de la letra, como en Spicetify
    band: bool = False  # lyrics only, in a strip (gameplay overlay)
    band_side: str = "bottom"  # "bottom" | "top"
    sparkle: bool = True  # two soft trails of light riding the fill of regular words
    sparkle_amt: float = 0.7  # its brightness 0..1
    sparkle_size: float = 1.0  # × the width of each trail
    haze: bool = True  # wide halos around the sung text
    haze_amt: float = 1.0  # their strength
    # --- look (lo que una Corriente puede cambiar); los valores por omisión son el look de siempre ---
    text_rgb: tuple = (255, 255, 255)  # color de la letra
    glow_rgb: tuple | None = None  # None = el color dominante de la portada, acercado al blanco
    glow_gain: float = 1.0  # × la opacidad del brillo de cada sílaba
    bloom_gain: float = 1.0  # × TUNING.bloom_gain
    dim_alpha: float = TUNING.dim_alpha  # brillo del texto inactivo
    wm_alpha: float = 0.4  # opacidad de la marca de agua
    bg_blur: float = 1.0  # × el desenfoque del fondo de portada
    bg_veil: float = 0.22  # oscuridad del velo sobre el fondo de portada
    bg_sat: float = 1.3  # saturación del fondo de portada
    bg_speed: float = 1.0  # × la velocidad del movimiento del fondo de portada


WM_SIZE = 0.022  # alto de la letra / alto del lienzo
WM_FADE_MS = 600
WM_DODGE = 0.7  # cuánto baja la opacidad al cruzarse con la línea activa


def _argb(a: float, rgb: tuple[int, int, int] = (255, 255, 255)) -> int:
    return skia.ColorSetARGB(round(max(0.0, min(1.0, a)) * 255), rgb[0], rgb[1], rgb[2])


class Scene:
    def __init__(self, lyrics, cover: skia.Image, size=(1080, 1920), params: Params | None = None,
                 style: Style | None = None, gpu: bool = False, cinematic: CinematicConfig | None = None,
                 async_video: bool = False, on_video_frame=None, wordfx=None, wordfx_debug: bool = False,
                 background: BackgroundConfig | None = None, loop: "LoopSpec | None" = None,
                 moments: MomentPlan | None = None, chroma: ChromaOptions | None = None):
        """gpu=True si el canvas es de una superficie GPU (`marea.render.gpu`); la portada debe estar en ese contexto.
        wordfx: `marea.wordfx.plan.FxPlan` (experimental) o None; wordfx_debug dibuja la superposición de depuración (solo preview).
        moments: `marea.model.moments.MomentPlan` (momentos cinemáticos de la letra) o None; se ignora en escenas de loop."""
        self.w, self.h = size
        self.loop = loop
        self.chroma = chroma if loop is None else None
        self._chroma_renderer = None
        self._chroma_wordfx = None
        self.moments: MomentPlan | None = None
        self._mom_state = MomentState()
        self._mom_t: float | None = None  # song time `_mom_state` was sampled at (render_background and render_foreground share it)
        self._fg_mom: MomentState | None = None  # moment state of the frame being drawn, only while a moment is active
        self._gg_mult = 1.0  # moment glow gain of the frame being drawn
        self._mom_layer: MomentLayer | None = None
        self._zoom_cap = self._lb_cap = 0.0
        self.loop_watermark = True
        self.wm_fonts: Fonts | None = None  # an album keeps one watermark typeface across songs; None = the song's font
        self.bg_phase_s = 0.0  # added to the song clock for the cover background only (albums); 0 keeps single songs exactly as before
        self._loop_phase_ms = 0.0
        # tick -> exact LoopEngine copy from one uninterrupted run; None once a restyle or new effects made the live engine
        # differ from a fresh run (the next backward seek rebuilds from scratch and snapshots again)
        self._loop_snaps: dict[int, object] | None = {}
        self.wordfx, self.wordfx_debug = wordfx, wordfx_debug
        self._probe = None  # miniatura del fondo para adaptar el color de las palabras con efecto (se crea al primer uso)
        self.style = style or Style()
        self.cover = cover
        self.fonts = Fonts(self.style.font_family)
        st = self.style
        self._bg_args = dict(blur=st.bg_blur, veil=st.bg_veil, sat=st.bg_sat, speed=st.bg_speed)
        self.bg = Background(cover, self.w, self.h, lowres=1 if gpu else 4, **self._bg_args)
        self._async_video = async_video
        self._on_video_frame = on_video_frame
        self.cinematic_bg: CinematicBackground | None = None
        self._cinematic_config: CinematicConfig | None = None
        self.bgvideo: VideoBackground | None = None
        self.background = BackgroundConfig()
        self._scrim_paint: tuple[float, skia.Paint] | None = None
        self.set_background(background)
        if cinematic is not None:
            self.set_cinematic(cinematic)
        # la disposición (letra, portada, marca de agua, zonas seguras) depende de la proporción: ver marea.render.profile
        self.profile = prof = profile_for(self.w, self.h, self.style.band_side if self.style.band else None)
        self.ref = prof.ref
        self.size = self.style.font_frac * self.ref
        self.k = self.size / DESIGN_PX
        self.stage = skia.Rect.MakeXYWH(*prof.stage)
        stage_w = self.stage.width()
        fade = skia.GradientShader.MakeLinear([(0, self.stage.top()), (0, self.stage.bottom())],  # máscara de bordes del prototipo
                                              [_argb(0), _argb(1), _argb(1), _argb(0)], [0, 0.06, 0.90, 1])
        self._stage_fade_paint = skia.Paint(Shader=fade, BlendMode=skia.BlendMode.kDstIn)
        self._sampling_linear = skia.SamplingOptions(skia.FilterMode.kLinear)
        self._text_rgb = tuple(self.style.text_rgb)
        self._p_white = skia.Paint(AntiAlias=True, Color=_argb(1.0, self._text_rgb))
        self._p_fill = skia.Paint(AntiAlias=True)
        self._p_wipe_fill = skia.Paint(AntiAlias=True)
        self._p_glow = skia.Paint(AntiAlias=True)
        self._p_wipe_glow = skia.Paint(AntiAlias=True)
        self._p_dstin = skia.Paint(BlendMode=skia.BlendMode.kDstIn)
        self._p_layer = skia.Paint(AntiAlias=True)
        self._p_stroke = skia.Paint(
            AntiAlias=True,
            Style=skia.Paint.kStroke_Style,
            StrokeCap=skia.Paint.kRound_Cap,
            StrokeJoin=skia.Paint.kRound_Join,
        )
        self._scratch_rect = skia.Rect.MakeEmpty()
        hx, hy, cs = prof.cover
        self._hdr_box = skia.Rect.MakeXYWH(hx, hy, cs, cs)
        self._hdr_rrect = skia.RRect.MakeRectXY(self._hdr_box, cs * 0.14, cs * 0.14)
        if prof.header == "row":  # (x, available width, then per text: size, baseline, alpha, bold)
            tx = hx + cs + 0.035 * self.ref
            self._hdr_geom = (tx, self.stage.right() - 0.04 * self.ref - tx,
                              ((0.04 * self.ref, hy + cs * 0.45, 1.0, True), (0.032 * self.ref, hy + cs * 0.80, 0.62, False)))
        else:
            self._hdr_geom = (hx, cs, ((0.085 * cs, hy + cs + 0.14 * cs, 1.0, True), (0.062 * cs, hy + cs + 0.27 * cs, 0.62, False)))
        self._hdr_cache: tuple | None = None
        self._wm_wave_cache: tuple | None = None
        self._bloom_cache: dict[tuple[float, int, int], object] = {}
        self._glow_tint: tuple[int, int, int] | None = None
        self._mask_blur_cache: dict[int, object] = {}
        self._blur_filter_cache: dict[int, object] = {}
        self._wfx_lyrics_ref = weakref.ref(lyrics)
        self._wfx_mods: tuple | None = None
        self._kin_lines: set[int] = set()  # id() of the items that carry kinetic words (their layers get extra room)
        self._letterfx = LetterFx()  # sparks, hearts and shooting stars borrowed from Chroma
        self._fly_lines, self._spots, self._flying = set(), {}, []  # lines that carry them, their geometry, this line's queue
        self._flashes = {}  # word begin (s) -> strength of its camera flash
        self._liquid_spans, self._behind = [], None  # when water words need the picture behind them, and that picture
        self._warm_glyph = None  # (font, character) to compile the letter shaders with, once there is a canvas
        self._sky_lines = set()
        self._kin = None  # marea.wordfx.kinetic_bridge.KineticLines, created the first time a kinetic word is drawn
        self.kin_studio = None  # marea.wordfx.kinetic_bridge.KinStudio: only the Oleaje studio's preview sets it
        credit = lyrics.credit_lines() if self.style.credit and loop is None else []
        self._credit_rows, self._credit_size, credit_h = layout_credit(
            credit, self.fonts, self.size, stage_w - PAD_L * self.size - PAD_R * stage_w)
        if loop is None:
            self.engine = Engine(lyrics, self._measure, self.stage.height(), self.size, params, credit_h=credit_h)
        else:
            from marea.engine.loop import LoopEngine
            self.engine = LoopEngine(lyrics, loop, self._measure, self.stage.height(), self.size, params)
        self.engine.align = prof.align
        self._by_line = {id(L.src): L for L in self.engine.items if not (L.is_gap or L.is_credit)}
        if wordfx is not None and self.chroma is None:
            self.attach_wordfx(lyrics, wordfx)
        self._loop_snaps = {}  # fresh engine with its effects attached: snapshots of this run are exact
        self._layouts = {}
        self.clip_start_ms: float | None = None  # inicio del clip: la marca de agua entra con fundido desde ahí
        self._moment_geometry()
        self.set_moments(moments)
        if chroma is not None:
            self.set_chroma(chroma, wordfx)
        if loop is not None:
            self.seek_loop(0)

    def set_chroma(self, options: ChromaOptions | None, wordfx=None):
        """Swap lyric renderers without changing the engine clock."""
        options = options if self.loop is None else None
        wordfx = wordfx if options is not None else None
        if (self.chroma == options and self._chroma_wordfx is wordfx
                and (options is None or self._chroma_renderer is not None)):
            return
        mode_changed = (self.chroma is None) != (options is None)
        renderer = None
        if options is not None:
            if isinstance(options, PliegueOptions):  # the other full-frame lyric renderer: same contract as Chroma
                from marea.render.pliegue import PliegueRenderer as Renderer
            else:
                from marea.render.chroma import ChromaRenderer as Renderer

            renderer = Renderer(self._wfx_lyrics_ref(), (self.w, self.h), options, wordfx)
        self.chroma, self._chroma_renderer, self._chroma_wordfx = options, renderer, wordfx
        if mode_changed:
            self.set_background(self.background)
            self.set_cinematic(self._cinematic_config)

    @property
    def canvas_transparent(self) -> bool:
        return self.chroma.transparent if self.chroma is not None else self.background.transparent

    def seek_loop(self, tick: int):
        """Seek an absolute 60 Hz loop tick, including the genuine continuation at L."""
        if self.loop is None:
            raise ValueError("This scene has no loop specification")
        if not isinstance(tick, int) or not 0 <= tick <= self.loop.ticks:
            raise ValueError("Loop tick must be an integer in [0, ticks]")
        base = max((k for k in self._loop_snaps or () if k <= tick), default=None)
        if base is not None and (tick < self.engine.tick or base >= self.engine.tick + LOOP_SNAP_TICKS):
            self.engine = self._loop_snaps[base].clone()  # also skips ahead on a long forward jump (not on normal play)
            self._by_line = {id(item.src): item for item in self.engine.items if not item.is_gap}
            self._layouts.clear()
        elif tick < self.engine.tick:
            from marea.engine.loop import LoopEngine
            lyrics = self.engine.lyrics
            self.engine = LoopEngine(lyrics, self.loop, self._measure, self.stage.height(), self.size, self.engine.p)
            self.engine.align = self.profile.align
            self._by_line = {id(item.src): item for item in self.engine.items if not item.is_gap}
            self._layouts.clear()
            if self.wordfx is not None:
                self.attach_wordfx(lyrics, self.wordfx)
            self._loop_snaps = {}
        e = self.engine
        while e.tick < tick:
            e.seek_tick(min(tick, (e.tick // LOOP_SNAP_TICKS + 1) * LOOP_SNAP_TICKS))
            if self._loop_snaps is not None and e.tick >= 0 and e.tick % LOOP_SNAP_TICKS == 0 and e.tick not in self._loop_snaps:
                self._loop_snaps[e.tick] = e.clone()
        self._loop_phase_ms = tick * 1000 / 60

    def reconfigure(self):
        """Engine params changed: re-layout on the next frame; loop snapshots no longer match a fresh run."""
        self._loop_snaps = None
        self._mom_t = None  # Reduced motion may have changed: sample the moment again
        self.engine.reconfigure()

    def set_cinematic(self, cinematic: CinematicConfig | None):
        self.invalidate_probe()
        self._cinematic_config = cinematic
        if cinematic is None or self.chroma is not None:
            if self.cinematic_bg is not None:
                self.cinematic_bg.close()
                self.cinematic_bg = None
            return
        if self.cinematic_bg is None:
            self.cinematic_bg = CinematicBackground(cinematic, self.w, self.h, async_video=self._async_video,
                                                    on_frame_ready=self._on_video_frame)
        else:
            self.cinematic_bg.set_config(cinematic)

    def _moment_geometry(self):
        """Safe limits of a moment, from the layout: how far the lyric stage may zoom and how tall the letterbox bars may be without
        touching the header, the lyrics or the watermark (9:16, 16:9 and 1:1 all differ)."""
        st, w, h = self.stage, self.w, self.h
        m, hw, hh = 0.012 * w, st.width() / 2, st.height() / 2
        zx = min((st.centerX() - m) / hw, (w - m - st.centerX()) / hw) - 1.0
        zy = min((st.centerY() - m) / hh, (h - m - st.centerY()) / hh) - 1.0
        self._zoom_cap = max(0.0, min(zx, zy))
        box = self._watermark_box(WM_SIZE * h)
        bottom = h - max(st.bottom(), box.bottom() if box is not None else 0.0)
        self._lb_cap = max(0.0, min(st.top(), self._hdr_box.top(), bottom) - 0.01 * h)

    def set_moments(self, plan: MomentPlan | None):
        """Cinematic moments; None or an empty plan turns them off. In a loop scene the plan must lie inside the loop range (every envelope is 0 at
        both ends, so the wrap stays seamless) and the background's slow motion is left out: its accumulated delay is not periodic."""
        self.moments = plan if plan else None
        self._mom_t, self._fg_mom = None, None
        self.invalidate_probe()

    def _moments_now(self) -> MomentState | None:
        """Moment state at the engine's song time (sampled once per time), or None while no moment is active."""
        plan = self.moments
        if plan is None:
            return None
        loop = self.loop
        t = self.engine.t if loop is None else loop.start_ms / 1000.0 + self._loop_phase_ms / 1000.0  # a loop frame is its source song time
        if self._mom_t != t:
            rms = plan.rms_at(t)  # the plan's own audio first (also in albums), then the word-effects plan, else neutral
            if rms is None:
                rms = self.wordfx.rms_at(t) if self.wordfx is not None else 0.5
            plan.sample(t, self._mom_state, rms)
            st = self._mom_state
            if loop is not None:
                st.lost_s = 0.0
            if self.engine.p.reduce and st.env > 0.0:
                # reduced motion: colour, vignette, light, focus and bars stay; everything that moves goes (camera pushes, slow motion, spacing, embers, leaks)
                st.bg_zoom = st.lyric_zoom = st.line_scale = st.spacing = st.particles = st.leak = st.lost_s = 0.0
            self._mom_t = t
        return self._mom_state if self._mom_state.env > 0.0 else None

    def _bg_phase(self, t_s: float) -> float:
        """Seconds the cover background runs ahead of the song clock: the album's continuity shift, minus the time a moment slowed down."""
        if self.moments is None or self.loop is not None or self.engine.p.reduce:
            return self.bg_phase_s
        return self.bg_phase_s - self.moments.lost_at(t_s)

    def set_background(self, cfg: BackgroundConfig | None):
        """Fondo del clip: portada, video propio o transparente (solo cambia el dibujo; no reinicia el motor)."""
        self.invalidate_probe()
        self.background = cfg = (cfg or BackgroundConfig()).clamped()
        if cfg.source != "video" or self.chroma is not None:
            if self.bgvideo is not None:
                self.bgvideo.close()
                self.bgvideo = None
        elif self.bgvideo is None:
            self.bgvideo = VideoBackground(cfg, self.w, self.h, self.bg, async_video=self._async_video,
                                           on_frame_ready=self._on_video_frame)
        else:
            self.bgvideo.set_config(cfg)

    def invalidate_probe(self):
        if self._probe is not None:
            self._probe[2][0] = None

    def matches_lyrics(self, lyrics) -> bool:
        return self._wfx_lyrics_ref() is lyrics

    def attach_wordfx(self, lyrics, plan):
        """Marca cada palabra del motor con su efecto: la clave (verso, palabra) coincide con el orden de `Item.words`."""
        self.wordfx = plan
        self._mom_t = None  # the moment's glow breathes with the plan's audio energy
        self._loop_snaps = None
        self._wfx_lyrics_ref = weakref.ref(lyrics)
        by_src = {id(l): i for i, l in enumerate(lyrics.lines)}
        has_word_fx = plan is not None and hasattr(plan, "word_fx")
        kinetic = (getattr(plan, "kinetic", None) or {}) if self.loop is None else {}  # kinetic motion is not part of the loop mode
        self._kin_lines = set()
        self._fly_lines, self._spots, self._flying = set(), {}, []
        self._sky_lines = set()
        self._flashes, flashes = {}, set()  # word begin (s) -> strength of its camera flash
        self._liquid_spans = []
        items = self._by_line.values() if self.loop is None else (item for item in self.engine.items if not item.is_gap)
        for L in items:
            li = by_src.get(id(L.src))
            if li is None:
                for w in L.words:
                    w.fx = None
                    w.fx_layer = None
                    w.kin = None
                continue
            for wi, w in enumerate(L.words):
                if plan is None:
                    w.fx = None
                    w.fx_layer = None
                    w.kin = None
                else:
                    w.fx = None if w.bg else plan.get(li, wi)
                    w.fx_layer = plan.word_fx(li, wi, is_bg=w.bg) if has_word_fx else w.fx
                    w.kin = None if w.bg else kinetic.get((li, wi))
                    if w.kin is not None:
                        self._kin_lines.add(id(L))
                    recipe = (standard_recipe(w.fx.match.categories, w.text, w.fx.match.lemma)
                              if w.fx is not None and self.loop is None else None)
                    if recipe:
                        self._fly_lines.add(id(L))
                    if recipe in ("sky", "liquid", "flight"):  # their matter reaches past the line's own layer
                        self._sky_lines.add(id(L))
                    if recipe == "liquid":
                        self._liquid_spans.append((w.fx.match.begin_ms / 1000.0, w.fx.match.end_ms / 1000.0 + exit_seconds("liquid")))
                    if recipe == "photo" and not self._short(w.fx):
                        flashes.add(w.fx.match.begin_ms / 1000.0)
                    if recipe in ("cloud", "leaf", "liquid", "flight"):  # the engine splits a held syllable into letters; these change by sung syllable
                        w.syllable_ends = tuple(s.end / 1000 for s in word_groups(lyrics.lines[li].syllables)[wi] for _ in s.text)
                        if recipe != "leaf":
                            cloudform.warm(self.fonts.font(100.0), w.text)
                            self._warm_glyph = self.fonts.font(100.0), w.text[0]
                    if recipe in ("fire_heart", "soft_heart"):
                        heart_loop(recipe.split("_")[0], wait=False)  # queued now, so it is ready before the word is sung
                    if recipe in LETTER_FLAMES:
                        for ch in set(w.text):
                            letter_fire(self.fonts.font(100.0), ch, LETTER_FLAMES[recipe], wait=False)

        last = -math.inf
        for begin in sorted(flashes):
            self._flashes[begin] = fx_config.FX.flash_soft if begin - last < fx_config.FX.flash_cooldown_s else 1.0
            last = begin

    @staticmethod
    def _short(fx) -> bool:
        """WordFX's own rule: a word this quick gets no particles."""
        return fx.params.duration_mode == "accent" or fx.match.end_ms - fx.match.begin_ms < 250

    def _flash_lift(self, canvas):
        """The faint brightening of the whole picture when a photo word's flash goes off."""
        if not self._flashes or self.background.transparent or self.engine.p.reduce or self.wordfx is None:
            return
        t = self.engine.t
        level = max((flash_level(t - begin) * gain for begin, gain in self._flashes.items()), default=0.0)
        a = min(0.06, 0.1 * fx_config.FX.flash_peak) * level * min(1.0, self.wordfx.intensity * 1.5)
        if a >= 0.004:
            canvas.drawColor(_argb(a, FLASH_RGB))

    def _get_wfx_mods(self):
        if self._wfx_mods is None:
            from marea.wordfx import debug, render
            from marea.wordfx.fxtypes import CarrierLetter, CarrierWord
            self._wfx_mods = (render, debug, CarrierLetter, CarrierWord)
        return self._wfx_mods

    def _mask_blur(self, sigma: float):
        key = round(sigma * 200.0)
        mf = self._mask_blur_cache.get(key)
        if mf is None:
            if len(self._mask_blur_cache) >= 256:
                self._mask_blur_cache.clear()
            mf = self._mask_blur_cache[key] = skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, key / 200.0)
        return mf

    def _blur_filter(self, sigma: float):
        key = round(sigma * 200.0)
        bf = self._blur_filter_cache.get(key)
        if bf is None:
            if len(self._blur_filter_cache) >= 256:
                self._blur_filter_cache.clear()
            s = key / 200.0
            bf = self._blur_filter_cache[key] = skia.ImageFilters.Blur(s, s)
        return bf

    def _glow_rgb(self) -> tuple[int, int, int]:
        """Halo colour: the cover's dominant colour pulled toward white, so it belongs to the background without looking muddy."""
        if self._glow_tint is None and self.style.glow_rgb is not None:
            self._glow_tint = tuple(self.style.glow_rgb)
        if self._glow_tint is None:
            from marea.wordfx.palette import dominant_colors
            img = self.cover.makeRasterImage() if self.cover.isTextureBacked() else self.cover  # a GPU texture cannot be read by the CPU sampler
            dom = dominant_colors(img, 1)
            base = dom[0] if dom else (255, 255, 255)
            mix = TUNING.glow_white_mix
            self._glow_tint = tuple(round(c + (255 - c) * mix) for c in base)
        return self._glow_tint

    def _bloom(self, size: float, act: float):
        """Image filter for the soft bloom of a line, or None. Two independent halos (no shadow of a shadow) around ONLY the sung text:
        the alpha of the line is remapped so unsung text (alpha `da`) contributes nothing and sung text (`ba`) everything. The whole
        bloom scales with `act`, so it fades in and out with the line instead of popping."""
        lvl = round(min(1.0, max(0.0, act)) * BLOOM_STEPS)
        gq = round(self._gg_mult * 20)  # a cinematic moment swells the bloom too (quantised so the cache stays small; 20 = no moment)
        bloom_gain = TUNING.bloom_gain * self.style.bloom_gain * gq / 20
        base = self.style.bloom
        haze = round(max(0.0, self.style.haze_amt) * 20) / 20 if self.style.haze else 0.0
        if lvl == 0 or bloom_gain <= 0.0 or not (base or haze):
            return None
        key = (size, lvl, gq, base, haze)
        f = self._bloom_cache.get(key)
        if f is None:
            if len(self._bloom_cache) >= 256:
                self._bloom_cache.clear()
            k = lvl / BLOOM_STEPS
            dim, unsung = self.style.dim_alpha, TUNING.unsung_alpha_active
            da, ba = dim + (unsung - dim) * k, dim + (1.0 - dim) * k
            gain = 1.0 / (ba - da)
            only_sung = skia.ImageFilters.ColorFilter(skia.ColorFilters.Matrix(
                [1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, gain, -da * gain]), None)
            outer_rgb = self._glow_rgb()
            inner_rgb = tuple(round(c + (255 - c) * 0.5) for c in outer_rgb)
            layers = [(r, a * (1.0 + HAZE_BOOST * haze), rgb) for (r, a), rgb in zip(BLOOM, (outer_rgb, inner_rgb))] if base else []
            layers += [(r, a * haze, inner_rgb) for r, a in HAZE] if haze else []
            halos = [skia.ImageFilters.DropShadowOnly(0, 0, r * size / 2, r * size / 2, _argb(min(1.0, a * bloom_gain * k), rgb), only_sung)
                     for r, a, rgb in layers]
            f = self._bloom_cache[key] = skia.ImageFilters.Merge(halos + [None])
        return f

    def close(self):
        if self.cinematic_bg is not None:
            self.cinematic_bg.close()
        if self.bgvideo is not None:
            self.bgvideo.close()
            self.bgvideo = None

    # ---- layout ----
    def _layout(self, item) -> ItemLayout:
        lay = self._layouts.get(id(item))
        if lay is None:
            lay = self._layouts[id(item)] = ItemLayout(item, self.fonts, self.size, self.stage.width())
        return lay

    # ---- dibujo ----
    def _measure(self, line, active):
        lay = self._layout(self._by_line[id(line)])
        return lay.h_active if active else lay.h_inactive

    def _draw_bg_at(self, canvas: skia.Canvas, base, t_s: float):
        if self.background.transparent:
            return  # sin fondo: tampoco recuerdos cinemáticos (taparían el alfa)
        if self.bgvideo is not None:
            self.bgvideo.clip_start_ms = self.clip_start_ms or 0.0
            base = self.bgvideo
        phase = self._bg_phase(t_s)
        if phase and self.loop is None and isinstance(base, Background):
            base = _PhasedBackground(base, phase)
        if self.loop is not None:
            if self.cinematic_bg is not None:
                self.cinematic_bg.draw_loop(canvas, base, t_s * 1000, self.loop,
                    lambda: max((item.act for item in self.engine.items if not item.is_gap), default=0.0))
            else:
                base.draw_loop(canvas, t_s * 1000, self.loop)
            return
        if self.cinematic_bg is not None:
            self.cinematic_bg.draw(
                canvas,
                base,
                t_s,
                lambda: max((L.act for L in self.engine.items if not (L.is_gap or L.is_credit)), default=0.0),
            )
        else:
            base.draw(canvas, t_s)

    def _draw_bg(self, canvas: skia.Canvas, base):
        self._draw_bg_at(canvas, base, self.engine.t if self.loop is None else self._loop_phase_ms / 1000)

    def _backdrop(self, x: float, top: float, w: float, h: float) -> tuple[int, int, int]:
        """Color medio del fondo real (portada o cinemático) bajo una caja en px del lienzo: se dibuja el fondo en una miniatura
        (una vez por fotograma) y se promedia. Función pura de (portada, cinemático, t): preview y export ven lo mismo."""
        t = round(self.engine.t * PROBE_HZ) / PROBE_HZ  # el fondo cambia despacio: se muestrea a 10 Hz (sigue siendo función pura de t)
        if self.loop is not None:
            t = self._loop_phase_ms / 1000
        PROBE_W, PROBE_H = self.profile.probe  # miniatura con la proporción del lienzo
        if self._probe is None:
            self._probe = (skia.Surface(PROBE_W, PROBE_H), Background(self.cover, PROBE_W, PROBE_H, lowres=1, **self._bg_args), [None, None, None])
        surf, small, cache = self._probe
        if cache[0] != t:
            c = surf.getCanvas()
            c.save()
            if self.loop is not None or self.bgvideo is not None or (self.cinematic_bg is not None and self.cinematic_bg.active_at(t * 1000.0)):
                c.scale(PROBE_W / self.w, PROBE_H / self.h)  # el cinemático dibuja en px del lienzo real
                self._draw_bg_at(c, self.bg, t)
            else:
                small.draw(c, t + self._bg_phase(t))
            c.restore()
            rgb = surf.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)[..., :3]
            sat = np.zeros((PROBE_H + 1, PROBE_W + 1, 3), dtype=np.int32)
            np.cumsum(np.cumsum(rgb, axis=0, dtype=np.int32), axis=1, out=sat[1:, 1:])
            cache[0], cache[1], cache[2] = t, rgb, sat.ravel().tolist()
        sat = cache[2]
        stride = (PROBE_W + 1) * 3
        x0 = min(int(max(0.0, x) / self.w * PROBE_W), PROBE_W - 1)
        x1 = min(PROBE_W, max(int(min(self.w, x + w) / self.w * PROBE_W) + 1, x0 + 1))
        y0 = min(int(max(0.0, top) / self.h * PROBE_H), PROBE_H - 1)
        y1 = min(PROBE_H, max(int(min(self.h, top + h) / self.h * PROBE_H) + 1, y0 + 1))
        i00 = y0 * stride + x0 * 3
        i01 = y0 * stride + x1 * 3
        i10 = y1 * stride + x0 * 3
        i11 = y1 * stride + x1 * 3
        area = (y1 - y0) * (x1 - x0)
        return (
            int((sat[i11] - sat[i01] - sat[i10] + sat[i00]) / area),
            int((sat[i11 + 1] - sat[i01 + 1] - sat[i10 + 1] + sat[i00 + 1]) / area),
            int((sat[i11 + 2] - sat[i01 + 2] - sat[i10 + 2] + sat[i00 + 2]) / area),
        )

    def render(self, canvas: skia.Canvas, watermark: bool = True):
        """`watermark=False`: an album mixing two frames draws the one watermark itself, on top."""
        if self._chroma_renderer is not None:
            self._chroma_renderer.draw(canvas, self.engine.t)
            if watermark and self.chroma.watermark:
                self._watermark(canvas, dodge=0.0, rgb=self.watermark_rgb())
            return
        self.render_background(canvas)
        keyed = self.background.keyed
        if keyed:
            canvas.saveLayer(None, _key_solid_paint())
        self.render_foreground(canvas)
        if watermark:
            self._watermark(canvas)
        if keyed:
            canvas.restore()
            canvas.drawColor(skia.ColorSetRGB(*KEY_RGB), skia.BlendMode.kDstOver)

    def render_backdrop(self, canvas: skia.Canvas):
        """What lies under the lyrics of this frame: the cover or video, or the flat color of a full-frame style (an album dips to
        it between two songs)."""
        if self._chroma_renderer is None:
            self.render_background(canvas)
        else:
            canvas.clear(skia.ColorSetRGB(*self._chroma_renderer.backdrop_at(self.engine.t)))

    def watermark_rgb(self) -> tuple:
        """The watermark ink of this frame: white over the cover, the phrase's own ink in a full-frame mode."""
        if self._chroma_renderer is None:
            return (255, 255, 255)
        return self._chroma_renderer.foreground_at(self.engine.t)

    def render_background(self, canvas: skia.Canvas):
        if self.background.transparent:
            canvas.clear(skia.ColorTRANSPARENT)  # la superficie GPU se reutiliza entre frames
        elif self.bgvideo is not None:
            canvas.clear(skia.ColorBLACK)  # un video con alfa propio no debe dejar rastro del frame anterior
        mom = self._moments_now()
        if mom is not None and self.background.transparent:
            mom = None  # an alpha export has no picture to grade or bar: only the lyric effects apply
        if mom is None:
            self._draw_bg(canvas, self.bg)
        else:
            if self._mom_layer is None:
                self._mom_layer = MomentLayer(self.w, self.h)
            graded = self._mom_layer.begin_grade(canvas, mom)  # emotion saturation around the background only
            if mom.bg_zoom > 1e-4:  # slow push-in about the centre
                z, cx, cy = 1.0 + mom.bg_zoom, self.w / 2.0, self.h / 2.0
                canvas.save()
                canvas.translate(cx, cy)
                canvas.scale(z, z)
                canvas.translate(-cx, -cy)
                self._draw_bg(canvas, self.bg)
                canvas.restore()
            else:
                self._draw_bg(canvas, self.bg)
            if graded:
                canvas.restore()
            self._mom_layer.draw(canvas, mom, self._lb_cap, self.engine.t)
        self._scrim(canvas)

    def render_foreground(self, canvas: skia.Canvas, alpha: float = 1.0):
        """Header and lyric block, optionally faded as one layer (an album hands the lyrics over between two songs)."""
        if self._warm_glyph is not None:
            self._warm_shaders(canvas)
        self._behind = self._picture_behind(canvas)
        if alpha < 1.0:
            canvas.saveLayerAlpha(None, round(max(0.0, alpha) * 255))
        self._header(canvas)
        e, st = self.engine, self.stage
        mom = self._fg_mom = self._moments_now()
        self._gg_mult = mom.glow if mom is not None else 1.0
        if self.background.keyed:  # a halo cannot be keyed cleanly: no glow or bloom over green
            self._gg_mult = 0.0
        canvas.save()
        if mom is not None and mom.lyric_zoom > 1e-4:  # push-in of the whole lyric block (clip included), kept inside the canvas margins
            z, cx, cy = 1.0 + min(mom.lyric_zoom, self._zoom_cap), st.centerX(), st.centerY()
            canvas.translate(cx, cy)
            canvas.scale(z, z)
            canvas.translate(-cx, -cy)
        canvas.clipRect(st)
        canvas.saveLayer(st, None)
        canvas.save()
        canvas.translate(st.left(), st.top())
        for L in e.items:
            if self.loop is None:
                self._item(canvas, L)
            else:
                with e.source_clock(L):
                    self._item(canvas, L)
        canvas.restore()
        canvas.drawRect(st, self._stage_fade_paint)
        canvas.restore()
        canvas.restore()
        self._flash_lift(canvas)
        if alpha < 1.0:
            canvas.restore()
        self._behind = None

    def _warm_shaders(self, canvas):
        """Compile the letter shaders off screen on the first frame: a GPU takes ~12 ms the first time, enough to drop a preview
        frame right as the first water word starts."""
        (font, ch), self._warm_glyph = self._warm_glyph, None
        surface = canvas.getSurface()
        scratch = surface.makeSurface(8, 8) if surface is not None else None
        if scratch is None:
            return
        out, white = scratch.getCanvas(), (255, 255, 255)
        for behind in (None, scratch.makeImageSnapshot()):  # a transparent export and a picture to bend compile differently
            waterform.draw_letter(out, font, ch, ink=white, water=white, alpha=1.0, t=0.0, fill=0.5, melt=0.0, shift=0.0, behind=behind,
                                  refract_em=0.05, amount=1.0)
        cloudform.draw_letter(out, font, ch, box=(0.0, 0.0, 1.0, 1.0), ink=white, crown=white, foot=white, bolt=white, alpha=1.0, t=0.0,
                              age=0.0, sung=1.0, most=0.0, tint=0.0, flash=0.0, phase=0.0)
        scratch.flushAndSubmit()

    def _picture_behind(self, canvas):
        """The frame under the lyrics, for water letters to bend; only while one is on, and never on a transparent background."""
        t = self.engine.t
        if self.background.transparent or self.engine.p.reduce or not any(a <= t < b for a, b in self._liquid_spans):
            return None
        surface = canvas.getSurface()
        # shortcut: a full-resolution copy of the frame per water frame; take it at half size if a bench shows it matters
        return surface.makeImageSnapshot() if surface is not None else None

    def _scrim(self, canvas):
        """Velo suave tras el bloque de letra (solo con video propio): más oscuro al centro, se desvanece hacia los bordes."""
        a = self.background.scrim if self.background.source == "video" else 0.0
        if a < 0.003:
            return
        if self._scrim_paint is None or self._scrim_paint[0] != a:
            st, pad = self.stage, 0.10 * self.h
            shader = skia.GradientShader.MakeLinear(
                [(0, st.top() - pad), (0, st.bottom() + pad)],
                [skia.ColorSetARGB(0, 0, 0, 0), skia.ColorSetARGB(round(0.7 * a * 255), 0, 0, 0),
                 skia.ColorSetARGB(round(0.7 * a * 255), 0, 0, 0), skia.ColorSetARGB(0, 0, 0, 0)], [0, 0.3, 0.7, 1])
            self._scrim_paint = (a, skia.Paint(Shader=shader))
        canvas.drawRect(skia.Rect.MakeWH(self.w, self.h), self._scrim_paint[1])

    def _watermark_box(self, sz: float) -> skia.Rect | None:
        st = self.style
        if not st.wm_text.strip():
            return None
        gw = 1.5 * sz if st.wm_glyph else 0.0
        w = gw + (0.5 * sz if gw else 0.0) + (self.wm_fonts or self.fonts).text(st.wm_text, sz)[1]
        x = self.profile.wm_right - w if st.wm_side == "right" else self.profile.wm_left
        base = self.profile.wm_base
        return skia.Rect.MakeXYWH(x, base - sz, w, 1.25 * sz)

    def _wm_dodge(self, box: skia.Rect, sz: float) -> float:
        """0..1: cuánto se cruza la línea cantada con la marca (función continua del estado del motor, sin memoria)."""
        worst, m = 0.0, 0.5 * sz
        for L in self.engine.items:
            if L.is_gap or L.act < 0.05:
                continue
            lay = self._layout(L)
            top = self.stage.top() + L.y.p
            v = (min(top + L.h, box.bottom() + m) - max(top, box.top() - m)) / (box.height() + 2 * m)
            tw = max(lay.main_w or lay.bg_w, default=0.0)
            x1 = self.stage.left() + (lay.width - lay.pad_r if L.duet else lay.pad_l + tw)
            hx = (min(x1, box.right() + m) - max(x1 - tw, box.left() - m)) / (0.5 * box.width())
            worst = max(worst, L.act * min(1.0, max(0.0, v)) * min(1.0, max(0.0, hx)))
        return worst

    def watermark_dodge(self) -> float:
        """0..1 overlap of the sung line with the watermark right now (0 without a watermark)."""
        if self._chroma_renderer is not None:
            return 0.0  # the standard layout this measures is not what is on screen
        sz = WM_SIZE * self.h
        box = self._watermark_box(sz)
        return 0.0 if box is None else self._wm_dodge(box, sz)

    def _watermark(self, canvas, dodge: float | None = None, rgb=(255, 255, 255), shadow: float | None = None):
        """`dodge` overrides the measured 0..1 overlap with the sung line (an album blends it across two songs), and `shadow` the
        0..1 strength of the dark halo (full over the cover, none over a full-frame mode)."""
        if self.loop is not None and not self.loop_watermark:
            return
        sz = WM_SIZE * self.h
        box = self._watermark_box(sz)
        if box is None:
            return
        fade = 1.0 if self.clip_start_ms is None else (self.engine.t * 1000 - self.clip_start_ms) / WM_FADE_MS
        alpha = self.style.wm_alpha * min(1.0, max(0.0, fade)) * (1 - WM_DODGE * (self._wm_dodge(box, sz) if dodge is None else dodge))
        if self.loop is not None:
            alpha = self.style.wm_alpha
        if alpha < 0.003:
            return
        blob, tw = (self.wm_fonts or self.fonts).text(self.style.wm_text, sz)
        tx = box.left() + (box.width() - tw)
        base = box.top() + sz  # línea base
        if shadow is None:  # sobre transparencia una sombra negra se vería como un halo oscuro
            shadow = 1.0 if self.chroma is None and not self.background.transparent else 0.0
        if shadow > 0.0:
            halo = self._p_glow
            halo.setColor(skia.ColorSetARGB(round(alpha * 0.9 * shadow * 255), 0, 0, 0))
            halo.setMaskFilter(self._mask_blur(0.25 * sz))
            canvas.drawTextBlob(blob, tx, base + 0.06 * sz, halo)
        fill = self._p_fill
        fill.setColor(_argb(alpha, rgb))
        canvas.drawTextBlob(blob, tx, base, fill)
        if self.style.wm_glyph:
            self._wm_waves(canvas, box.left(), base - 0.35 * sz, 1.5 * sz, sz, alpha, rgb)

    def _wm_waves(self, canvas, x, cy, w, sz, alpha, rgb=(255, 255, 255)):
        """Tres ondas apiladas (la central más gruesa), como el logo."""
        key = (x, cy, w, sz)
        cached = self._wm_wave_cache
        if cached is None or cached[0] != key:
            items = []
            for i, (dy, thick) in enumerate(((-0.34, 0.07), (0.0, 0.12), (0.34, 0.07))):
                path = skia.Path()
                for s in range(17):
                    px = x + w * s / 16
                    py = cy + dy * sz + 0.1 * sz * math.sin((s / 16 * 2 + i * 0.3) * math.pi)
                    path.moveTo(px, py) if s == 0 else path.lineTo(px, py)
                items.append((path, thick * sz))
            cached = (key, tuple(items))
            self._wm_wave_cache = cached
        p = self._p_stroke
        p.setColor(_argb(alpha, rgb))
        for path, sw in cached[1]:
            p.setStrokeWidth(sw)
            canvas.drawPath(path, p)

    def snapshot(self, t_ms: float) -> skia.Image:
        """Frame estático en t_ms con el motor ya asentado (3 s de pre-roll). Úsese con una escena nueva."""
        self.engine.warmup(t_ms)
        s = skia.Surface(self.w, self.h)
        self.render(s.getCanvas())
        return s.makeImageSnapshot()

    def _header(self, canvas):
        if self.profile.header == "none":
            return
        st = self.style
        canvas.save()
        canvas.clipRRect(self._hdr_rrect, doAntiAlias=True)
        canvas.drawImageRect(self.cover, self._hdr_box, self._sampling_linear)
        canvas.restore()
        key = (st.title, st.artist)
        cached = self._hdr_cache
        if cached is None or cached[0] != key:
            tx, avail, rows = self._hdr_geom
            entries = []
            for text, (size, base, alpha, bold) in zip((st.title, st.artist), rows):
                if text:
                    font = self.fonts.font(size, bold)
                    while font.measureText(text) > avail and len(text) > 1:
                        text = text[:-2] + "…"
                    entries.append((text, tx, base, font, skia.Paint(AntiAlias=True, Color=WHITE, Alphaf=alpha)))
            cached = (key, tuple(entries))
            self._hdr_cache = cached
        for text, tx, ty, font, paint in cached[1]:
            canvas.drawString(text, tx, ty, font, paint)

    def _item(self, canvas, L):
        st_w, k = self.stage.width(), self.k
        if L.is_gap and L.grp_op < 0.001:
            return
        blur, opacity, scale = L.blur, L.opacity, L.s.p
        mom = self._fg_mom
        if mom is not None and not (L.is_gap or L.is_credit):  # focus pull: the sung line is the one clear thing, the rest recedes
            rest = mom.focus * (1.0 - L.act)
            opacity *= 1.0 - (1.0 - MOMENT_TUNING.inactive_opacity) * rest
            blur += MOMENT_TUNING.focus_blur * rest
            scale *= 1.0 + mom.line_scale * L.act
        sigma = blur * k
        m = 0.6 * self.size + 3 * sigma
        if self.style.haze and L.act > 0.0:
            m = max(m, HAZE_ROOM_EM * self.size)
        if id(L) in self._kin_lines:
            m += KIN_PAD_EM * self.size
        if id(L) in self._fly_lines:
            m += FLY_PAD_EM * self.size
        if L.y.p + L.h < -m or L.y.p > self.stage.height() + m:
            return
        canvas.save()
        canvas.translate(0, L.y.p)
        ox = st_w if L.duet and not L.is_gap else 0.0  # transform-origin: right/left center
        canvas.translate(ox, L.h / 2)
        canvas.scale(scale, scale)
        canvas.translate(-ox, -L.h / 2)
        layer = opacity < 0.999 or sigma > 0.01
        if layer:
            self._scratch_rect.setLTRB(-m, -m, st_w + m, L.h + m)
            lp = self._p_layer
            lp.setAlphaf(opacity)
            lp.setImageFilter(self._blur_filter(sigma) if sigma > 0.01 else None)
            canvas.saveLayer(self._scratch_rect, lp)
        if L.is_gap:
            self._gap(canvas, L)
        elif L.is_credit:
            self._credit(canvas, L)
        else:
            self._line(canvas, L, self._layout(L))
        if layer:
            canvas.restore()
        canvas.restore()

    def _credit(self, canvas, L):
        """«Written by A, B» y «Provided by Apple Music»: el prefijo tenue y el nombre más claro, en pequeño."""
        csize, size = self._credit_size, self.size
        y = CREDIT_GAP_TOP * size
        p = self._p_fill
        c_bold, c_reg = _argb(0.62), _argb(0.38)
        for rows in self._credit_rows:
            for row in rows:
                base = y + self.fonts.baseline(csize)
                for word, x, bold in row:
                    blob, _ = self.fonts.text(word, csize, bold)
                    p.setColor(c_bold if bold else c_reg)
                    canvas.drawTextBlob(blob, PAD_L * size + x, base, p)
                y += LINE_H * csize
            y += 0.35 * csize

    def _gap(self, canvas, L):
        size, w = self.size, self.stage.width()
        d, gap = 0.32 * size, 0.24 * size
        gw = 3 * d + 2 * gap
        left = w - 0.15 * w - gw if L.duet else size  # con dueto siguiente, a la derecha
        cy = L.h / 2
        color_time = (self.engine.t if self.loop is None else
                      (self.loop.start_ms + self._loop_phase_ms % self.loop.duration_ms) / 1000)
        dot_rgb = (self.wordfx.interlude_color(color_time)
                   if (self.wordfx is not None and self.wordfx.intensity > 0.0) else (255, 255, 255))
        if self.loop is not None and self.wordfx is not None and self.wordfx.intensity > 0.0:
            phase = self._loop_phase_ms % self.loop.duration_ms
            fade = min(500.0, self.loop.duration_ms / 4)
            if phase > self.loop.duration_ms - fade:
                u = (phase - self.loop.duration_ms + fade) / fade
                blend = u * u * (3 - 2 * u)
                incoming = self.wordfx.interlude_color(color_time - self.loop.duration_ms / 1000)
                dot_rgb = tuple(round(a + (b - a) * blend) for a, b in zip(dot_rgb, incoming))
        canvas.save()
        canvas.translate(left + gw / 2, cy)
        canvas.scale(L.grp_sc, L.grp_sc)
        canvas.translate(-gw / 2, 0)
        p_glow, p_fill = self._p_glow, self._p_fill
        for i, dot in enumerate(L.dots):
            canvas.save()
            canvas.translate(i * (d + gap) + d / 2, dot.y * size)
            canvas.scale(dot.scale, dot.scale)
            if dot.halo_a > 0:
                p_glow.setColor(_argb(dot.halo_a * dot.op * L.grp_op, dot_rgb))
                p_glow.setMaskFilter(self._mask_blur(dot.halo_r * size / 2))
                canvas.drawCircle(0, 0, d / 2, p_glow)
            p_fill.setColor(_argb(dot.op * L.grp_op, dot_rgb))
            canvas.drawCircle(0, 0, d / 2, p_fill)
            canvas.restore()
        canvas.restore()

    def _line(self, canvas, L, lay):
        size = lay.size
        dim, unsung = self.style.dim_alpha, TUNING.unsung_alpha_active
        ba, da = dim + (1.0 - dim) * L.act, dim + (unsung - dim) * L.act
        bloom = self._bloom(size, L.act)
        m = HAZE_ROOM_EM * size if self.style.haze else BLOOM[0][0] * size * 2
        if id(L) in self._kin_lines:
            m += KIN_PAD_EM * size
        if id(L) in self._sky_lines:
            m += SKY_PAD_EM * size
        top = PAD_V * size
        lp = self._p_layer
        if bloom:
            self._scratch_rect.setLTRB(-m, -m, lay.width + m, L.h + m)
            lp.setAlphaf(1.0)
            lp.setImageFilter(bloom)
            canvas.saveLayer(self._scratch_rect, lp)
        self._block(canvas, L, lay, lay.main, lay.main_w, size, top, ba, da)
        if bloom:
            canvas.restore()
        for spot, x, base, rgb, strength in self._flying:  # after the bloom layer, whose bounds would box them in
            canvas.save()
            canvas.translate(x, base)
            self._letterfx.draw(canvas, spot, self.engine.t, rgb, strength)
            canvas.restore()
        self._flying.clear()
        if lay.bg and L.bg_op > 0.003:
            box_top = top + lay.main_h
            ox = lay.width - lay.pad_r if L.duet else lay.pad_l
            canvas.save()
            canvas.translate(ox, box_top - 0.8 * lay.bg_h * (1 - L.bg_p))  # entra deslizándose desde -80 %
            canvas.scale(0.8 + 0.2 * L.bg_p, 0.8 + 0.2 * L.bg_p)
            canvas.translate(-ox, -box_top)
            self._scratch_rect.setLTRB(-m, box_top - m, lay.width + m, box_top + lay.bg_h + m)
            lp.setAlphaf(0.4 * L.bg_op)
            lp.setImageFilter(bloom)
            canvas.saveLayer(self._scratch_rect, lp)
            self._block(canvas, L, lay, lay.bg, lay.bg_w, lay.bg_size, box_top + BG_PAD_TOP * lay.bg_size, ba, da)
            canvas.restore()
            canvas.restore()

    def _block(self, canvas, L, lay, rows, widths, size, top, ba, da):
        fx_active = self.wordfx is not None and self.wordfx.intensity > 0.0
        t_now = self.engine.t
        strain_now = self.wordfx.strain_at(t_now) if fx_active else 0.0
        mom = self._fg_mom
        kin_views = None
        if id(L) in self._kin_lines and rows is lay.main:
            if self._kin is None:
                from marea.wordfx.kinetic_bridge import KineticLines
                self._kin = KineticLines(self.fonts)
            studio, ptr = self.kin_studio, None
            if studio is not None and studio.pointer is not None:  # device px -> this line's local em, whatever the scroll and scale
                inv = skia.Matrix()
                if canvas.getTotalMatrix().invert(inv):
                    pt = inv.mapXY(*studio.pointer)
                    ptr = (pt.x() / size, pt.y() / size)
            kin_views = self._kin.line_views(L, lay, rows, widths, size, t_now, self.engine.p.reduce, L.act > 0.02, studio, ptr)
            if studio is not None and studio.anchors and self._kin.overlay:
                from marea.wordfx.render import draw_kin_anchors
                draw_kin_anchors(canvas, self._kin.overlay, size)
        for ri, (row, rw) in enumerate(zip(rows, widths)):
            x0 = lay.width - lay.pad_r - rw if L.duet else lay.pad_l  # dueto: alineado a la derecha
            line_gap, extras, cap = 0.0, None, 0.0  # moment: the letters of the sung line open gently (a held word a bit more); the row spreads about its centre, never past its free margin
            if mom is not None and mom.spacing > 0.0 and L.act > 0.0 and rw > 0.0:
                line_gap = mom.spacing * L.act * size
                extras = {i: line_gap * MOMENT_TUNING.hold_spacing * o for i, (w, _, _) in enumerate(row) if (o := self._hold_open(w)) > 0.0}
                cap = MOMENT_TUNING.spacing_margin * 2.0 * max(0.0, min(x0, lay.width - x0 - rw))
            for word, wx, ww, gap in track_row(row, line_gap, extras, cap):
                lt = top + ri * LINE_H * size
                fx_item = word.fx if word.fx is not None else getattr(word, "fx_layer", None)
                kin = kin_views.get(id(word)) if kin_views else None
                if not fx_active or fx_item is None:
                    self._word(canvas, word, x0 + wx, lt, ww, size, ba, da, gap)
                    continue
                p_fx = fx_item.params
                anti_s = TUNING.anticipation_s if p_fx.is_hero else 0.0  # same value the envelope uses to leave "idle"
                if (
                    kin is None  # a kinetic word already moves before its onset
                    and word.p == 0.0
                    and not self.wordfx_debug
                    and t_now <= fx_item.match.begin_ms / 1000.0 - anti_s - 0.05
                    and p_fx.opacity_min >= 1.0
                    and p_fx.blur_em <= 0.0
                    and p_fx.grain <= 0.0
                    and p_fx.particles <= 0.0
                    and p_fx.sparkle <= 0.0
                    and p_fx.vanish_s <= 0.0
                    and (strain_now <= 0.0 or p_fx.strain_gain <= 0.0)
                    and (p_fx.bleed_donor_s < 0.0 or t_now <= p_fx.bleed_donor_s - 0.17)
                ):
                    # Completely idle pre-onset word: identical to base draw without layer/envelope allocations.
                    self._word(canvas, word, x0 + wx, lt, ww, size, ba, da, gap)
                    continue
                self._fx_word(canvas, L, word, x0 + wx, lt, ww, size, ba, da, fx_item=fx_item, strain=strain_now, gap=gap, kin=kin)
                if self.wordfx_debug and word.fx is not None:
                    _, debug_mod, _, _ = self._get_wfx_mods()
                    debug_mod.draw_label(canvas, self.fonts, word.fx, x0 + wx, ww, lt + self.fonts.baseline(size), size)

    def _carrier_word(self, L, word, size: float, gap: float = 0.0):
        """Read-only snapshot of base renderer carrier state for `word` and its parent line `L`. `gap`: the moment's tracking, so the fill front follows the tracked letters."""
        _, _, CarrierLetter, CarrierWord = self._get_wfx_mods()
        c_letters = []
        filled = 0.0
        total_w = 0.0
        widths = [self.fonts.text(u.text, size)[1] + len(u.text) * gap for u in word.parts]
        mid = sum(widths) / 2
        classic = self.engine.p.classic  # each syllable scales about its own centre
        for u, pw in zip(word.parts, widths):
            filled += pw * u.p
            total_w += pw
            k = max(1, len(u.text))
            if word.emph:
                dy = u.y + (u.wdy[0] if u.wdy else 0.0)
                sc = u.scale * (1.0 + (u.wds[0] if u.wds else 0.0))
                c_letters.append(CarrierLetter(u.p, u.b, dy, sc, u.glow_a, u.glow_r))
            else:
                front_px = u.p * pw
                cx = 0.0
                grow = (u.scale - 1.0) / size  # base renderer scales the word about its centre: each letter drifts by this share of its offset
                for j, cw in enumerate(self.fonts.text(ch, size)[1] for ch in u.text):  # un-kerned; Fonts caches them
                    cw += gap
                    lp = min(1.0, max(0.0, (front_px - cx) / max(1.0, cw)))
                    dy = u.y + (u.wdy[j] if u.wdy else 0.0)
                    sc = u.scale * (1.0 + (u.wds[j] if u.wds else 0.0))
                    c_letters.append(CarrierLetter(lp, u.b + (u.e - u.b) * j / k, dy, sc, u.glow_a, u.glow_r,
                                                   ((cx + cw / 2 - pw / 2) if classic else (total_w - pw + cx + cw / 2 - mid)) * grow + u.x))
                    cx += cw
        front_u = min(1.0, max(0.0, filled / total_w)) if total_w > 0.0 else word.p
        return CarrierWord(tuple(c_letters), front_u, L.act, L.on, L.opacity, L.blur * self.k, L.start, L.end, word.bg), front_u

    def _fx_word(self, canvas, L, word, x, line_top, ww, size, ba, da, fx_item=None, strain: float | None = None, gap: float = 0.0, kin=None):
        """Palabra con efecto semántico (marea.wordfx): el render dibuja las letras con sus efectos y aquí se aplica el mismo
        wipe de la palabra con énfasis, así que el relleno cantado/no cantado se ve igual que en el resto de la línea."""
        render, _, _, _ = self._get_wfx_mods()
        fx_use = fx_item if fx_item is not None else word.fx
        p_fx = fx_use.params
        pad = TUNING.glow_pad_em * size  # a layer smaller than the widest halo clips it into a visible box
        if kin is not None:
            pad += KIN_PAD_EM * size  # the letters of a kinetic word travel
        bounds = skia.Rect.MakeLTRB(x - pad, line_top - pad, x + ww + pad, line_top + LINE_H * size + pad)
        carrier, front_u = self._carrier_word(L, word, size, gap)
        t_now = self.engine.t
        strain_val = self.wordfx.strain_at(t_now) if strain is None else strain
        oy = line_top + (ORIGIN_CH if word.emph else ORIGIN_SYL) * size
        backdrop = (self._backdrop(x + self.stage.left(), line_top + self.stage.top(), ww, LINE_H * size)
                    if self.wordfx.adapt_bg and not self.background.transparent else None)
        p_adapted = render.adapt_params(p_fx, backdrop)
        dark_factor = render._backdrop_dark_factor(backdrop)
        letters = render._letters_cached(self.fonts, word.text, size)
        onsets = [cl.onset_s for cl in carrier.letters]
        rms_now = self.wordfx.rms_at(t_now)
        base = line_top + self.fonts.baseline(size)
        recipe = spot = None
        if id(L) in self._fly_lines and word.fx is not None and not self.engine.p.reduce and not self._short(fx_use):
            recipe = standard_recipe(word.fx.match.categories, word.text, word.fx.match.lemma)
        if recipe is not None:
            spot = self._spot(word, letters, size, fx_use, recipe, onsets)
        if recipe in EXITS:  # a little quicker when the line is about to go
            spot.pace = exit_pace(exit_seconds(recipe), L.end - spot.end + 0.2)
        if recipe in FAMILIES:  # colored from the word's own palette, already corrected for the background
            spot.colors = (p_adapted.color_to, p_adapted.glow_color or p_adapted.color_from)  # None: the glow inherits the letters
        if recipe == "soft_heart":  # tenderness turns the letters and their glow to gold
            p_adapted = replace(p_adapted, color_from=(255, 238, 188), color_to=(255, 226, 140), osc_color=(255, 238, 188),
                                glow_color=(255, 202, 70))
        under = over = body = None
        if recipe in PAINTED:  # the letters take the colors of their sky, over the light it gives
            strength = min(1.0, self.wordfx.intensity * 1.5)
            p_adapted = replace(p_adapted, glow_color=TINTS[recipe], blur_em=0.0, trail=0.0)
            if recipe == "sky":
                # shortcut: the sun is drawn with its word, so it tints the words already drawn on the line; needs its own pass if that shows
                canvas.save()
                canvas.translate(x, base)
                self._letterfx.draw(canvas, spot, t_now, TINTS[recipe], strength)
                canvas.restore()

            def under(i, lx, ly):  # dimmed: at this style's size the full light and fire swallow the letters
                self._letterfx.aura(canvas, spot, i, lx, ly, t_now, 0.55 * strength)

            def body(i, lx, ly, color, alpha):
                return self._letterfx.paint(canvas, spot, i, lx, ly, color, alpha, t_now, strength, light=dark_factor == 0.0, bg=backdrop)
        elif recipe in LETTER_FLAMES:  # each letter's fire (or love aura) goes under it, from the moment its syllable ends
            strength = min(1.0, self.wordfx.intensity * 1.5)

            def under(i, lx, ly):
                self._letterfx.ignite(canvas, spot, i, lx, ly, t_now, strength)
        elif recipe == "photo":  # the letters develop: this focus pull stands in for the word-wide blur
            strength = min(1.0, self.wordfx.intensity * 1.5)
            p_adapted = replace(p_adapted, blur_em=0.0)
            spot.invert = fx_config.FX.focus_invert and word.fx.match.lemma in UNFOCUS

            def body(i, lx, ly, color, alpha):
                return self._letterfx.develop(canvas, spot, i, lx, ly, color, alpha, t_now, strength)
        elif recipe in ("liquid", "flight"):  # water fills the letters then melts them; flight floats them then takes them away
            strength = min(1.0, self.wordfx.intensity * 1.5)
            exit_s = exit_seconds(recipe)
            past = (t_now - spot.end) / spot.pace
            gone = smoothstep(past / 0.4) * (1.0 - smoothstep((past - exit_s) / REFORM_S))
            if gone > 0.0:  # the halo and the echoes keep the letter's shape where it was: they leave with it
                p_adapted = replace(p_adapted, glow=p_adapted.glow * (1.0 - gone), trail=p_adapted.trail * (1.0 - gone))
            if recipe == "liquid":
                def body(i, lx, ly, color, alpha):
                    return self._letterfx.pour(canvas, spot, i, lx, ly, color, alpha, t_now, strength, water=spot.colors[0],
                                               behind=self._behind)
            else:
                bounds.outset(0.0, FLIGHT_PAD_EM * size)  # the word's own layer must not cut the take-off
                p_adapted = replace(p_adapted, trail=0.0)  # the base echoes stay put under floating letters and read as a misprint

                def body(i, lx, ly, color, alpha):
                    return self._letterfx.soar(canvas, spot, i, lx, ly, color, alpha, t_now, strength)
        elif recipe == "cloud":  # the letters themselves deform into cloud
            strength = min(1.0, self.wordfx.intensity * 1.5)

            def body(i, lx, ly, color, alpha):
                return self._letterfx.morph(canvas, spot, i, lx, ly, color, alpha, t_now, strength, tint=dark_factor > 0.0)

            def over(i, lx, ly):
                self._letterfx.weather(canvas, spot, i, lx, ly, t_now, strength)
        simple_wipe = (
            (front_u <= 0.0 or front_u >= 1.0)
            and p_fx.grain <= 0.0
            and p_fx.blur_em <= 0.0
            and p_fx.fracture <= 0.0
            and abs(p_fx.chromatic_em) == 0.0
            and p_fx.trail <= 0.0
            and (strain_val <= 0.0 or p_fx.strain_gain <= 0.0)
        )
        if simple_wipe:
            wipe_a = ba if front_u >= 1.0 else da
            render.draw_word_fx(canvas, self.fonts, fx_use, letters, x, base, size, t_now, rms_now,
                                self.engine.p.reduce, strain=strain_val, onsets=onsets,
                                backdrop=backdrop, carrier=carrier, origin_y=oy, wipe_alpha=wipe_a,
                                include_particles=False, adapted_params=p_adapted, dark_factor=dark_factor, track_px=gap, kin=kin,
                                under=under, over=over, body=body)
        else:
            canvas.saveLayer(bounds, None)
            render.draw_word_fx(canvas, self.fonts, fx_use, letters, x, base, size, t_now, rms_now,
                                self.engine.p.reduce, strain=strain_val, onsets=onsets,
                                backdrop=backdrop, carrier=carrier, origin_y=oy,
                                include_particles=False, adapted_params=p_adapted, dark_factor=dark_factor, track_px=gap, kin=kin,
                                under=under, over=over, body=body)
            fw = FW * max(0.35, min(1.8, p_fx.fill_edge_softness))
            self._p_dstin.setShader(self._wipe(x, ww, front_u, ba, da, size, fw=fw))
            canvas.drawRect(bounds, self._p_dstin)
            canvas.restore()
        p_wipe_a = da + (ba - da) * min(1.0, max(0.0, front_u))
        if word.fx is None or p_fx.leading_sparkle:
            fw = FW * max(0.35, min(1.8, p_fx.fill_edge_softness))
            self._sparkle(canvas, word, x, base, line_top, [self.fonts.text(u.text, size)[1] + len(u.text) * gap for u in word.parts],
                          size, fw, ba, self._glow_rgb())
        if p_fx.streak > 0.0 and not self.engine.p.reduce:  # overlay light, outside the wipe mask; thickness follows the output size
            render.draw_word_streak(canvas, fx_use, x, base, ww, size, t_now, front_u, res_scale=self.ref / 1080.0,
                                    wipe_alpha=p_wipe_a, adapted_params=p_adapted, dark_factor=dark_factor)
        if recipe == "sky":  # already drawn behind its word
            return
        if recipe is not None:
            rgb = spot.colors[0] if recipe in FAMILIES else TINTS[recipe] if backdrop is None else adapt(TINTS[recipe], backdrop)
            lit = ba if recipe == "photo" else p_wipe_a  # a flash goes off before any of its word is filled
            self._flying.append((spot, x, base, rgb, min(1.0, self.wordfx.intensity * 1.5) * min(1.0, lit)))
        if (recipe is None or recipe in FAMILIES) and (p_fx.particles > 0 or p_fx.sparkle > 0):  # a borrowed effect replaces them
            render.draw_word_particles(canvas, fx_use, letters, x, base, size, t_now, self.engine.p.reduce,
                                       onsets=onsets, backdrop=backdrop, carrier=carrier, wipe_alpha=p_wipe_a,
                                       adapted_params=p_adapted, dark_factor=dark_factor, track_px=gap)

    def _spot(self, word, letters, size, fx_item, recipe, onsets):
        """Where the word's flying effect lives, in the word's own px; kept because the glint's outline points are costly."""
        begin, end = fx_item.match.begin_ms / 1000.0, fx_item.match.end_ms / 1000.0
        key = word.text, size, begin
        spot = self._spots.get(key)
        if spot is None:
            font = self.fonts.font(size)
            ink = skia.Rect.MakeEmpty()
            font.measureText(word.text, bounds=ink)
            top, bottom = ink.top(), ink.bottom()
            if recipe.endswith("_heart"):  # hearts rise from the top of small text instead of covering it
                top, bottom = ink.top() - 0.35 * size, ink.top() + 0.2 * size
            spot = self._spots[key] = Spot(word.text, size * FLY_SCALE, font, ink.left(), ink.right(), top, bottom,
                                           tuple((lt.x, lt.w) for lt in letters), begin, end, fx_item.params.seed, recipe,
                                           windows=tuple((onset, 0.0) for onset in onsets) if len(onsets) == len(letters) else (),
                                           ends=getattr(word, "syllable_ends", None) or tuple(part.e for part in word.parts for _ in part.text),
                                           valence=self.wordfx.feeling(fx_item.match.line, begin), gain=self._flashes.get(begin, 1.0))
        return spot

    def _wipe(self, x, w, p, ba, da, size, a=1.0, fw=FW, rgb=(255, 255, 255)):
        """Máscara del prototipo: gradiente horizontal de alpha ba→da con borde de `fw` em que avanza con p."""
        x1 = x + p * (w + fw * size) - fw * size
        return skia.GradientShader.MakeLinear([(x1, 0), (x1 + fw * size, 0)], [_argb(a * ba, rgb), _argb(a * da, rgb)])

    def _hold_extra(self, word) -> float:
        """0..1 while a held word of the active moment keeps glowing after it ended: full for the first 30 % of the extension, then a slow ease out.
        (The engine's own glow spring dies the instant the syllable ends; this runs on song time only, so preview and export agree.)"""
        mom = self._fg_mom
        if mom is None or not mom.holds:
            return 0.0
        h = mom.holds.get(round(word.b * 1000))
        t = self.engine.t
        if h is None or not h[0] <= t < h[1]:
            return 0.0
        return 1.0 - smoothstep(((t - h[0]) / (h[1] - h[0]) - 0.3) / 0.7)

    def _hold_open(self, word) -> float:
        """0..1 openness of a held word's letters: rises over the sung note, then follows the glow extension's ease-out (both are 1 at the note's end)."""
        mom = self._fg_mom
        if mom is None or not mom.holds:
            return 0.0
        h = mom.holds.get(round(word.b * 1000))
        t = self.engine.t
        if h is None or t < word.b or t >= h[1]:
            return 0.0
        if t < h[0]:
            return smoothstep((t - word.b) / max(1e-6, h[0] - word.b))
        return self._hold_extra(word)

    def _word(self, canvas, word, x, line_top, ww, size, ba, da, gap: float = 0.0):
        """`gap`: px of tracking after every letter (moments); `ww` already includes it."""
        base = line_top + self.fonts.baseline(size)
        p_fill, p_wipe_fill = self._p_fill, self._p_wipe_fill
        p_glow, p_wipe_glow = self._p_glow, self._p_wipe_glow
        tint = self._glow_rgb()
        rgb, gg = self._text_rgb, self.style.glow_gain * self._gg_mult
        hx = self._hold_extra(word) * MOMENT_TUNING.hold_glow  # held note: the glow it ended with, kept alive
        if not word.emph:
            fw = (FW_SOFT if word.soft else FW) * word.edge
            classic = self.engine.p.classic  # the original fill: every syllable has its own wipe and its own scale origin
            last_u = word.parts[-1]
            blobs = [self.fonts.text(u.text, size, track=gap) for u in word.parts]
            total = sum(pw for _, pw in blobs)
            front = sum(pw * u.p for u, (_, pw) in zip(word.parts, blobs)) / total if total else 0.0
            # one wipe and one origin for the whole word: its syllables share the edge and never move apart
            x0, ox = x, x + total / 2
            for u, (blob, pw) in zip(word.parts, blobs):
                f, wx, wl, org = (u.p, x, pw, x + pw / 2) if classic else (front, x0, total, ox)
                if f <= 0.0:
                    p_fill.setColor(_argb(da, rgb))
                    text = p_fill
                    glow = None  # nothing sung yet, nothing glows
                elif f >= 1.0:
                    p_fill.setColor(_argb(ba, rgb))
                    text = p_fill
                    ga, gr = u.glow_a, u.glow_r
                    if hx > 0.0 and u is last_u:
                        g_end = TUNING.glow_end_level * (1.0 + TUNING.sustain_glow * u.sus) * hx
                        if TUNING.glow_alpha * g_end > ga:
                            ga, gr = min(1.0, TUNING.glow_alpha * g_end), TUNING.glow_radius + TUNING.glow_radius_gain * g_end
                    if ga > 0:
                        p_glow.setColor(_argb(ga * gg * ba, tint))
                        p_glow.setMaskFilter(self._mask_blur(gr * self.k / 2))
                        glow = p_glow
                    else:
                        glow = None
                else:
                    p_wipe_fill.setShader(self._wipe(wx, wl, f, ba, da, size, fw=fw, rgb=rgb))
                    text = p_wipe_fill
                    if u.glow_a > 0:
                        p_wipe_glow.setShader(self._wipe(wx, wl, f, ba, 0.0, size, u.glow_a * gg, fw, tint))  # unsung side of the word: no halo
                        p_wipe_glow.setMaskFilter(self._mask_blur(u.glow_r * self.k / 2))
                        glow = p_wipe_glow
                    else:
                        glow = None
                self._glyphs(canvas, u, blob, x, base, org, size, line_top + ORIGIN_SYL * size, text, glow, gap)
                x += pw
            self._sparkle(canvas, word, x0, base, line_top, [pw for _, pw in blobs], size, fw, ba, tint)
            return
        # palabra con énfasis: una sola máscara para la palabra, las letras se animan dentro
        pad = TUNING.glow_pad_em * size
        bounds = self._scratch_rect
        bounds.setLTRB(x - pad, line_top - pad, x + ww + pad, line_top + LINE_H * size + pad)
        canvas.saveLayer(bounds, None)
        cx, filled = x, 0.0  # filled: px de la palabra ya rellenos; cada letra aporta su ancho real, no una fracción igual
        n_parts = len(word.parts)
        for ci, c in enumerate(word.parts):
            blob, pw = self.fonts.text(c.text, size, track=gap)
            ga, gr = c.glow_a, c.glow_r
            if hx > 0.0 and c.p >= 1.0:  # the halo is centred on the last letter, like the engine's own at the end of the word
                g_end = TUNING.glow_end_level * hx / (1.0 + (n_parts - 1 - ci) * 0.9)
                if TUNING.emph_glow_alpha * g_end > ga:
                    ga, gr = min(1.0, TUNING.emph_glow_alpha * g_end), TUNING.emph_glow_radius + TUNING.emph_glow_radius_gain * g_end
            if ga > 0:
                p_glow.setColor(_argb(ga * gg, tint))
                p_glow.setMaskFilter(self._mask_blur(gr * self.k / 2))
                glow = p_glow
            else:
                glow = None
            self._glyphs(canvas, c, blob, cx, base, cx + pw / 2, size, line_top + ORIGIN_CH * size,
                         self._p_white, glow, gap)
            cx += pw
            filled += pw * c.p
        self._p_dstin.setShader(self._wipe(x, ww, filled / ww if ww else 0.0, ba, da, size, fw=FW * word.edge))
        canvas.drawRect(bounds, self._p_dstin)
        canvas.restore()
        self._sparkle(canvas, word, x, base, line_top, [self.fonts.text(c.text, size, track=gap)[1] for c in word.parts], size, FW * word.edge,
                      ba, tint)

    def _sparkle(self, canvas, word, x, base, line_top, widths, size, fw, ba, tint):
        """The trails on the fill of `word`, riding the word's own bounce."""
        st, t = self.style, self.engine.t
        if not st.sparkle or st.sparkle_amt <= 0.0 or not word.b < t < word.hand_off + sparkle.FADE_OUT_S:
            return
        u = word.parts[0]
        ox, oy = x + sum(widths) / 2, line_top + ORIGIN_SYL * size
        canvas.save()
        if not word.emph:
            canvas.translate(ox, oy + u.y * size)
            canvas.scale(u.scale, u.scale)
            canvas.translate(-ox, -oy)
        sparkle.draw(canvas, word.parts, widths, x, base - 0.5 * self.fonts.x_height(size), size, fw * size, word.b, word.hand_off,
                     t, tint, st.sparkle_amt * ba, st.sparkle_size, self.engine.p.reduce, self.engine.fill_at)
        canvas.restore()

    def _glyphs(self, canvas, u, blob, x, base, ox, size, oy, text, glow, gap: float = 0.0):
        """`ox`, `oy`: the point the part scales about (a regular word's centre, an emphasised letter's own)."""
        canvas.save()
        canvas.translate(ox + u.x * size, oy + u.y * size)
        canvas.scale(u.scale, u.scale)
        canvas.translate(-ox, -oy)
        if u.wdy is None:
            if glow:
                canvas.drawTextBlob(blob, x, base, glow)
            canvas.drawTextBlob(blob, x, base, text)
        else:  # capa por carácter (motion): cada letra sube / crece sobre su propio centro, dentro del movimiento de la sílaba
            cx = x  # ponytail: se parte por code point; marcas combinantes se separarían de su base (agrupar si aparece)
            for ch, dy, ds in zip(u.text, u.wdy, u.wds):
                cblob, cw = self.fonts.text(ch, size)  # sin kerning: los anchos suman lo mismo que el bloque de la sílaba
                canvas.save()
                canvas.translate(cx + cw / 2, oy + dy * size)
                canvas.scale(1 + ds, 1 + ds)
                canvas.translate(-(cx + cw / 2), -oy)
                if glow:
                    canvas.drawTextBlob(cblob, cx, base, glow)
                canvas.drawTextBlob(cblob, cx, base, text)
                canvas.restore()
                cx += cw + gap
        canvas.restore()
