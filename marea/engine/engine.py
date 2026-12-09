"""Estado de animación puro (sin dibujo): port de `relayout`/`renderLine`/`frame` del prototipo.

Tiempo interno `t` en segundos, `now` en ms (para los retrasos del stagger). Se avanza con `advance(dt)`
a paso fijo, así que dos corridas iguales producen estados idénticos. El render lee `engine.items`.
Las unidades de longitud son px de diseño (letra de 42 px) o em, según el campo.
"""
import logging
import math
from dataclasses import dataclass, replace
from typing import Callable

from marea.engine import curves, motion
from marea.engine.curves import FILLS, L_SCALE, L_YOFF, SCALE, YOFF, clamp01, glow_curve, smoothstep, smoothstep_range
from marea.engine.interlude import HIDDEN, interlude_snap, plan_interlude
from marea.engine.layout import INACTIVE_SCALE, blur_level, pos_y_policy
from marea.engine.springs import Spr, Spring
from marea.engine.tuning import TUNING
from marea.lab.alignment import BG_ROLES
from marea.model.lyrics import Interlude, Line, Lyrics, Syllable

log = logging.getLogger(__name__)
LOOKAHEAD = TUNING.anticipation_s  # s: una línea cuenta como activa este tiempo antes de empezar (ver engine/tuning.py)
# Sílabas sostenidas (notas largas): de SUSTAIN_FROM a SUSTAIN_FULL s van de «normal» a «máximo énfasis»; a tope suben
# SUSTAIN_LIFT× más, crecen SUSTAIN_SCALE× más sobre 1.0 y brillan SUSTAIN_GLOW más. Las breves se quedan como estaban.
SUSTAIN_FROM, SUSTAIN_FULL = 0.45, 1.4
SUSTAIN_SCALE, SUSTAIN_LIFT, SUSTAIN_GLOW = TUNING.sustain_scale, TUNING.sustain_lift, TUNING.sustain_glow
GLOW = glow_curve(TUNING.glow_peak_at, TUNING.glow_end_level)  # progress of the syllable 0..1 -> glow 0..1
BOUNCE_SCALE, BOUNCE_LIFT = SCALE(0.7) - 1.0, YOFF(0.9)  # peak of the word bounce: extra scale and em (negative = up)
BOUNCE_PEAK_AT = 0.5  # point of the bounce (0..1) where it is highest
BOUNCE_RELEASE_S = 0.3  # it keeps settling this long after the word ends, instead of landing with it
PINCEL_EDGE = 1.6  # "pincel" fill: the soft edge of the wipe starts this much wider (× its normal width) and sharpens as the word is sung
VIB_FROM_S, VIB_FULL_S = 0.5, 1.0  # micro-vibrato only on a fill this long: from VIB_FROM_S of the syllable it fades in, full at VIB_FULL_S
VIB_Y, VIB_X = 0.011, 0.006  # em of the micro-vibrato at a vibrato strength of 1 (the slider's 50 %, the original amplitude)
CLASSIC_SPRINGS = ((0.88, 0.64), (1.45, 0.4))  # (frequency, damping) of the scale and lift springs of the original, bouncy fill
SMOOTH_SPRINGS = ((1.3, 1.0), (2.1, 1.0))  # the same, critically damped: the letters of emphasised words never ring
MIN_PLAN_MS = 1910  # duración mínima con la que plan_interlude arma la animación completa (entrada + relleno + salida de 1 s)
APPROX_OVERLAP = 0.35  # letra por línea: cada palabra empieza a llenarse este tanto de su duración antes de que acabe la anterior


@dataclass
class Params:
    align: float = 0.35  # ancla vertical de la línea activa (fracción del alto)
    stagger: float = TUNING.stagger_ms  # ms por línea visible
    blurm: float = 1.0
    float: bool = True  # sung motion (word bounce, letter pop)
    emph: bool = True  # letras en palabras largas
    scale: bool = True  # escala 0.97 en líneas inactivas
    lead_scroll: bool = True  # the scroll stays on / returns to the line the main voice is singing
    motion: str = "auto"  # capa de movimiento por carácter (marea.engine.motion): auto | onda | rebote | respira | suave | clasico
    motion_amt: float = 1.0  # expresividad de esa capa (1.0 = normal)
    wave_lift: float = 1.0  # × how high the letters of slow words rise
    wave_soft: float = 1.0  # × how long each letter takes to rise and settle (higher = softer, lazier)
    wave_fast: float = 0.45  # share of the letter wave that quick words keep (0 = they stay still)
    fill: str = "suave"  # how a syllable fills (marea.engine.curves.FILLS): suave | respiro | golpe | letra | pincel
    classic: bool = False  # the original fill: per-syllable springs and easing, with the bounce below (`fill` is ignored)
    wob: float = 0.4  # classic only: damping ratio of the lift spring (lower = more bounce)
    vib: float = 0.5  # micro-vibrato strength on long fills (0 = off, 0.5 = the original amplitude)
    reduce: bool = False  # movimiento reducido: sin capa por carácter, sin saltos por palabra/letra (quedan wipe, brillo y scroll)


class Tween:
    """Transición CSS: desde el valor actual hacia la meta, con curva y duración fijas."""

    def __init__(self, v, dur_ms, ease):
        self.t = self.v0 = v
        self.t0 = 0.0
        self.dur = dur_ms
        self.ease = ease

    def to(self, target, now):
        if target != self.t:
            self.v0 = self.value(now)
            self.t, self.t0 = target, now

    def snap(self, v):
        self.t = self.v0 = v

    def value(self, now):
        x = clamp01((now - self.t0) / self.dur)
        return self.v0 + (self.t - self.v0) * self.ease(x)


class Part:
    """Sílaba o letra con sus tres springs; los campos de salida los llena el motor en cada frame."""

    def __init__(self, text, b, e):
        self.text, self.b, self.e = text, b, e
        self.S = Spr(1.0, *SMOOTH_SPRINGS[0])  # S and Y drive the letters of emphasised words (and every syllable in classic); see Engine._tune
        self.Y = Spr(0.0, *SMOOTH_SPRINGS[1])
        self.G = Spr(0, 1.18, 0.56)
        self.p = 0.0  # progreso del wipe de la sílaba, o de la letra en palabras con énfasis
        self.sb, self.se, self.j, self.k = b, e, 0, 1  # letra: inicio y fin de su sílaba, su posición en ella y cuántas letras tiene
        self.sus = 0.0  # 0..1: qué tan sostenida es la sílaba (solo sílabas normales)
        self.held = 0.0  # 0..1: how long the fill is, for the micro-vibrato (regular syllables only)
        self.phase = 0.0  # micro-vibrato phase, fixed by the word's onset so two runs match
        self.wdy = self.wds = None  # capa por carácter (motion): dy en em y ds en escala de cada carácter, None = en reposo
        self.scale, self.y, self.x = 1.0, 0.0, 0.0  # y, x en em
        self.glow_r, self.glow_a = 0.0, 0.0  # halo: radio px y alpha (0 = sin halo)

    def fill(self, t, curve):
        """Share of this syllable (or, in an emphasised word, this letter) already filled at `t`; `curve` is one of curves.FILLS."""
        return clamp01(curve(_prog(t, self.sb, self.se), max(self.k, len(self.text))) * self.k - self.j)


class Word:
    def __init__(self, parts, bg, b, e, emph, last, soft=False, word_index=-1):
        self.parts, self.bg, self.b, self.e, self.emph, self.last = parts, bg, b, e, emph, last
        self.soft = soft  # letra por línea: borde del wipe más ancho
        self.word_index = word_index  # índice de palabra (solo lectura para hooks de wordfx)
        self.text = "".join(p.text for p in parts)
        self.p = 0.0  # progreso del wipe de toda la palabra (emph: promedio de sus letras)
        self.amp = self.swell = self.sus = 0.0  # bounce: how much of it, share of the scale pop (wide words swell less), held 0..1
        self.edge = 1.0  # × the soft edge of the wipe ("pincel" widens it at the start of the word)
        self.hand_off = e  # when the leading-edge sparkle leaves this word
        self.fx = None  # marea.wordfx.matcher.Match si la palabra lleva efecto semántico (lo asigna la escena)
        self.fx_layer = None
        self.kin = None  # marea.wordfx.fxtypes.KineticWord when the word moves kinetically (assigned by the scene, like fx)


class Dot:
    def __init__(self):
        self.sp = Spr(1.0, 1.6, 0.5)
        self.yp = Spr(0, 2.1, 0.32)
        self.prev = 0.0
        self.op, self.scale, self.y = 0.0, 1.0, 0.0
        self.halo_r, self.halo_a = 0.0, 0.0  # em, alpha


class Item:
    """Una línea de letra o un interludio."""

    def __init__(self, kind, index, src, start, end):
        self.kind, self.index, self.src, self.start, self.end = kind, index, src, start, end
        self.y = Spring(0)
        self.s = Spring(INACTIVE_SCALE)
        self.s.k, self.s.c = TUNING.line_scale_k, TUNING.line_scale_c
        self.s.eps = 1e-4  # escala (~1.0): el umbral por defecto de 0.01 asentaba de golpe un 0.5 % = varios px en el borde de la línea
        self.last_y = 0.0  # y del frame anterior: solo para detectar saltos de scroll
        self.h = 0.0
        self.on = False
        self.duet = False
        self.lead = None  # (begin, end) of the main voice in s from `start`; None for gaps, credit and background-only lines
        self.speed = 1.0  # interludio: factor de velocidad de su animación (>1 en intros más cortas que el plan mínimo)
        self.motion = ""  # perfil automático de la capa por carácter (motion.pick); vacío en interludios y crédito
        self.approx = False  # letra por línea (tiempos repartidos): barrido continuo en vez de animar palabra por palabra
        self.words: list[Word] = []
        self.dots: list[Dot] = []
        self.plan = None
        self.phase = "oculto"
        self.grp_op, self.grp_sc = 0.0, 1.0
        self.blur_tw = Tween(0.0, 400, curves.EASE)
        self.op_tw = Tween(1.0, 400, curves.EASE)
        self.act_tw = Tween(0.0, 450, curves.EASE_OUT)  # crossfade del brillo (--ba/--da)
        self.bgp_tw = Tween(0.0, 550, curves.bezier(0.2, 0.9, 0.25, 1))  # entrada de la voz de fondo
        self.bgo_tw = Tween(0.0, 300, curves.EASE)
        self.blur = self.opacity = self.act = self.bg_p = self.bg_op = 0.0  # valores ya en transición

    @property
    def is_gap(self):
        return self.kind == "gap"

    @property
    def is_credit(self):
        return self.kind == "credit"


def _spread(spans: list[tuple[float, float]], min_s: float) -> list[tuple[float, float]]:
    """Syllable spans of one word with none shorter than `min_s` (or an equal share of the word): the time is borrowed from the
    neighbours inside the word, whose first onset and last end do not move, so nothing drifts from the audio."""
    wb, we = spans[0][0], spans[-1][1]
    m = min(min_s, max(0.0, we - wb) / len(spans))
    if all(e - b >= m - 1e-9 for b, e in spans):
        return spans
    out, prev = [], wb
    for b, e in spans:  # push the short ones forward...
        b = max(b, prev)
        prev = max(e, b + m)
        out.append((b, prev))
    nxt = we
    for i in range(len(out) - 1, -1, -1):  # ...and pull back whatever ran past the end of the word
        e = min(out[i][1], nxt)
        nxt = min(out[i][0], e - m)
        out[i] = (nxt, e)
    return out


def _phase(onset_s: float, i: int) -> float:
    """Phase of the micro-vibrato: fixed by when the word starts (and the letter), so two runs are identical."""
    return ((round(onset_s * 1000) * 73856093 ^ (i + 1) * 19349663) % 1000) / 1000 * 6.28


def _bounce(word: "Word", seconds: float, text: str) -> None:
    chars = max(1, sum(c.isalnum() for c in text))
    sung = seconds * min(1.0, TUNING.bounce_ref_chars / chars)
    word.amp = smoothstep_range(TUNING.bounce_min_s, TUNING.bounce_full_s, sung)
    word.swell = min(1.0, TUNING.bounce_ref_chars / chars)
    word.sus = smoothstep((sung - SUSTAIN_FROM) / (SUSTAIN_FULL - SUSTAIN_FROM))


def _words(syllables: list[Syllable], bg: bool, approx: bool = False) -> list[Word]:
    """approx: tiempos repartidos a partir de una línea (no hay sílabas reales): sin énfasis por letras y con barrido continuo."""
    groups, cur = [], []
    for s in syllables:
        cur.append(s)
        if s.word_end:
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    words = []
    for wi, g in enumerate(groups):
        text = "".join(s.text for s in g)
        wb, we = g[0].begin / 1000, g[-1].end / 1000
        last = wi == len(groups) - 1
        clean = [c for c in text if c.isalnum()]
        spans = _spread([(s.begin / 1000, s.end / 1000) for s in g], TUNING.min_syllable_s)
        if not approx and we - wb >= 1.0 and 1 < len(clean) <= 7:  # énfasis por letras
            parts = []
            for s, (sb, se) in zip(g, spans):  # las letras se reparten dentro de SU sílaba: la pausa entre sílabas ("si… ento") queda sin letras activas
                k = max(1, len(s.text))
                for j, ch in enumerate(s.text):
                    c = Part(ch, sb + (se - sb) * j / k, sb + (se - sb) * (j + 1) / k)
                    c.sb, c.se, c.j, c.k = sb, se, j, k
                    c.phase = _phase(wb, len(parts))
                    parts.append(c)
            words.append(Word(parts, bg, wb, we, True, last, word_index=wi))
            _bounce(words[-1], we - wb, text)
            continue
        parts = [Part(s.text, b, e) for s, (b, e) in zip(g, spans)]
        for u in parts:
            u.sus = smoothstep((u.e - u.b - SUSTAIN_FROM) / (SUSTAIN_FULL - SUSTAIN_FROM))
            u.held = smoothstep_range(VIB_FROM_S, VIB_FULL_S, u.e - u.b)
            u.phase = _phase(wb, 0)
        if approx:  # cada palabra se solapa con sus vecinas: el relleno se lee como un solo barrido por la línea
            ov = APPROX_OVERLAP * (we - wb)
            if wi:
                wb, parts[0].b = wb - ov, parts[0].b - ov
                parts[0].sb = parts[0].b  # the fill reads sb/se, which for a regular syllable are its own span
            if not last:
                we, parts[-1].e = we + ov, parts[-1].e + ov
                parts[-1].se = parts[-1].e
        words.append(Word(parts, bg, wb, we, False, last, approx, word_index=wi))
        if approx and len(words) > 1:  # estimated words overlap: only the newest one carries the sparkle
            words[-2].hand_off = min(words[-2].e, wb)
        if not approx:  # estimated timing: no bounce, only the sweep
            _bounce(words[-1], we - wb, text)
    return words


def _lift(y, gain):
    """Scale only the upward part of a vertical offset (negative = up); the resting offset stays where the prototype put it."""
    return y + min(0.0, y) * (gain - 1.0)


def _prog(t, b, e):
    return clamp01((t - b) / (e - b)) if e > b else float(t >= b)


class Engine:
    align: float | None = None  # layout override of Params.align (e.g. the 16:9 split centres the active line)

    def __init__(self, lyrics: Lyrics, measure: Callable[[Line, bool], float], stage_h: float,
                 font_px: float = 42.0, params: Params | None = None, now: float = 0.0, credit_h: float = 0.0):
        """measure(line, activa) -> alto en px de la línea (la activa crece si tiene voz de fondo).
        credit_h > 0 agrega al final el crédito de la letra («Written by…», «Provided by…») con ese alto: un elemento más
        de la lista que sube con ella, nunca la línea activa."""
        self.p = params or Params()
        self.measure, self.stage_h, self.font_px, self.credit_h = measure, stage_h, font_px, credit_h
        self.t, self.now = 0.0, now
        self.active, self.seek_flag, self.config_flag = -1, True, False
        self.live = frozenset()  # índices que se pintan como activos: la línea activa + anteriores cuyo fin (voz de fondo incluida) no llega
        self._active_range: tuple[int, ...] = ()
        entries = [(l.start, 1, l) for l in lyrics.lines] + [(i.start, 0, i) for i in lyrics.interludes]
        self.items = []
        for idx, (_, _, src) in enumerate(sorted(entries, key=lambda e: e[:2])):
            self.items.append(self._build(idx, src))
        if credit_h > 0 and self.items:
            end = self.items[-1].end
            self.items.append(Item("credit", len(self.items), None, end, end))
        for i, L in enumerate(self.items):
            if L.is_gap and i + 1 < len(self.items):
                L.duet = self.items[i + 1].duet  # los puntos van a la derecha si sigue un dueto

    def _build(self, idx, src):
        if isinstance(src, Interlude):
            L = Item("gap", idx, src, src.start / 1000, src.end / 1000)
            L.dots = [Dot(), Dot(), Dot()]
            # la línea siguiente se activa LOOKAHEAD antes de su inicio y el interludio colapsa en ese instante: el plan debe
            # terminar ahí, si no los puntos se cortan a media salida
            total = (L.end - L.start - LOOKAHEAD) * 1000
            plan_ms = max(total, MIN_PLAN_MS) if idx == 0 else total
            L.speed = plan_ms / total if total > 0 else 1.0  # intro corta: la animación completa se acelera para que quepa
            L.plan = plan_interlude(plan_ms, 0 if idx == 0 else 500)
            return L
        L = Item("line", idx, src, src.start / 1000, src.end / 1000)
        L.duet = src.agent == "v2"
        if src.syllables and src.role not in BG_ROLES:
            L.lead = (src.syllables[0].begin / 1000 - L.start, src.syllables[-1].end / 1000 - L.start)
        L.approx = src.approx
        L.motion = motion.pick(src)
        L.words = _words(src.syllables, False, src.approx)
        for b in src.bg:
            L.words += _words(b.syllables, True, src.approx)
        return L

    # ---- control del tiempo ----
    def start(self, t_ms):
        self.t, self.active, self.seek_flag = t_ms / 1000, -1, True

    def seek(self, t_ms):
        self.t, self.seek_flag = t_ms / 1000, True

    def reconfigure(self):
        """Los parámetros (blur, escala…) cambiaron: recalcula el layout en el próximo frame."""
        self.config_flag = True

    def advance(self, dt, running=True):
        """Un paso fijo. Con running=False (pausa) el tiempo de la canción se detiene pero los springs siguen."""
        if running:
            self.t += dt
        self.now += dt * 1000.0
        self._frame(dt)

    def is_settled(self) -> bool:
        """Return True when pending config/seek flags cleared and all springs/tweens have converged."""
        if self.seek_flag or self.config_flag:
            return False
        now = self.now
        for L in self.items:
            if L.y.pending is not None or L.y.p != L.y.t or L.y.v != 0.0:
                return False
            if L.s.pending is not None or L.s.p != L.s.t or L.s.v != 0.0:
                return False
            for tw in (L.blur_tw, L.op_tw, L.act_tw, L.bgp_tw, L.bgo_tw):
                if tw.v0 != tw.t and now < tw.t0 + tw.dur:
                    return False
            for dot in L.dots:
                for sp in (dot.sp, dot.yp):
                    if abs(sp.p - sp.g) > 1e-4 or abs(sp.v) > 1e-3:
                        return False
            for w in L.words:
                for u in w.parts:
                    for sp in (u.S, u.Y, u.G):
                        if abs(sp.p - sp.g) > 1e-4 or abs(sp.v) > 1e-3:
                            return False
        return True

    def warmup(self, t_ms, dt=1 / 60, preroll_ms=3000):
        """Simulate from `preroll_ms` before `t_ms` so springs settle cleanly before frame 0."""
        from_ms = max(0, t_ms - preroll_ms)
        self.start(from_ms)
        steps = round((t_ms - from_ms) / 1000 / dt)
        if steps == 0:
            self.advance(0.0, running=False)
        else:
            for _ in range(steps):
                self.advance(dt)
        self.t = t_ms / 1000  # keep integer frame alignment on the first frame

    # ---- layout ----
    def _find_active(self):
        a = 0
        for i, L in enumerate(self.items):
            if L.start <= self.t + LOOKAHEAD and not L.is_credit:
                a = i
        return self._prefer_lead(a)

    def _prefer_lead(self, newest, eps=0.0):
        """The main voice owns the scroll: the latest line whose lead is being sung, else `newest` (an early adlib or
        background-only line does not pull the column away from the line still being sung)."""
        if not self.p.lead_scroll:
            return newest
        now = self.t + LOOKAHEAD + eps
        for i in range(min(newest, len(self.items) - 1), -1, -1):  # no items: a song without lyrics
            L = self.items[i]
            if L.lead and L.start + L.lead[0] <= now < L.start + L.lead[1]:
                return i
        return newest

    def _find_live(self, a):
        """El scroll sigue a `a`, pero una línea anterior cuya voz de fondo aún canta (Line.end la incluye) sigue viva, y
        también las secundarias que ya empezaron mientras el ancla espera a la voz principal."""
        return frozenset([a] + [i for i in range(0, a) if self.items[i].kind == "line" and self.t < self.items[i].end and self.items[i].end > self.items[a].start]
                         + [i for i in range(a + 1, len(self.items)) if self.items[i].kind == "line" and self.items[i].start <= self.t + LOOKAHEAD])

    def _relayout(self, reason, now):
        P, items, active = self.p, self.items, self.active
        if not items:
            return
        seek_like = reason != "tick"
        for i, L in enumerate(items):
            L.on = i in self.live
            L.h = ((1.1 * self.font_px if L.on else 0.0) if L.is_gap else
                   self.credit_h if L.is_credit else self.measure(L.src, L.on))
        a = items[active]
        tops, cum = [], 0.0
        for L in items:
            tops.append(cum)
            cum += L.h
        offset = self.stage_h * (P.align if self.align is None else self.align) - a.h / 2 - tops[active]

        interval = None
        if active > 0 and not a.is_gap:
            interval = (a.start - items[active - 1].start) * 1000
        k, c = pos_y_policy(reason == "seek", a.is_gap, interval)

        delay, base = 0.0, 0.0 if seek_like else P.stagger
        for i, L in enumerate(items):
            y = offset + tops[i]
            L.y.k, L.y.c = k, c
            if reason == "init":
                L.y.snap(y)
            else:
                L.y.to(y, delay, now)
            if y + L.h >= 0:
                delay += base
                if i >= active:
                    base /= TUNING.stagger_decay
            plain = L.is_gap or L.is_credit  # ni escala 0.97, ni blur, ni la opacidad de línea inactiva
            on = L.on
            L.s.to(1.0 if on or not P.scale or plain else INACTIVE_SCALE, 0, now)
            if reason == "init":
                L.s.snap(L.s.t)
            blur = 0.0 if plain or on else blur_level(i, active, P.blurm)
            for tw, target in ((L.blur_tw, blur if blur > 0.01 else 0.0),
                               (L.op_tw, 1.0 if plain or not on else TUNING.active_opacity),
                               (L.act_tw, 1.0 if on else 0.0), (L.bgp_tw, 1.0 if on else 0.0),
                               (L.bgo_tw, 1.0 if on else 0.0)):
                tw.snap(target) if reason == "init" else tw.to(target, now)

    # ---- por frame ----
    def _frame(self, dt):
        tick = True  # False en el frame de un init/seek/config: ahí el scroll puede cambiar de golpe y no es un salto
        a = self._find_active()
        live = self._find_live(a)
        if a != self.active or live != self.live or self.seek_flag or self.config_flag:
            reason = ("init" if self.active == -1 else "seek" if self.seek_flag else
                      "config" if self.config_flag else "tick")
            self.active, self.live, self.seek_flag, self.config_flag = a, live, False, False
            tick = reason == "tick"
            n = len(self.items)
            lo, hi = max(0, a - 1), min(n - 1, a + 1)
            near = set(live)
            near.update(range(lo, hi + 1))
            if tick or reason == "config":  # una línea que sale del rango sigue animándose hasta que se asienta: asentarla de golpe la hacía saltar
                near.update(i for i in range(lo) if self.items[i].kind == "line" and self.t < self.items[i].end + TUNING.tail_settle_s)
            self._active_range = tuple(sorted(near)) if n else ()
            self._relayout(reason, self.now)
            for i, L in enumerate(self.items):
                self._render_item(L, i in live, dt if i in near else 0.0)
        else:
            for i in self._active_range:
                self._render_item(self.items[i], i in live, dt)
        now = self.now
        lim = TUNING.jump_log_em * self.font_px
        for L in self.items:
            sy = L.y
            if sy.pending is not None or sy.p != sy.t or sy.v != 0.0:
                sy.step(dt, now)
            if tick and abs(sy.p - L.last_y) > lim:
                log.warning("scroll jump: t=%.3fs item=%d y %.1f -> %.1f px (limit %.1f) active=%d", self.t, L.index, L.last_y, sy.p, lim, self.active)
            L.last_y = sy.p
            ss = L.s
            if ss.pending is not None or ss.p != ss.t or ss.v != 0.0:
                ss.step(dt, now)
            L.blur, L.opacity = L.blur_tw.value(now), L.op_tw.value(now)
            L.act, L.bg_p, L.bg_op = L.act_tw.value(now), L.bgp_tw.value(now), L.bgo_tw.value(now)

    def _render_item(self, L, on, dt):
        if L.is_gap:
            self._render_gap(L, on, dt)
        elif not L.is_credit:
            self._render_line(L, on, dt)

    def _render_gap(self, L, on, dt):
        op, sc, d, phase, f = interlude_snap(L.plan, (self.t - L.start) * 1000 * L.speed) if on else HIDDEN
        L.grp_op, L.grp_sc, L.phase = op, sc, phase
        for i, dot in enumerate(L.dots):
            fi = f[i]
            dot.sp.g = 1.0 + 0.3 * fi  # unlit already at Apple Music size (~0.3 em); lighting adds a slight swell
            if dt:
                v = dot.sp.step(dt)
            else:
                dot.sp.snap(dot.sp.g)
                v = dot.sp.g
            dot.yp.g = -0.06 * fi  # sube conforme se llena, con impulsos al cruzar cada tramo
            if dt:
                for k, th in enumerate((0.02, 0.35, 0.7, 0.97)):
                    if dot.prev < th <= fi:
                        dot.yp.v -= 0.55 + 0.25 * k
                if fi < dot.prev - 0.5:
                    dot.yp.snap(dot.yp.g)
            else:
                dot.yp.snap(dot.yp.g)
            dot.prev = fi
            dot.y = dot.yp.step(dt) if dt else dot.yp.g
            dot.op, dot.scale = d[i], v
            dot.halo_r, dot.halo_a = (0.15 + 0.3 * fi, 0.45 * fi) if fi > 0.02 else (0.0, 0.0)

    def _curve(self):
        """The fill curve in force: the original easing in classic, otherwise the chosen style (an unknown one reads as suave)."""
        P = self.p
        return FILLS["respiro"] if P.classic else FILLS.get(P.fill, FILLS["suave"])

    def fill_at(self, u, t):
        """Share of part `u` filled at song time `t`, in the style in force: what the sparkle follows."""
        return u.fill(t, self._curve())

    def _render_line(self, L, on, dt):
        t, P, snap = self.t, self.p, not dt
        fl = P.float and not P.reduce
        vib = 0.0 if P.reduce else max(0.0, float(P.vib)) * 2.0  # strength: 1.0 is the original amplitude
        curve, pincel = self._curve(), P.fill == "pincel" and not P.classic
        ta = L.start - LOOKAHEAD
        # la capa por carácter vive desde que la línea se activa hasta que su cola termina (POST_MARGIN tras el fin): depende solo del
        # tiempo, así que una línea que sale del rango termina su movimiento en vez de cortarse
        pf = motion.resolve(P.motion, P.reduce, L.motion) if ta <= t <= L.end + motion.POST_MARGIN else None
        wave = pf and replace(pf, lift=pf.lift * TUNING.wave_lift_gain, swell=pf.swell * TUNING.wave_swell_gain)
        for wi, w in enumerate(L.words):
            dip = motion.enter_dip(pf, P.motion_amt, t, ta, wi) * w.amp if pf else 0.0
            w.p = _prog(t, w.b, w.e)
            w.edge = 1.0 + PINCEL_EDGE * (1.0 - w.p) if pincel and 0.0 < w.p < 1.0 else 1.0
            bgk = 2 if w.bg else 1
            if not w.emph:
                self._render_syllable_word(w, L.approx, on, fl, vib, wave, dip, bgk, t, dt, snap, curve)
            else:
                self._render_emph_word(w, on, fl, vib, dip, bgk, t, dt, snap, curve)

    def _render_syllable_word(self, w, approx, on, fl, vib, pf, dip, bgk, t, dt, snap, curve):
        P = self.p
        classic = P.classic
        if pf and w.amp:  # slow words lift their letters higher than quick ones
            pf = replace(pf, lift=pf.lift * (1.0 + (TUNING.slow_lift_gain * P.wave_lift - 1.0) * w.amp))
        # smooth: one movement for the whole word (syllables never move apart), shaped by the word's own time: rises, settles, never overshoots
        v = 0.0
        if fl and w.amp and not classic and w.b < t < w.e + BOUNCE_RELEASE_S:
            p = (t - w.b) / (w.e + BOUNCE_RELEASE_S - w.b)
            v = w.amp * smoothstep(p / BOUNCE_PEAK_AT if p < BOUNCE_PEAK_AT else (1.0 - p) / (1.0 - BOUNCE_PEAK_AT))
        scale = 1.0 + BOUNCE_SCALE * w.swell * (1.0 + SUSTAIN_SCALE * w.sus) * v
        lift = BOUNCE_LIFT * TUNING.lift_gain * (1.0 + SUSTAIN_LIFT * w.sus) * v
        sung, va = [], 0.0  # va: how much micro-vibrato the word gets, from its longest syllable being held
        for u in w.parts:
            raw = _prog(t, u.b, u.e)
            u.p = u.fill(t, curve)
            gs, gy, gg = 1.0, 0.0, 0.0
            if approx:  # sin sílabas reales no hay saltos por palabra: solo el barrido y un brillo suave sobre lo que se canta
                if u.b <= t < u.e and on:
                    gg = GLOW(raw)
            elif classic and fl:  # the original: every syllable pops on its own springs
                if t < u.b:
                    gs, gy = SCALE(0), YOFF(0)
                elif t < u.e:
                    s, y = SCALE(raw), _lift(YOFF(raw), TUNING.lift_gain)  # las notas largas suben y crecen más (solo por encima de 1.0 / de la posición base)
                    gs = s + max(0.0, s - 1.0) * SUSTAIN_SCALE * u.sus
                    gy = y + min(0.0, y) * SUSTAIN_LIFT * u.sus
                    gg = GLOW(raw) * (1 + SUSTAIN_GLOW * u.sus) if on else 0.0
            elif on and u.b <= t < u.e and fl:
                gg = GLOW(raw) * (1 + SUSTAIN_GLOW * u.sus)
            s, y, g = self._springs(u, gs, gy, gg, dt, snap)
            if vib and not approx and g > 0.05:
                va = max(va, min(1.0, g) * u.held)
            sung.append((s, y, g))
        vy = vx = 0.0
        if va:  # one shake for the whole word, so its syllables never come apart
            ph, a = w.parts[0].phase, vib * va
            vy, vx = math.sin(t * 2 * math.pi * 6.3 + ph) * VIB_Y * a, math.sin(t * 2 * math.pi * 4.7 + ph * 1.7) * VIB_X * a
        for u, (s, y, g) in zip(w.parts, sung):
            u.scale, u.y, u.x = (s, y * bgk + vy, vx) if classic else (scale, lift * bgk + vy, vx)
            u.wdy, u.wds = (motion.syllable(pf, P.motion_amt * (P.wave_fast + (1.0 - P.wave_fast) * w.amp), t, u.b, u.e, len(u.text), u.sus, dip, u.y, u.scale - 1.0, P.wave_soft)
                            if pf else None) or (None, None)
            u.glow_r, u.glow_a = ((TUNING.glow_radius + TUNING.glow_radius_gain * g, min(TUNING.glow_alpha * g, 1.0))
                                  if g > 0.01 else (0.0, 0.0))

    def _render_emph_word(self, w, on, fl, vib, dip, bgk, t, dt, snap, curve):
        P = self.p
        # palabra con énfasis: la letra activa crece y brilla; las vecinas caen con la distancia
        for c in w.parts:  # cada sílaba se rellena a su ritmo y respeta las pausas; sus letras se reparten ese avance
            c.p = c.fill(t, curve)
        w.p = sum(c.p for c in w.parts) / len(w.parts)
        active_w = on and P.emph and w.b <= t < w.e
        ai, ap = -1, 0.0
        if active_w:
            for i, c in enumerate(w.parts):
                if c.b <= t < c.e:
                    ai, ap = i, (t - c.b) / (c.e - c.b)
        for i, c in enumerate(w.parts):
            gs, gy, gg = 1.0, 0.0, 0.0
            if P.emph and fl:
                if active_w and ai >= 0:
                    dist = abs(i - ai)
                    fo, gfo = 1 / (1 + dist ** 2.8), 1 / (1 + dist * 0.9)
                    lift = _lift(L_YOFF(ap), TUNING.letter_lift_gain * P.wave_lift)
                    if P.classic:  # the original: unsung letters rest small and the active one grows out of that
                        gs = L_SCALE(0) + (L_SCALE(ap) - L_SCALE(0)) * fo
                        gy = L_YOFF(0) + (lift - L_YOFF(0)) * fo
                    else:  # unsung and sung letters rest at full size: only the pop moves
                        gs = 1.0 + max(0.0, L_SCALE(ap) - 1.0) * fo
                        gy = min(0.0, lift) * fo
                    gg = GLOW(ap) * gfo * (1.15 if w.last else 1.0)
                elif P.classic and t < w.e:
                    gs, gy = L_SCALE(0), L_YOFF(0)
            s, y, g = self._springs(c, gs, gy, gg, dt, snap)
            vy = vx = 0.0
            if vib and active_w and g > 0.05:  # micro-vibrato while the note is held
                a = min(1.0, g) * vib
                vy, vx = math.sin(t * 2 * math.pi * 6.3 + c.phase) * VIB_Y * a, math.sin(t * 2 * math.pi * 4.7 + c.phase * 1.7) * VIB_X * a
            c.scale, c.y, c.x = s, y * 2 * bgk + vy, vx
            d = motion.limit(dip, c.y, motion.LIFT_CAP)  # las letras con énfasis ya tienen su propia animación: aquí solo la entrada
            c.wdy, c.wds = ([d], [0.0]) if d else (None, None)
            c.glow_r, c.glow_a = ((TUNING.emph_glow_radius + TUNING.emph_glow_radius_gain * g, min(TUNING.emph_glow_alpha * g, 1.0))
                                  if g > 0.01 else (0.0, 0.0))
            c.glow_a *= min(1.0, 4.0 * c.p)  # the halo of a letter follows its own fill: nothing glows ahead of the wipe

    def _springs(self, u, gs, gy, gg, dt, snap):
        (u.S.f, u.S.d), (u.Y.f, u.Y.d) = CLASSIC_SPRINGS if self.p.classic else SMOOTH_SPRINGS  # the lift's damping is the Bounce slider
        if self.p.classic:
            u.Y.d = self.p.wob
        u.S.g, u.Y.g, u.G.g = gs, gy, gg
        if snap:
            u.S.snap(gs)
            u.Y.snap(gy)
            u.G.snap(gg)
            return gs, gy, gg
        return u.S.step(dt), u.Y.step(dt), u.G.step(dt)
