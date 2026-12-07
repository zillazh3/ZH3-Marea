"""AlbumScene: one continuous picture for a whole album, built from one ordinary `Scene` per song.

The album clock runs in album time. A song's own Scene is driven with its local time (`album - start - audio offset`), so lyrics,
springs and cinematic intervals behave exactly as in a single-song export. What the album adds is the hand-over at each boundary:

* the cover background keeps ONE motion across songs (each song's Scene is shifted so its background runs on album time), and
  between two different looks the outgoing and incoming backgrounds are mixed in OKLab over `transition_ms` centred on the boundary
  (normal <-> cinematic included); two songs sharing a cover show no change at all;
* the header and lyric block of the outgoing song fade out while the incoming one fades in, over the same window;
* the watermark is drawn once, its dodge blended across both songs.

Each song renders with its own look (`AlbumProject.look_for`): Standard, Chroma Kinetic or Pliegue. A hand-over between two
Standard songs is the one above. As soon as one of the two is a full-frame style the hand-over is staggered, because two such
lyric layers on top of each other cannot be read: the outgoing frame dissolves (OKLab) into the incoming song's backdrop, then
the incoming frame comes out of it. The watermark goes on top, once.

Every frame is a pure function of the album time (after `warmup`), which is what lets the renderer work in chunks.
"""
from __future__ import annotations

import copy
import hashlib
import struct
from dataclasses import replace

import skia

from marea.album.audio import extract_cover
from marea.album.model import AlbumProject
from marea.demo_cover import demo_cover
from marea.engine.engine import Params
from marea.model.lyrics import Lyrics
from marea.album.moments import _wordfx_library, plan_for_track
from marea.model.moments import MomentPlan
from marea.presets.look import full_frame_options
from marea.project import ClipProject
from marea.render.scene import Scene
from marea.render.text import Fonts
from marea.wordfx.palette import dominant_colors

LEAD_MS = 1000  # a song's Scene is created this long before its transition window opens, so it is already settled
MAX_BACKGROUNDS = 4  # blurred cover layers kept for reuse (one per distinct cover)

_OKLAB_MIX = """
uniform shader a;
uniform shader b;
uniform float t;
float3 toLin(float3 c) { return mix(c / 12.92, pow((c + 0.055) / 1.055, float3(2.4)), step(0.04045, c)); }
float3 toSrgb(float3 c) { return mix(c * 12.92, 1.055 * pow(c, float3(1.0 / 2.4)) - 0.055, step(0.0031308, c)); }
float3 toLab(float3 c) {
    float l = 0.4122214708 * c.r + 0.5363325363 * c.g + 0.0514459929 * c.b;
    float m = 0.2119034982 * c.r + 0.6806995451 * c.g + 0.1073969566 * c.b;
    float s = 0.0883024619 * c.r + 0.2817188376 * c.g + 0.6299787005 * c.b;
    l = sign(l) * pow(abs(l), 1.0 / 3.0); m = sign(m) * pow(abs(m), 1.0 / 3.0); s = sign(s) * pow(abs(s), 1.0 / 3.0);
    return float3(0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
                  1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
                  0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s);
}
float3 fromLab(float3 c) {
    float l = c.x + 0.3963377774 * c.y + 0.2158037573 * c.z;
    float m = c.x - 0.1055613458 * c.y - 0.0638541728 * c.z;
    float s = c.x - 0.0894841775 * c.y - 1.2914855480 * c.z;
    l = l * l * l; m = m * m * m; s = s * s * s;
    return float3(4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
                 -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
                 -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s);
}
half4 main(float2 p) {
    float3 ca = a.eval(p).rgb, cb = b.eval(p).rgb;
    float3 mixed = fromLab(mix(toLab(toLin(ca)), toLab(toLin(cb)), t));
    return half4(half3(toSrgb(clamp(mixed, 0.0, 1.0))), 1.0);
}
"""
_effect: skia.RuntimeEffect | None = None


def mix_effect() -> skia.RuntimeEffect:
    """The OKLab mix shader, compiled once per process. Mixing in a perceptual space keeps red -> blue from passing through mud."""
    global _effect
    if _effect is None:
        result = skia.RuntimeEffect.MakeForShader(_OKLAB_MIX)
        if isinstance(result, tuple):  # (effect, error) on some skia-python builds
            result = result[0]
        if result is None:
            raise RuntimeError("OKLab mix shader failed to compile")
        _effect = result
    return _effect


def smoothstep(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3.0 - 2.0 * x)


class AlbumEngine:
    """The slice of `Engine` the preview and the renderer drive: album time, `warmup`, `advance`. Anything else (the debug overlay's
    items / active line) is answered by the engine of the song that is playing."""

    def __init__(self, scene: "AlbumScene"):
        self._scene = scene

    @property
    def t(self) -> float:
        return self._scene._t

    def warmup(self, t_ms, dt=1 / 60, preroll_ms=3000):
        self._scene._seek(t_ms, dt, preroll_ms)

    def advance(self, dt, running=True):
        self._scene._advance(dt, running)

    def is_settled(self) -> bool:
        return all(s.engine.is_settled() for s in self._scene._scenes.values())

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._scene._dominant().engine, name)


class AlbumScene:
    def __init__(self, album: AlbumProject, size: tuple[int, int], *, ctx=None, params: Params | None = None,
                 transition_ms: float = 2000.0, async_video: bool = False, on_video_frame=None,
                 moment_plans: dict[int, MomentPlan | None] | None = None, bridge_moments: bool = False,
                 wordfx_plans: dict | None = None):
        """`album.timing` must describe `album.tracks`. `ctx` is a render context (`marea.render.gpu`); without it everything is raster.
        `params.reduce` is the album's reduced motion; the rest of each song's motion comes from its look. `wordfx_plans`:
        `album.wordfx.album_wordfx_plans`, built once by the caller."""
        timing = album.timing
        if timing is None or len(timing.lengths) != len(album.tracks) or not album.tracks:
            raise ValueError("The album's timing table does not match its tracks")
        self.album, self.timing, self.w, self.h = album, timing, *size
        self.ctx, self.gpu = ctx, bool(ctx and ctx.gpu)
        self.params, self.async_video, self.on_video_frame = params or Params(), async_video, on_video_frame
        self.wordfx_plans = dict(wordfx_plans or {})
        self._wm_fonts = Fonts("")  # the watermark does not change typeface with the song
        self.transition_ms = float(transition_ms)
        self.bridge_moments = bridge_moments  # only for a plan this scene builds itself; the callers' plans already carry it
        self.engine = AlbumEngine(self)
        self._t = 0.0
        self._scenes: dict[int, Scene] = {}
        self._clips: dict[int, ClipProject] = {}
        self._backgrounds: dict[tuple, object] = {}  # background key -> shared Background
        self._cover_keys: dict[int, str] = {}
        self._moment_plans: dict[int, MomentPlan | None] = dict(moment_plans or {})  # built once by the caller (see marea.album.moments)
        self._wordfx_lib = None  # loaded once for the emotion score of every song's moments (False = unavailable)
        self._mix: tuple[skia.Surface, skia.Surface] | None = None
        # what the Preview widget reads off a Scene
        self.clip_start_ms = None
        self.loop_watermark = True
        self.cinematic_bg = None
        self.wordfx_debug = False
        self.chroma = None  # a window can mix styles: the preview keeps ticking like it does for Standard
        self.canvas_transparent = False
        from marea.model.background import BackgroundConfig
        self.background = BackgroundConfig()

    # ---- the timing table ----
    @property
    def n(self) -> int:
        return len(self.album.tracks)

    def start_ms(self, i: int) -> float:
        return self.timing.start_ms(i)

    def offset_ms(self, i: int) -> float:
        return self.album.tracks[i].offset_ms

    def local_ms(self, i: int, t_ms: float) -> float:
        """Song-local lyric time of album time `t_ms`: file_ms = song_ms + offset, and the file starts at the song's album start."""
        return t_ms - self.start_ms(i) - self.offset_ms(i)

    def window_ms(self, k: int) -> float:
        """Length of the transition into song `k` (>= 1): never more than either song, so windows of neighbouring boundaries never overlap."""
        return min(self.transition_ms, self.timing.duration_ms(k - 1), self.timing.duration_ms(k))

    def transition(self, t_ms: float) -> tuple[int, float] | None:
        """(k, s) while album time is inside the window around the start of song `k`: s in (0, 1) is how far the picture has moved
        from song k-1 to song k. None outside every window."""
        i = self.timing.track_at(int(t_ms * self.timing.rate / 1000))
        for k in (i, i + 1):
            if 1 <= k < self.n:
                half = self.window_ms(k) / 2
                lo = self.start_ms(k) - half
                if lo <= t_ms <= self.start_ms(k) + half:
                    return k, smoothstep((t_ms - lo) / (2 * half)) if half > 0 else 1.0
        return None

    def track_at(self, t_ms: float) -> int:
        return self.timing.track_at(int(t_ms * self.timing.rate / 1000))

    def _wanted(self, t_ms: float) -> set[int]:
        """Songs that can show up in a frame near `t_ms`: the current one, plus the neighbour a transition window is about to open on."""
        i = self.track_at(t_ms)
        out = {i}
        if i + 1 < self.n and t_ms >= self.start_ms(i + 1) - self.window_ms(i + 1) / 2 - LEAD_MS:
            out.add(i + 1)
        if i >= 1 and t_ms <= self.start_ms(i) + self.window_ms(i) / 2:
            out.add(i - 1)
        return out

    def _dominant(self) -> Scene:
        return self._scene(self.track_at(self._t * 1000))

    # ---- one Scene per song, created on demand and closed when no longer needed ----
    def _clip(self, i: int) -> ClipProject:
        if i not in self._clips:
            at = self.album.tracks[i]
            clip = at.clip
            if clip is None:  # a song without lyrics still gets its picture: cover, title and artist
                cover = None
                if at.info.has_cover and (png := extract_cover(at.info.path)):
                    cover = skia.Image.MakeFromEncoded(skia.Data.MakeWithCopy(png))
                clip = ClipProject(Lyrics([]), at.title, at.artist, cover or demo_cover(label=False))
            self._clips[i] = clip
        return self._clips[i]

    def _cover_key(self, i: int) -> str:
        if i not in self._cover_keys:
            self._cover_keys[i] = hashlib.sha1(bytes(self._clip(i).cover.encodeToData())).hexdigest()
        return self._cover_keys[i]

    def _soften_edges(self, i: int, cin):
        """A memory that starts at the song's first instant (or ends at its last) would pop in/out halfway through the crossfade,
        where the neighbour is only half visible. Its fade is stretched to half the transition window so the two ramps add up smoothly."""
        half = self.transition_ms / 2
        length = self.album.timing.duration_ms(i)
        ivs = [iv for iv in cin.intervals if (iv.start_ms < 50 and iv.fade_in_ms < half) or (iv.end_ms > length - 50 and iv.fade_out_ms < half)]
        if not ivs:
            return cin
        cin = copy.deepcopy(cin)  # never touch the user's project
        for iv in cin.intervals:
            if iv.start_ms < 50:
                iv.fade_in_ms = max(iv.fade_in_ms, half)
            if iv.end_ms > length - 50:
                iv.fade_out_ms = max(iv.fade_out_ms, half)
        return cin

    def _moment_plan(self, i: int) -> MomentPlan | None:
        """The emotional moments of song `i`: the plan the caller built (with the song's audio, once: `album_moment_plans`) or, without
        one, lyrics and emotion only. It never starts before the transition into the song ends and, unless `bridge_moments`, it is released
        before the transition out of it opens; with it, the last moment dissolves with the song through the crossfade instead."""
        if self.album.look_for(i).mode != "standard":
            return None  # moments grade and move the cover picture, which the full-frame styles do not draw
        if i not in self._moment_plans:
            self._moment_plans[i] = plan_for_track(self.album, i, self.transition_ms, lib=self._library(), bridge=self.bridge_moments)
        return self._moment_plans[i]

    def _library(self):
        if self._wordfx_lib is None:
            self._wordfx_lib = _wordfx_library() or False
        return self._wordfx_lib or None

    def _lost_before(self, i: int) -> float:
        """Seconds of background motion the moments of the earlier songs slowed down: the shared background must not jump at a boundary."""
        if self.params.reduce:
            return 0.0  # reduced motion: moments never slow the background (see Scene._moments_now)
        return sum(p.total_lost_s for k in range(i)
                   if not self.album.look_for(k).params.reduce and (p := self._moment_plan(k)) is not None)

    def _scene(self, i: int) -> Scene:
        if i not in self._scenes:
            self._scenes[i] = self._build_scene(i)
            self._warm(i, 3000)
        return self._scenes[i]

    def _build_scene(self, i: int) -> Scene:
        clip, at, look = self._clip(i), self.album.tracks[i], self.album.look_for(i)
        style = replace(look.style, title=at.title, artist=at.artist, **self.album.watermark.style_fields())
        params = replace(look.params, reduce=look.params.reduce or self.params.reduce)
        common = dict(gpu=self.gpu, wordfx=self.wordfx_plans.get(i))
        if look.mode != "standard":
            # no cinematic, video or moments: the full-frame styles paint the whole canvas from the lyrics and the cover colors
            options = full_frame_options(look, chorus=at.chorus, glitch_spans=at.glitch_spans, reduced=self.params.reduce,
                                         palette=dominant_colors(clip.cover))
            sc = Scene(clip.lyrics, clip.cover, (self.w, self.h), params, style, chroma=options, **common)
            sc.wm_fonts = self._wm_fonts
            return sc
        cin = self._soften_edges(i, clip.cinematic.resolved(0.0, self.timing.duration_ms(i) - self.offset_ms(i))) if clip.cinematic.enabled else None
        background = clip.background
        if background.transparent:  # an album video has no alpha: the cover instead (the Album page warns about it)
            background = replace(background, source="cover")
        sc = Scene(clip.lyrics, clip.cover, (self.w, self.h), params, style, cinematic=cin, background=background,
                   async_video=self.async_video, on_video_frame=self.on_video_frame, moments=self._moment_plan(i), **common)
        sc.wm_fonts = self._wm_fonts
        key = self._bg_key(i)
        shared = self._backgrounds.get(key)
        if shared is None:
            self._backgrounds[key] = shared = sc.bg
            if len(self._backgrounds) > MAX_BACKGROUNDS:  # drop the oldest one no live scene uses
                live = {id(s.bg) for s in self._scenes.values()} | {id(shared)}
                for k in [k for k, b in self._backgrounds.items() if id(b) not in live][:len(self._backgrounds) - MAX_BACKGROUNDS]:
                    del self._backgrounds[k]
        sc.bg = shared  # same cover and treatment -> the very same blurred layers, hence the very same pixels
        sc.bg_phase_s = (self.start_ms(i) + self.offset_ms(i)) / 1000.0 - self._lost_before(i)  # local clock + this = album clock
        return sc

    def _bg_key(self, i: int) -> tuple:
        st = self.album.look_for(i).style
        return self._cover_key(i), st.bg_blur, st.bg_veil, st.bg_sat, st.bg_speed

    def _warm(self, i: int, preroll_ms: float, dt: float = 1 / 60):
        local = self.local_ms(i, self._t * 1000)
        sc = self._scenes[i]
        sc.engine.warmup(max(0.0, local), dt, preroll_ms)  # the engine cannot start before its own 0
        if sc.chroma is not None:
            sc.engine.t = max(0.0, local) / 1000  # a full-frame style is drawn from t alone: exactly the album clock

    def _sync(self, warm_all: bool = False, dt: float = 1 / 60, preroll_ms: float = 3000):
        wanted = self._wanted(self._t * 1000)
        for i in [i for i in self._scenes if i not in wanted]:
            self._scenes.pop(i).close()
        for i in sorted(wanted):
            if i not in self._scenes:
                self._scene(i)  # created warm
            elif warm_all:
                self._warm(i, preroll_ms, dt)

    # ---- time ----
    def _seek(self, t_ms: float, dt: float, preroll_ms: float):
        self._t = max(0.0, t_ms) / 1000
        self._sync(warm_all=True, dt=dt, preroll_ms=preroll_ms)

    def _advance(self, dt: float, running: bool):
        if running:
            self._t += dt
        self._sync()
        t_ms = self._t * 1000
        for i, sc in self._scenes.items():
            local = self.local_ms(i, t_ms)
            e = sc.engine
            if running and local > 0:
                e.advance(dt, running=True)
                if abs(e.t * 1000 - local) > 1e-6:
                    e.t = local / 1000  # the album clock is the truth: no accumulated drift, and a song that just started begins exactly on time
            else:
                e.advance(dt, running=False)  # before its own 0 (or paused) the springs still settle
            if sc.chroma is not None:
                e.t = max(0.0, local) / 1000

    # ---- drawing ----
    def _plan(self) -> tuple[int, float]:
        """(k, s): the frame blends song k-1 into song k by s. s is 0 or 1 when one song is on its own (k is then that song or its successor)."""
        t_ms = self._t * 1000
        tr = self.transition(t_ms)
        if tr is None:
            return self.track_at(t_ms), 1.0  # a single song: "fully song k"
        return tr

    def render(self, canvas: skia.Canvas):
        k, s = self._plan()
        if s >= 1.0 or s <= 0.0 or k < 1:
            self._scene(k if s >= 1.0 or k < 1 else k - 1).render(canvas)  # a plain single-song frame, also exactly at a window's edges
            return
        a, b = self._scene(k - 1), self._scene(k)
        dodge = max(a.watermark_dodge() * (1.0 - s), b.watermark_dodge() * s)
        if a.chroma is None and b.chroma is None:
            self._background(canvas, k, a, b, s)
            a.render_foreground(canvas, 1.0 - s)
            b.render_foreground(canvas, s)
            (b if s >= 0.5 else a)._watermark(canvas, dodge=dodge)
            return
        sa, sb = self._surfaces()  # one lyric layer at a time: out into the incoming backdrop, then the incoming song out of it
        if s < 0.5:
            a.render(sa.getCanvas(), watermark=False)
            b.render_backdrop(sb.getCanvas())
            self._mix_onto(canvas, smoothstep(2.0 * s))
        else:
            b.render_backdrop(sa.getCanvas())
            b.render(sb.getCanvas(), watermark=False)
            self._mix_onto(canvas, smoothstep(2.0 * s - 1.0))
        rgb = tuple(round(x + (y - x) * s) for x, y in zip(a.watermark_rgb(), b.watermark_rgb()))
        halo = (1.0 - s) * (a.chroma is None) + s * (b.chroma is None)
        b._watermark(canvas, dodge=dodge, rgb=rgb, shadow=halo)

    def render_background(self, canvas: skia.Canvas):
        """Just the (possibly mixed) background of the current frame."""
        k, s = self._plan()
        if s >= 1.0 or s <= 0.0 or k < 1:
            self._scene(k if s >= 1.0 or k < 1 else k - 1).render_background(canvas)
            return
        self._background(canvas, k, self._scene(k - 1), self._scene(k), s)

    def _same_look(self, k: int, a: Scene, b: Scene) -> bool:
        t_ms = self._t * 1000
        plain = all(sc.bgvideo is None and (sc.cinematic_bg is None or not sc.cinematic_bg.active_at(self.local_ms(i, t_ms)))
                    for i, sc in ((k - 1, a), (k, b)))
        calm = a._moments_now() is None and b._moments_now() is None  # a moment still showing must fade with its song, not pop off at s = 1
        return plain and calm and self._bg_key(k - 1) == self._bg_key(k)

    def _background(self, canvas: skia.Canvas, k: int, a: Scene, b: Scene, s: float):
        if self._same_look(k, a, b):
            a.render_background(canvas)  # one cover, no cinematic: nothing to blend, nothing may change
            return
        sa, sb = self._surfaces()
        a.render_background(sa.getCanvas())
        b.render_background(sb.getCanvas())
        self._mix_onto(canvas, s)

    def _surfaces(self) -> tuple:
        if self._mix is None:
            make = self.ctx.make_surface if self.ctx is not None else skia.Surface
            self._mix = (make(self.w, self.h), make(self.w, self.h))
        return self._mix

    def _mix_onto(self, canvas: skia.Canvas, s: float):
        """OKLab mix of the two offscreen surfaces: 0 = the first, 1 = the second."""
        sa, sb = self._mix
        sampling = skia.SamplingOptions(skia.FilterMode.kNearest)
        kids = skia.VectorRuntimeEffectChildPtr([skia.RuntimeEffectChildPtr(sa.makeImageSnapshot().makeShader(sampling)),
                                                 skia.RuntimeEffectChildPtr(sb.makeImageSnapshot().makeShader(sampling))])
        shader = mix_effect().makeShader(skia.Data.MakeWithCopy(struct.pack("f", s)), skia.SpanRuntimeEffectChildPtr(kids))
        canvas.drawPaint(skia.Paint(Shader=shader))

    def snapshot(self, t_ms: float) -> skia.Image:
        """One frame at album time `t_ms` with every song's engine settled (for tests and stills)."""
        self.engine.warmup(t_ms)
        s = skia.Surface(self.w, self.h)
        self.render(s.getCanvas())
        return s.makeImageSnapshot()

    def close(self):
        for sc in self._scenes.values():
            sc.close()
        self._scenes.clear()
        self._mix = None
