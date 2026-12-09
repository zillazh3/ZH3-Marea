"""Preview en vivo (9:16, 16:9 o 1:1): mismo Scene y mismo motor que el export, a paso fijo de 1/60 s y resolución reducida."""
import os
from collections import deque
from dataclasses import replace
from time import perf_counter

from PySide6.QtCore import QElapsedTimer, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFontDatabase, QImage, QKeySequence, QMatrix4x4, QPainter, QPainterPath, QPen, QPixmap,
                           QShortcut, QSurfaceFormat)
from PySide6.QtOpenGL import QOpenGLTextureBlitter
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QWidget

from marea.audio.loop import loop_local
from marea.audio.player import PreviewAudioPlayer
from marea.engine.engine import Params
from marea.export.ffmpeg import ALPHA_TARGETS
from marea.model.chroma import ChromaOptions
from marea.model.loop import HZ, LoopSpec
from marea import accel
from marea.render.gpu import make_context
from marea.render.scene import Scene, Style
from marea.model.moments import mark_start
from marea.ui import theme

DT = 1 / 60
MAX_STEPS = 4  # si la ventana se congela, no intentar «recuperar» segundos de simulación de golpe
SETTLE_MS = 1500  # tras un cambio estando en pausa se sigue dibujando hasta que los springs se asientan
SCRUB_PREROLL_MS = 500  # while dragging a seek bar: short warmup (the full 3 s one cost ~60 ms per step); release does the full one
TICK_MS = 8  # el paso real lo marca el reloj; con 16 ms y DT=16.67 ms el temporizador se salta pasos y el scroll avanza a tirones
SLOW_MS = 20  # a UI-thread block longer than one ~21 ms audio buffer can starve the Python audio callback (GIL)
_GL_TEXTURE_2D, _GL_TEXTURE_MIN_FILTER, _GL_TEXTURE_MAG_FILTER, _GL_TEXTURE_WRAP_S, _GL_TEXTURE_WRAP_T = 0x0DE1, 0x2801, 0x2800, 0x2802, 0x2803
_GL_LINEAR, _GL_CLAMP_TO_EDGE, _GL_BLEND, _GL_ONE, _GL_ONE_MINUS_SRC_ALPHA = 0x2601, 0x812F, 0x0BE2, 1, 0x0303
TIER_COLORS = {"soft": (120, 165, 225), "medium": (240, 182, 72), "peak": (240, 96, 164)}  # moments timeline overlay


PROXY_PIXELS = {True: 540 * 960, False: 270 * 480}  # GPU / CPU (the CPU path gets less so it stays fluid)


def proxy_size(canvas: tuple[int, int], gpu: bool) -> tuple[int, int]:
    """Reduced preview resolution with the proportion of `canvas`: 540x960, 960x540 or 720x720 on GPU."""
    w, h = canvas
    s = (PROXY_PIXELS[gpu] / (w * h)) ** 0.5
    return round(w * s), round(h * s)


_CHECKER: QPixmap | None = None


def fill_anomalies(samples) -> list[int]:
    """Indexes of the samples whose fill went backwards, or jumped faster than its fastest syllable, within one word."""
    bad = []
    for i in range(1, len(samples)):
        t0, _, word0, p0, _ = samples[i - 1]
        t1, _, word1, p1, rate = samples[i]
        if word0 == word1 and t1 > t0 and (p1 < p0 - 1e-6 or p1 - p0 > rate * (t1 - t0) * 1.5 + 1e-3):
            bad.append(i)
    return bad


def _checkerboard() -> QPixmap:
    global _CHECKER
    if _CHECKER is None:
        _CHECKER = QPixmap(16, 16)
        _CHECKER.fill(QColor(58, 58, 62))
        p = QPainter(_CHECKER)
        p.fillRect(0, 0, 8, 8, QColor(86, 86, 92))
        p.fillRect(8, 8, 8, 8, QColor(86, 86, 92))
        p.end()
    return _CHECKER


class _GLView(QOpenGLWidget):
    """Child of the preview that shows the frame straight from skia's GL texture (the render context is shared with this one): no readback,
    no QImage, and the scaling is a GPU blit. The owner decides what goes where (`PreviewWidget._paint_gl`)."""

    def __init__(self, owner: "PreviewWidget"):
        super().__init__(owner)
        fmt = QSurfaceFormat(QSurfaceFormat.defaultFormat())
        fmt.setSamples(4)  # smooth rounded corners
        self.setFormat(fmt)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.owner, self.blitter, self.broken = owner, None, False

    def initializeGL(self):
        self.blitter = QOpenGLTextureBlitter()
        if not self.blitter.create():
            self.blitter, self.broken = None, True
            return
        self.context().aboutToBeDestroyed.connect(self._drop_blitter)

    def _drop_blitter(self):
        if self.blitter is not None:
            self.makeCurrent()
            self.blitter.destroy()
            self.blitter = None
            self.doneCurrent()

    def paintGL(self):
        self.owner._paint_gl(self)


class PreviewWidget(QWidget):
    position = Signal(float, float)  # ms dentro del rango, duración del rango (ms)
    playing_changed = Signal(bool)
    _video_frame_ready = Signal()

    def __init__(self, parent=None, prefer_gpu: bool = True, async_video: bool = True,
                 audio_player: PreviewAudioPlayer | None = None):
        super().__init__(parent)
        self.setMinimumSize(180, 320)
        self._canvas = (1080, 1920)  # export canvas whose proportion the preview shows (see set_canvas)
        self._scene_factory = None  # set_project(scene_factory=): builds the scene instead of a single-song Scene (the Album preview)
        self._prefer_gpu, self._async_video = prefer_gpu, async_video
        self._audio = audio_player or PreviewAudioPlayer()
        self._audio_offset_ms = 0.0
        self._source_samples = None
        self._loop: LoopSpec | None = None
        self._loop_audio = False
        self._loop_target = "mp4"
        self._loop_watermark = True
        self._seam_only = False
        self._loop_cursor = 0
        self.ctx, self.scene, self._surface = None, None, None
        self._view, self._gl_on, self._tex = None, False, None  # GL view of the frame (see _GLView); off = the QImage path
        self._accel_mode, self._eco_phase = None, 0
        self._project, self._style, self._params = None, Style(), Params()
        self._range = (0.0, 1.0)
        self._wordfx, self._wordfx_debug = None, False  # experimental: plan de efectos por palabra y su depuración (solo preview)
        self._chroma: ChromaOptions | None = None
        self._chroma_wordfx = None
        self._moments = None  # marea.model.moments.MomentPlan of the single-song scene (an album builds one per song itself)
        self._mom_timeline = False  # dev overlay: every moment, its tier and envelope under the frame (preview only, never in the export)
        self._tl_cache = None
        self.playing, self._frame, self._image = False, None, None
        self._acc, self._settle = 0.0, 0.0
        self._clock = QElapsedTimer()
        self._debug, self._frame_ms, self._frame_avg = False, 0.0, 0.0  # overlay F3 (solo preview, nunca en el export)
        self._lag0: tuple[float, float] | None = None  # (reloj de pared, tiempo de la simulación) al empezar a reproducir
        # F3 diagnostics: worst UI-thread cost per kind over the last full second, and blocks > SLOW_MS since play started
        self._ui_win = {"tick": 0.0, "warmup": 0.0, "paint": 0.0}
        self._ui_last, self._audio_last = dict(self._ui_win), self._audio.stats()
        self._ui_slow, self._win_t0 = 0, perf_counter()
        self.on_scene = None  # Oleaje studio: called with the scene after every (re)build, to re-apply its preview-only flags
        self._on_pointer = None  # Oleaje studio: called with (surface px or None, button down)
        self.loop_playback = True  # False (Oleaje's Loop switch): playback stops at the end of the range instead of wrapping
        QShortcut(QKeySequence("F3"), self, activated=self.toggle_debug)
        QShortcut(QKeySequence("Shift+F3"), self, activated=self.toggle_fill_debug)
        self._fill_log: deque | None = None  # dev overlay (Shift+F3): (t, audio ms, word, fill front, fastest rate) of the last 3 s
        self._timer = QTimer(self, interval=TICK_MS, timerType=Qt.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._video_frame_ready.connect(self._on_video_frame_ready, Qt.QueuedConnection)

    # ---- configuración ----
    def set_canvas(self, size: tuple[int, int]):
        """Show the export canvas `size` (e.g. 1920x1080) through a reduced-resolution proxy of the same proportion."""
        size = (int(size[0]), int(size[1]))
        if size != self._canvas:
            self._canvas = size
            self.rebuild()
            self.update()

    def set_chroma(self, options: ChromaOptions | None, wordfx, size: tuple[int, int], *, apply=True):
        """Update the editor's render mode and canvas without seeking the audio player."""
        resized = size != self._canvas
        changed = options != self._chroma or wordfx is not self._chroma_wordfx
        self._chroma, self._chroma_wordfx, self._canvas = options, wordfx, size
        if not apply or self.scene is None:
            return
        if resized:
            offset = self._loop_cursor * 1000 / HZ if self._loop is not None else None
            self.rebuild(offset_ms=offset, seek_audio=False)
        elif changed:
            self.scene.set_chroma(options, wordfx)
            if not self.playing:
                self._render()
            self._wake()

    def set_project(self, project, style: Style, params: Params, range_ms: tuple[float, float], scene_factory=None):
        """`scene_factory(ctx, size, async_video, on_video_frame)` replaces the single-song Scene (the Album preview); `project` is then
        only the stand-in that carries `audio_samples` and `audio_offset_ms`."""
        self._project, self._style, self._params = project, style, params
        self._scene_factory = scene_factory
        self._range = range_ms
        self._loop = None
        self._seam_only = False
        self._audio_offset_ms = float(getattr(project, "audio_offset_ms", 0.0)) if project else 0.0
        self._source_samples = getattr(project, "audio_samples", None)
        self._audio.set_range(range_ms)
        self._audio.set_samples(self._source_samples, self._audio_offset_ms)
        if self.playing:
            self.set_playing(False)
        self.rebuild()

    def set_audio_samples(self, samples, offset_ms: float = 0.0):
        self._source_samples = samples
        self._audio_offset_ms = float(offset_ms)
        if self._loop is not None:
            self._prepare_loop_audio()
            return
        self._audio.set_samples(samples, self._audio_offset_ms)
        if self.playing and self.scene:
            if samples is not None:
                self._audio.play(self.scene.engine.t * 1000, self._range, self._audio_offset_ms)
            else:
                self._audio.pause()

    def set_audio_offset(self, offset_ms: float):
        """Shift audio offset live without restarting playback."""
        self._audio_offset_ms = float(offset_ms)
        if self._loop is not None:
            self._prepare_loop_audio()
            return
        self._audio.set_offset(self._audio_offset_ms)

    def _loop_window(self):
        ticks = self._loop.ticks
        if not self._seam_only or ticks <= 2:
            return 0, ticks
        side = min(2 * HZ, ticks // 2)
        return ticks - side, ticks + side

    def _loop_song_ms(self, tick):
        return self._loop.start_ms + tick * 1000 / HZ

    def _playback_range(self):
        if self._loop is None:
            return self._range
        lo, hi = self._loop_window()
        return self._loop_song_ms(lo), self._loop_song_ms(hi)

    def _prepare_loop_audio(self):
        spec = self._loop
        if spec is None:
            self._audio.set_samples(self._source_samples, self._audio_offset_ms)
        elif self._loop_audio and self._source_samples is not None:
            samples = loop_local(self._source_samples, spec.start_ms, spec.duration_ms,
                                 self._audio_offset_ms, spec.audio_fade_ms)
            self._audio.set_samples(samples, 0.0, period_start_ms=spec.start_ms)
            if self.playing:
                self._audio.play(self._loop_song_ms(self._loop_cursor), self._playback_range(), 0.0)
        else:
            self._audio.set_samples(None)

    def _scene_background(self):
        cfg = getattr(self._project, "background", None)
        if self._loop is not None and cfg is not None:
            if self._loop_target in ALPHA_TARGETS:
                return replace(cfg, source="transparent")
            if cfg.source == "transparent":
                return replace(cfg, source="cover")
        return cfg

    def configure_range(self, range_ms, loop, audio, target, watermark, *, seek=False):
        if self._loop is None and loop is None:
            if seek or range_ms != self._range:
                self.set_range(range_ms)
            return
        rebuild = (loop, target, watermark) != (self._loop, self._loop_target, self._loop_watermark)
        audio_changed = rebuild or audio != self._loop_audio
        if rebuild:
            self._loop, self._loop_target, self._loop_watermark = loop, target, watermark
            self._seam_only = self._seam_only and loop is not None
            self._range = range_ms
        self._loop_audio = audio
        if audio_changed:
            self._prepare_loop_audio()
        if rebuild:
            self._audio.set_range(self._playback_range())
            offset = self._loop_window()[0] * 1000 / HZ if loop is not None else 0
            self.rebuild(offset_ms=offset)
            if self.playing and loop is None:
                self._audio.play(self._range[0], self._range, self._audio_offset_ms)
        elif seek:
            self.seek(0)

    def inspect_seam(self, on: bool):
        if self._loop is None or on == self._seam_only:
            return
        self._seam_only = on
        start_tick, _ = self._loop_window()
        self._audio.set_range(self._playback_range())
        self.seek((start_tick % self._loop.ticks) * 1000 / HZ)
        if on:
            self.set_playing(True)

    def set_volume(self, volume: float):
        self._audio.set_volume(volume)

    def set_muted(self, muted: bool):
        self._audio.set_muted(muted)

    def update_wordfx(self, plan, debug: bool = False):
        """Actualiza Semantic Word FX en vivo sobre la escena actual sin reconstruir springs ni layout."""
        self._wordfx, self._wordfx_debug = plan, debug
        if self.scene and self._project is not None:
            self.scene.attach_wordfx(self._project.lyrics, plan)
            self.scene.wordfx_debug = debug
            if not self.playing:
                self._render()
            self._wake()

    def set_wordfx(self, plan, debug: bool = False, rebuild: bool = True):
        """Plan de Semantic Word FX (None = apagado). Actualiza la escena en vivo si la letra no cambió."""
        self._wordfx, self._wordfx_debug = plan, debug
        if not rebuild:
            return
        if (self.scene is not None and self._project is not None
                and self.scene.matches_lyrics(self._project.lyrics)):
            self.update_wordfx(plan, debug)
            return
        self.rebuild()

    def rebuild(self, offset_ms=None, *, seek_audio=True):
        """Escena nueva (cambió la portada, la fuente o la letra); conserva la posición."""
        if not self._project:
            return
        offset = offset_ms if offset_ms is not None else (self.scene.engine.t * 1000 - self._range[0] if self.scene else 0.0)
        if self.ctx is not None and self.ctx.gpu:
            self.ctx.make_current()  # closing the old scene frees GPU resources of the render context
        if self.scene is not None:
            self.scene.close()
        mode = accel.current
        if self.ctx is not None and mode != self._accel_mode:  # «Hardware acceleration» changed in Settings: new context
            self.ctx.close()
            self.ctx = None
        if self.ctx is None:
            self._accel_mode = mode
            try:
                self.ctx = make_context(self._prefer_gpu and accel.prefer_gpu(mode), accel.require_gpu(mode))
            except RuntimeError as e:  # «GPU» without OpenGL: the preview still works (the export is the one that reports it)
                accel.log.warning("preview: GPU required but unavailable (%s); using the CPU", e)
                self.ctx = make_context(False)
        gl_ok = not self._over_translucent_window() and os.environ.get("MAREA_PREVIEW_GL") != "0"  # =0: always copy through the CPU
        self._use_gl_view(getattr(self.ctx, "shared", False) and gl_ok)
        if self.ctx.gpu:
            self.ctx.make_current()
        size = proxy_size(self._canvas, self.ctx.gpu)
        if self._scene_factory is not None:
            self.scene = self._scene_factory(self.ctx, size, self._async_video, self._video_frame_ready.emit)
        else:
            self.scene = self._single_song_scene(size)
        self._surface, self._tex = self.ctx.make_surface(*size), None
        if self.on_scene is not None:
            self.on_scene(self.scene)
        if seek_audio:
            self.seek(offset)
        else:
            self.seek(offset, seek_audio=False)

    # ---- pointer (Oleaje studio only) ----
    def set_pointer_handler(self, cb):
        """`cb(surface px (x, y) | None, pressed)` on every mouse move, press and leave; None turns it off."""
        self._on_pointer = cb
        self.setMouseTracking(cb is not None)
        if self._view is not None:
            self._view.setMouseTracking(cb is not None)

    def canvas_pos(self, pos) -> tuple[float, float] | None:
        """A widget position (QPointF) as pixels of the frame the scene draws, or None outside the frame."""
        box, _ = self._box()
        if self._surface is None or not box.contains(pos):
            return None
        return ((pos.x() - box.x()) * self._surface.width() / box.width(), (pos.y() - box.y()) * self._surface.height() / box.height())

    def _pointer_event(self, e, pressed: bool):
        if self._on_pointer is not None:
            self._on_pointer(self.canvas_pos(e.position()), pressed)

    def mousePressEvent(self, e):
        self._pointer_event(e, True)

    def mouseMoveEvent(self, e):
        self._pointer_event(e, bool(e.buttons() & Qt.LeftButton))

    def mouseReleaseEvent(self, e):
        self._pointer_event(e, False)

    def leaveEvent(self, e):
        if self._on_pointer is not None:
            self._on_pointer(None, False)
        super().leaveEvent(e)

    def _over_translucent_window(self) -> bool:
        """A GL child anywhere under the Mica window, child dialogs included, turns that window fully see-through.
        Only parents tell: put the preview in its layout before giving it a project."""
        widget = self
        while widget is not None and not widget.testAttribute(Qt.WA_TranslucentBackground):
            widget = widget.parentWidget()
        return widget is not None

    def _use_gl_view(self, on: bool):
        """Show the frame through the GL view (needs a render context that shares its textures) or through a QImage."""
        if on and self._view is None:
            self._view = _GLView(self)
            self._view.setGeometry(self.rect())
            self._view.setMouseTracking(self._on_pointer is not None)
        if self._view is not None:
            self._view.setVisible(on)
        self._gl_on, self._tex = on, None

    def update(self, *args):
        super().update(*args)
        if self._gl_on:
            self._view.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._view is not None:
            self._view.setGeometry(self.rect())

    def _single_song_scene(self, size) -> Scene:
        chroma = self._chroma if self._loop is None else None
        scene = Scene(
            self._project.lyrics,
            self._project.cover,
            size,
            self._params,
            self._style,
            gpu=self.ctx.gpu,
            cinematic=self._cinematic_cfg(),
            async_video=self._async_video,
            on_video_frame=self._video_frame_ready.emit,
            wordfx=self._chroma_wordfx if chroma is not None else self._wordfx,
            wordfx_debug=self._wordfx_debug,
            background=self._scene_background(),
            loop=self._loop,
            moments=self._moments,
            chroma=chroma,
        )
        if chroma is not None and self._wordfx is not None:
            scene.attach_wordfx(self._project.lyrics, self._wordfx)
        return scene

    def set_range(self, range_ms: tuple[float, float]):
        self._range = range_ms
        self._audio.set_range(range_ms)
        self.seek(0)

    def refresh(self):
        """Cambió algo solo visual (título, bloom, fondo cinemático): volver a dibujar aunque esté en pausa."""
        if self.scene:
            if not self.playing:
                self._render()
            self._wake()

    def update_cinematic(self):
        """Cambió la configuración cinemática (intervalos, tratamiento o video): actualiza sin reiniciar springs."""
        if self.scene and self._project is not None:
            self.scene.set_cinematic(self._cinematic_cfg())
            if not self.playing:
                self._render()
            self._wake()

    def _cinematic_cfg(self):
        """The project's cinematic config as the renderer needs it (the whole-video option becomes one interval)."""
        cin = getattr(self._project, "cinematic", None)
        return cin.resolved() if cin is not None else None

    def set_moments(self, plan):
        """Cinematic moments plan (None = off) for the single-song scene: updated live, springs untouched."""
        self._moments = plan
        if self.scene is not None and self._scene_factory is None:
            self.scene.set_moments(plan)
            if not self.playing:
                self._render()
            self._wake()

    def set_moments_timeline(self, on: bool):
        self._mom_timeline = bool(on)
        self.update()

    def update_background(self):
        """Cambió el fondo (portada, video propio o transparente): actualiza sin reiniciar springs."""
        if self.scene and self._project is not None:
            self.scene.set_background(self._scene_background())
            if not self.playing:
                self._render()
            self._wake()

    def wait_video(self, timeout: float = 5.0):
        """Espera a que la pre-carga asíncrona complete los bloques pedidos y redibuja el instante actual."""
        if self.scene and self.scene.cinematic_bg is not None:
            self.scene.cinematic_bg.wait_idle(timeout)
            self._render()

    def _on_video_frame_ready(self):
        if self.scene and not self.playing:
            self.scene.invalidate_probe()
            self._render()

    def restyle(self):
        """Cambiaron parámetros del motor o del estilo: re-layout sin cortar la animación."""
        if self.scene:
            self.scene.reconfigure()
            self._wake()

    # ---- reproducción ----
    @property
    def duration(self) -> float:
        return max(1.0, self._range[1] - self._range[0])

    def seek(self, offset_ms: float, fast: bool = False, *, seek_audio=True):
        """Salta a `offset_ms` desde el inicio del rango, con el motor asentado (pre-roll de 3 s; `fast` = arrastre en curso)."""
        if not self.scene:
            return
        offset_ms = min(max(0.0, offset_ms), self.duration)
        if self._loop is not None:
            tick = round(offset_ms * HZ / 1000)
            lo, hi = self._loop_window()
            if self._seam_only and tick < lo:
                tick += self._loop.ticks
            self._loop_cursor = tick if lo <= tick < hi else lo
            self._lag0 = None
            self._acc = 0.0
            self._clock.restart()
            if seek_audio:
                self._audio.seek(self._loop_song_ms(self._loop_cursor))
            self._render_loop_cursor()
            return
        song_ms = self._range[0] + offset_ms
        self._lag0 = None
        if seek_audio:
            self._audio.seek(song_ms)
        t0 = perf_counter()
        if fast:
            self.scene.engine.warmup(song_ms, preroll_ms=SCRUB_PREROLL_MS)
        else:
            self.scene.engine.warmup(song_ms)
        self._note("warmup", t0)
        self._render()
        self.position.emit(offset_ms, self.duration)
        self._wake()

    def set_playing(self, on: bool):
        if on == self.playing or (on and not self.scene):
            return
        self.playing = on
        self._lag0 = None
        self._clock.restart()
        if on:
            self._ui_slow = 0
            song_ms = (self._loop_song_ms(self._loop_cursor) if self._loop is not None
                       else min(max(self._range[0], self.scene.engine.t * 1000), self._range[1]))
            self._audio.play(song_ms, self._playback_range(), self._audio_offset_ms)
        else:
            self._audio.pause()
        self._wake()
        self.playing_changed.emit(on)

    def stop(self):
        """Stop playback and rewind both audio and lyrics to the start of the active range."""
        if self.playing:
            self.playing = False
            self.playing_changed.emit(False)
        self._audio.stop()
        self.seek(0)

    def _wake(self):
        if not self.playing and self.scene is not None and self.scene.chroma is not None:
            self._timer.stop()
            return
        self._settle = SETTLE_MS
        if not self._timer.isActive():
            self._clock.restart()
            self._acc = 0.0
            self._timer.start()

    def _note(self, kind: str, t0: float):
        """Record one UI-thread cost for the F3 overlay; rolls the 1 s window and samples the audio callback stats."""
        now = perf_counter()
        ms = (now - t0) * 1000
        self._ui_win[kind] = max(self._ui_win[kind], ms)
        if ms > SLOW_MS and self.playing:
            self._ui_slow += 1
        if now - self._win_t0 >= 1.0:
            self._ui_last, self._win_t0 = dict(self._ui_win), now
            self._ui_win = dict.fromkeys(self._ui_win, 0.0)
            self._audio_last = self._audio.stats(reset=True)

    def _tick(self):
        t0 = perf_counter()
        self._tick_inner()
        self._note("tick", t0)

    def _tick_inner(self):
        if self._loop is not None:
            self._tick_loop()
            return
        e = self.scene.engine
        audio_ms = self._audio.current_song_ms() if self.playing else None
        if audio_ms is not None:
            if audio_ms >= self._range[1] - 1.0:
                self._end_of_range()
                return
            sim_ms = e.t * 1000.0
            steps = 0
            if audio_ms < sim_ms - 120.0 or audio_ms - sim_ms > 150.0:
                # Re-anchor smoothly if audio looped inside callback or UI stalled.
                t0 = perf_counter()
                e.warmup(audio_ms)
                self._note("warmup", t0)
                steps = 1
            else:
                while (e.t + DT) * 1000.0 <= audio_ms and steps < MAX_STEPS:
                    e.advance(DT, running=True)
                    steps += 1
            self._clock.restart()
            self._acc = 0.0
            if not steps:
                return
            if self._lag0 is None:
                self._lag0 = (perf_counter(), e.t - steps * DT)
            self._settle = SETTLE_MS
            self._draw()
            self.position.emit(e.t * 1000 - self._range[0], self.duration)
            return

        self._acc += self._clock.restart() / 1000
        steps = 0
        while self._acc >= DT and steps < MAX_STEPS:
            e.advance(DT, running=self.playing)
            self._acc -= DT
            steps += 1
        self._acc = min(self._acc, DT)
        if not steps:
            return
        if self.playing and self._lag0 is None:
            self._lag0 = (perf_counter(), e.t - steps * DT)
        if self.playing and e.t * 1000 >= self._range[1]:
            self._end_of_range()  # el clip se repite
            return
        self._settle = SETTLE_MS if self.playing else self._settle - steps * DT * 1000
        self._draw()
        self.position.emit(e.t * 1000 - self._range[0], self.duration)
        if not self.playing and (self._settle <= 0 or e.is_settled()):
            self._timer.stop()

    def _end_of_range(self):
        if self.loop_playback:
            self.seek(0)
            return
        self.set_playing(False)
        self.position.emit(self.duration, self.duration)

    def _tick_loop(self):
        if not self.playing:
            self._timer.stop()
            return
        lo, hi = self._loop_window()
        audio_ms = self._audio.current_song_ms()
        if audio_ms is not None:
            tick = int((audio_ms - self._loop.start_ms) * HZ / 1000)
            tick = min(max(lo, tick), hi - 1)
            self._clock.restart()
        else:
            self._acc += self._clock.restart() / 1000
            steps = min(int(self._acc * HZ), MAX_STEPS)
            self._acc -= steps / HZ
            self._acc = min(self._acc, DT)
            tick = lo + (self._loop_cursor - lo + steps) % (hi - lo)
        if tick != self._loop_cursor:
            self._loop_cursor = tick
            self._render_loop_cursor()

    def _render_loop_cursor(self):
        phase = self._loop_cursor % self._loop.ticks
        self.scene.seek_loop(self._loop.ticks if self._loop_cursor == self._loop.ticks else phase)
        self._draw()  # Eco halves it while playing; paused it always renders
        self.position.emit(phase * 1000 / HZ, self.duration)
        self._wake()

    def toggle_debug(self):
        self._debug = not self._debug
        self.update()

    def toggle_fill_debug(self):
        self._fill_log = None if self._fill_log is not None else deque(maxlen=3 * 60)
        self.update()

    def _sample_fill(self):
        """The word being sung and how far its fill got, weighted by letter widths like the renderer does."""
        e = self.scene.engine
        started = [w for w in e.items[e.active].words if w.b <= e.t]
        if not started:
            return
        word = next((w for w in started if e.t < w.e and not w.bg), started[-1])
        fonts = getattr(self.scene, "fonts", None)
        widths = [fonts.text(u.text, 100.0)[1] if fonts else len(u.text) for u in word.parts]
        total = sum(widths) or 1.0
        front = sum(w * u.p for u, w in zip(word.parts, widths)) / total
        rate = max(w / total / max(1e-3, u.e - u.b) for u, w in zip(word.parts, widths))
        audio = self._audio.current_song_ms() if self.playing else None
        self._fill_log.append((e.t, audio, (e.active, word.text, word.b), front, rate))

    def _draw(self):
        """Eco: while playing, draw every other step (the simulation and the audio sync keep running at 60 Hz, so nothing drifts)."""
        if self._fill_log is not None:
            self._sample_fill()
        self._eco_phase ^= 1
        if not (accel.eco and self.playing and self._eco_phase):
            self._render()

    def _render(self):
        t0 = perf_counter()
        canvas = self._surface.getCanvas()
        self.scene.clip_start_ms = self._range[0]
        if self._loop is not None:
            self.scene.loop_watermark = self._loop_target not in ALPHA_TARGETS or self._loop_watermark
        if self.ctx.gpu:
            self.ctx.make_current()  # the GL view makes its own context current while it paints
        self.scene.render(canvas)
        if self._gl_on:
            self._tex = self.ctx.texture_of(self._surface) if not self._view.broken else None
            if self._tex is None:  # no shared texture after all: the QImage path takes over for good
                accel.log.warning("preview: the GL view is unavailable; copying frames through the CPU")
                self._use_gl_view(False)
        if not self._gl_on:
            self._frame = self.ctx.read_rgba(self._surface)
            h, w = self._frame.shape[:2]
            self._image = QImage(self._frame.data, w, h, w * 4, QImage.Format_RGBA8888)
        self._frame_ms = (perf_counter() - t0) * 1000
        self._frame_avg += (self._frame_ms - self._frame_avg) * 0.1
        self.update()

    def hideEvent(self, e):
        if self.playing:
            self.set_playing(False)
        super().hideEvent(e)

    def closeEvent(self, e):
        self.shutdown()
        super().closeEvent(e)

    def clear(self):
        """Back to nothing loaded."""
        if self.playing:
            self.set_playing(False)
        self._timer.stop()
        self._project = None
        if self.ctx is not None and self.ctx.gpu:
            self.ctx.make_current()
        if self.scene is not None:
            self.scene.close()
            self.scene = None
        self.update()

    def shutdown(self):
        self._timer.stop()
        self.playing = False
        self._audio.close()
        self._gl_on = False
        if self._view is not None:
            self._view.setParent(None)  # its GL resources go before the render context does
            self._view.deleteLater()
            self._view = None
        if self.ctx is not None and self.ctx.gpu:
            self.ctx.make_current()
        if self.scene is not None:
            self.scene.close()
            self.scene = None
        if self.ctx:
            self.ctx.close()
            self.ctx = None

    # ---- pintura ----
    def paintEvent(self, e):
        if self._gl_on:
            return  # the GL view above paints everything (and nothing is drawn outside the frame)
        t0 = perf_counter()
        self._paint(e)
        self._note("paint", t0)

    def _box(self) -> tuple[QRectF, QPainterPath]:
        """Where the frame goes (the canvas proportion, centred) and its rounded outline."""
        w, h = self.width(), self.height()
        cw, ch = self._canvas
        bw = min(w, h * cw / ch)
        bh = bw * ch / cw
        box = QRectF((w - bw) / 2, (h - bh) / 2, bw, bh)
        clip = QPainterPath()
        clip.addRoundedRect(box, theme.RADIUS["card"], theme.RADIUS["card"])
        return box, clip

    def _paint_gl(self, view: _GLView):
        """The GL view's paint: transparent outside the frame, the frame blitted from skia's texture, rounded corners and the same overlays."""
        p = QPainter(view)
        p.setRenderHint(QPainter.Antialiasing)
        box, clip = self._box()
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.fillRect(view.rect(), Qt.transparent)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        if self._tex is None or view.blitter is None:
            p.fillPath(clip, theme.qc(theme.current.surface))
        else:
            if self.scene is not None and self.scene.canvas_transparent:
                p.fillRect(box, QBrush(_checkerboard()))
            self._blit(view, p, box)
            corners = QPainterPath()
            corners.addRect(box)
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.fillPath(corners.subtracted(clip), Qt.transparent)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        p.setClipPath(clip)
        self._paint_overlays(p, box)

    def _blit(self, view: _GLView, p: QPainter, box: QRectF):
        """Scale the skia texture into `box` with one textured quad (premultiplied alpha, bilinear)."""
        f, dpr = view.context().functions(), view.devicePixelRatioF()
        fb_h = round(view.height() * dpr)
        p.beginNativePainting()
        f.glBindTexture(_GL_TEXTURE_2D, self._tex)
        for pname, value in ((_GL_TEXTURE_MIN_FILTER, _GL_LINEAR), (_GL_TEXTURE_MAG_FILTER, _GL_LINEAR),
                             (_GL_TEXTURE_WRAP_S, _GL_CLAMP_TO_EDGE), (_GL_TEXTURE_WRAP_T, _GL_CLAMP_TO_EDGE)):
            f.glTexParameteri(_GL_TEXTURE_2D, pname, value)
        x, w = round(box.left() * dpr), round(box.width() * dpr)
        h = round(box.height() * dpr)
        f.glViewport(x, fb_h - round(box.top() * dpr) - h, w, h)  # GL origin is bottom-left
        f.glEnable(_GL_BLEND)
        f.glBlendFunc(_GL_ONE, _GL_ONE_MINUS_SRC_ALPHA)
        view.blitter.bind()
        view.blitter.blit(self._tex, QMatrix4x4(), QOpenGLTextureBlitter.Origin.OriginBottomLeft)  # identity: fills the viewport
        view.blitter.release()
        f.glViewport(0, 0, round(view.width() * dpr), fb_h)
        p.endNativePainting()

    def _paint(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        box, clip = self._box()
        p.setClipPath(clip)
        if self._image:
            if self.scene is not None and self.scene.canvas_transparent:
                p.fillRect(box, QBrush(_checkerboard()))  # el fondo transparente se ve como tablero
            p.drawImage(box, self._image)
        else:
            p.fillRect(box, theme.qc(theme.current.surface))
        self._paint_overlays(p, box)

    def _paint_overlays(self, p: QPainter, box: QRectF):
        if self._mom_timeline and self._moments and self._scene_factory is None and self.scene is not None:
            self._paint_moments_timeline(p, box)
        if self._debug and self.scene:
            self._paint_debug(p, box)
        if self._fill_log and self.scene:
            self._paint_fill_debug(p, box)

    def _timeline_paths(self, band: QRectF, r0: float, r1: float):
        """One closed envelope path per visible moment, cached while the plan, the clip range and the width stay the same."""
        key = (r0, r1, round(band.width()))
        if self._tl_cache is None or self._tl_cache[0] != key or self._tl_cache[2] is not self._moments:
            span, paths = r1 - r0, []
            for m in self._moments.moments:
                a, b = max(m.start_ms, r0), min(m.fade_end_ms, r1)
                if b <= a:
                    continue
                path = QPainterPath()
                n = max(8, min(160, int(band.width() / 3)))
                path.moveTo(band.left() + (a - r0) / span * band.width(), band.bottom() - 2)
                for k in range(n + 1):
                    t = a + (b - a) * k / n
                    path.lineTo(band.left() + (t - r0) / span * band.width(),
                                band.bottom() - 2 - m.envelope_at(t) * (band.height() - 14))
                path.lineTo(band.left() + (b - r0) / span * band.width(), band.bottom() - 2)
                paths.append((m, path))
            self._tl_cache = (key, paths, self._moments)
        return self._tl_cache[1]

    def _paint_moments_timeline(self, p: QPainter, box: QRectF):
        """Debug overlay: where the cinematic moments are over the clip, their tier (colour) and envelope, forced lines (diamond), silenced lines
        (grey tick), the key word of a peak and the playhead. Qt only, drawn over the frame, so it can never reach the export."""
        r0, r1 = self._range
        if r1 <= r0:
            return
        h = max(30.0, box.height() * 0.07)
        band = QRectF(box.left(), box.bottom() - h, box.width(), h)
        p.save()
        p.fillRect(band, QColor(0, 0, 0, 150))
        font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        font.setPixelSize(max(9, int(box.width() / 45)))
        p.setFont(font)

        def x(ms: float) -> float:
            return band.left() + (ms - r0) / (r1 - r0) * band.width()

        for m, path in self._timeline_paths(band, r0, r1):
            c = QColor(*TIER_COLORS[m.tier])
            fill = QColor(c)
            fill.setAlpha(95)
            p.setPen(QPen(c, 1.4))
            p.setBrush(fill)
            p.drawPath(path)
            p.setPen(c)
            p.drawText(QPointF(max(band.left() + 2, x(m.start_ms)) + 3, band.top() + p.fontMetrics().ascent() + 1), f"{m.tier[0].upper()} {m.score:.2f}")
            if m.key_ms is not None and r0 <= m.key_ms <= r1:
                p.drawLine(QPointF(x(m.key_ms), band.top() + 2), QPointF(x(m.key_ms), band.bottom() - 2))
            if m.forced:
                cx, cy, d = x(max(m.start_ms, r0) + m.pre_ms), band.bottom() - 6, 4.0
                p.setBrush(c)
                p.drawPolygon([QPointF(cx, cy - d), QPointF(cx + d, cy), QPointF(cx, cy + d), QPointF(cx - d, cy)])
        for key, mark in self._moments_marks().items():
            start = mark_start(key)
            if mark == "off" and r0 <= start <= r1:
                p.setPen(QPen(QColor(170, 170, 170, 200), 1.0))
                p.drawLine(QPointF(x(start), band.bottom() - 7), QPointF(x(start), band.bottom() - 1))
        if self.scene is not None:
            p.setPen(QPen(QColor(255, 255, 255, 230), 1.5))
            t = min(max(self.scene.engine.t * 1000.0, r0), r1)
            p.drawLine(QPointF(x(t), band.top()), QPointF(x(t), band.bottom()))
        p.restore()

    def _moments_marks(self) -> dict:
        cin = getattr(self._project, "cinematic", None)
        return cin.moments.marks if cin is not None else {}

    def _paint_fill_debug(self, p: QPainter, box: QRectF):
        """Audio clock, word progress and progress against time; red dots are backward steps and spikes."""
        log = list(self._fill_log)
        t, audio, (_, text, _), front, _ = log[-1]
        bad = set(fill_anomalies(log))
        h = box.height() * 0.22
        band = QRectF(box.left(), box.bottom() - h, box.width(), h)
        p.save()
        p.fillRect(band, QColor(0, 0, 0, 190))
        font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        font.setPixelSize(max(10, int(box.width() / 38)))
        p.setFont(font)
        p.setPen(QColor(120, 255, 160))
        clock = f"audio {audio / 1000:8.3f} s  drift {t * 1000 - audio:+6.1f} ms" if audio is not None else "audio n/a"
        lh = p.fontMetrics().height()
        p.drawText(QPointF(band.left() + 6, band.top() + lh), f"{clock}   t {t:8.3f} s")
        p.drawText(QPointF(band.left() + 6, band.top() + 2 * lh), f"{text!r} {front * 100:5.1f} %   bad steps {len(bad)}")
        plot = band.adjusted(6, 2 * lh + 6, -6, -6)
        t0 = t - 3.0
        previous = None
        for i, (ti, _, word, fi, _) in enumerate(log):
            if ti < t0 or ti > t:
                previous = None
                continue
            point = QPointF(plot.left() + (ti - t0) / 3.0 * plot.width(), plot.bottom() - fi * plot.height())
            if previous is not None and previous[0] == word:
                p.setPen(QPen(QColor(255, 255, 255, 220), 1.5))
                p.drawLine(previous[1], point)
            if i in bad:
                p.setPen(QPen(QColor(255, 70, 70), 6.0, Qt.SolidLine, Qt.RoundCap))
                p.drawPoint(point)
            previous = (word, point)
        p.restore()

    def _debug_lines(self) -> list[str]:
        """Text of the F3 overlay. Lag = wall-clock minus simulated time since play began: the preview has no audio clock to drift
        from, so this is the only way the picture can fall behind (ticks dropped by MAX_STEPS)."""
        e, u, a = self.scene.engine, self._ui_last, self._audio_last
        item, word = e.items[e.active], -1
        for i, w in enumerate(item.words):
            if w.b <= e.t:
                word = i
        lag = f"{((perf_counter() - self._lag0[0]) - (e.t - self._lag0[1])) * 1000:+.1f} ms" if self.playing and self._lag0 else "n/a"
        return [f"t {e.t:8.3f} s   clip +{e.t * 1000 - self._range[0]:.0f} ms",
                f"item {e.active}/{len(e.items) - 1} ({item.kind})   word {word}",
                f"lag {lag}",
                f"frame {self._frame_ms:5.1f} ms   avg {self._frame_avg:5.1f} ms   display {'GL texture' if self._gl_on else 'CPU image'}",
                f"ui max/s tick {u['tick']:4.1f}  warm {u['warmup']:4.1f}  paint {u['paint']:4.1f} ms   >{SLOW_MS}ms: {self._ui_slow}",
                f"audio/s underrun {a['underruns']}  gap {a['max_gap_ms']:4.1f}  cb {a['max_cb_ms']:4.2f} ms"]

    def _paint_debug(self, p: QPainter, box: QRectF):
        font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        font.setPixelSize(max(10, int(box.width() / 34)))
        p.setFont(font)
        lines = self._debug_lines()
        lh = p.fontMetrics().height()
        p.fillRect(QRectF(box.left(), box.top(), box.width(), lh * len(lines) + 8), QColor(0, 0, 0, 170))
        p.setPen(QColor(120, 255, 160))
        for i, text in enumerate(lines):
            p.drawText(int(box.left()) + 6, int(box.top()) + 4 + lh * (i + 1) - p.fontMetrics().descent(), text)
