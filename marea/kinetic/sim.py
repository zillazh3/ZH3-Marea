"""Deterministic, seekable per-glyph kinetic simulation. Pure numpy: no Qt, no skia, no `random`.

Units are em (font size = 1), so a 540x960 preview and a 1080x1920 export produce the same transforms.

How "state at time t" works: the simulation starts at `origin_s` and advances in fixed ticks of 1/120 s. Every random value is a
counter hash of (seed, glyph, event count), so there is no generator state. A snapshot of the whole state is kept every 60 ticks
(0.5 s); seeking restores the nearest earlier snapshot and steps forward, so `state_at(t)` is a pure function of its inputs and the
sample after a seek is bit-identical to the one reached by stepping.

Readability: the physics runs free, but what is *presented* is anchor + (physics - anchor) * env(t). env is 1 before `wordActive`, falls to
`active_gain` over `settle_s` and stays there until `wordExit`, then climbs back over `release_s`. Strong motion therefore lives in
enter/exit and the sung word is back on its anchors by `wordActive + settle_s` for every behavior.
"""
import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from marea.kinetic import behaviors as B
from marea.kinetic.consts import (A, CUTA, DELAY, DUR, EC, FLASH, FREE, KICK, MAX_GHOSTS, NCH, NW, PH, PT, Q, R, REL, RMF, SC, SEP, VQ,
                                  VR, VS, VSEP, VX, VY, X, Y)
from marea.kinetic.events import DT, compile_events
from marea.kinetic.params import KineticParams

SNAP_EVERY = 60
MAX_SNAPS = 600
TRAIL_EVERY = 4
TRAIL_LEN = 8
MARGIN = 0.3
GATE_RAMP_S = 0.2  # fade-in of a word's motion when it is gated (see LineSim `gate`)
CAP_EM = 0.05  # while a word is sung nothing is farther than this from its anchor
CAP_RAD = 0.08

_M64 = (1 << 64) - 1
_U = np.uint64


def _mix_int(z: int) -> int:
    z = (z + 0x9E3779B97F4A7C15) & _M64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _M64
    return z ^ (z >> 31)


def seed64(*vals: int) -> int:
    z = 0x6A09E667F3BCC909
    for v in vals:
        z = _mix_int(z ^ (v & _M64))
    return z


def mix(z: np.ndarray) -> np.ndarray:
    z = z + _U(0x9E3779B97F4A7C15)
    z = (z ^ (z >> _U(30))) * _U(0xBF58476D1CE4E5B9)
    z = (z ^ (z >> _U(27))) * _U(0x94D049BB133111EB)
    return z ^ (z >> _U(31))


def u01(z: np.ndarray) -> np.ndarray:
    return (z >> _U(11)).astype(np.float64) * (1.0 / 9007199254740992.0)


@dataclass(frozen=True, slots=True)
class Glyph:
    ch: str
    x: float  # anchor, em
    y: float
    w: float  # advance width, em
    word: int  # word id (any int)
    i: int  # index inside the word


class Frame:
    """Output of `state_at`. Arrays are reused between calls: copy what you keep."""
    __slots__ = ("n", "x", "y", "rotation", "scale_x", "scale_y", "alpha", "split_sep", "split_angle", "flash", "vx", "vy",
                 "n_trail", "trail", "trail_alpha", "n_ghost", "ghost_glyph", "ghost_x", "ghost_y", "ghost_rot", "ghost_scale", "ghost_alpha")

    def __init__(self, n: int):
        self.n = n
        for name in ("x", "y", "rotation", "scale_x", "scale_y", "alpha", "split_sep", "split_angle", "flash", "vx", "vy"):
            setattr(self, name, np.zeros(n))
        self.n_trail = 0
        self.trail = np.zeros((TRAIL_LEN, 5, n))  # per point: x, y, rotation, scale_x, scale_y (oldest first)
        self.trail_alpha = np.zeros(TRAIL_LEN)
        self.n_ghost = 0
        self.ghost_glyph = np.zeros(MAX_GHOSTS, dtype=np.int64)
        self.ghost_x, self.ghost_y, self.ghost_rot, self.ghost_scale, self.ghost_alpha = (np.zeros(MAX_GHOSTS) for _ in range(5))


class LineSim:
    def __init__(self, glyphs: Sequence[Glyph], spans: Sequence[tuple[int, float, float]], params: KineticParams, seed: int,
                 bounds: tuple[float, float, float, float], *, line_start_s: float | None = None, line_end_s: float | None = None,
                 origin_s: float | None = None, lead_s: float = 0.6, reduced: bool = False, tail_s: float = 6.0,
                 gate: bool = False):
        """`spans`: (word id, begin_s, end_s) of the sung words; every glyph's word must be listed. `bounds`: frame (x0, y0, x1, y1) in em.
        `gate`: each word's motion is only shown from its own `wordEnter` (where its animation starts): its letters rest on their anchors
        before it and the motion fades in over GATE_RAMP_S. The simulation itself is the same, so the result stays a pure function."""
        if not glyphs:
            raise ValueError("a kinetic simulation needs at least one glyph")
        self.P = params.clamped()
        if self.P.behavior == "semantic":
            raise ValueError("resolve the 'semantic' behavior to a concrete one per word before simulating")
        self.reduced = reduced
        self.gate = gate
        self.n = n = len(glyphs)
        self.bounds = bounds
        wmap = {w: i for i, (w, _, _) in enumerate(spans)}
        self.m = m = len(spans)
        try:
            self.wi = np.array([wmap[g.word] for g in glyphs], dtype=np.int64)
        except KeyError as e:
            raise ValueError(f"glyph word {e} has no timing span") from None
        fin = lambda v: v if math.isfinite(v) else 0.0  # noqa: E731
        self.hx = np.array([fin(g.x) for g in glyphs])
        self.hy = np.array([fin(g.y) for g in glyphs])
        self.gw = np.array([max(0.05, fin(g.w)) for g in glyphs])
        self.li = np.array([g.i for g in glyphs], dtype=np.float64)
        self.gi = np.arange(n, dtype=np.float64)
        self.ar = np.arange(n)
        self.wb = np.array([b for _, b, _ in spans])
        self.we = np.array([max(b, e) for _, b, e in spans])
        self.widx = np.arange(m)
        self.line_start = min(self.wb) if line_start_s is None else line_start_s
        self.line_end = max(self.we) if line_end_s is None else line_end_s
        self.origin = self.line_start - 1.5 if origin_s is None else origin_s
        self.horizon = self.line_end + tail_s - self.origin
        self.max_tick = int(self.horizon / DT)
        self.lead = lead_s
        # word geometry
        self.wcx, self.wcy, self.wwid = np.zeros(m), np.zeros(m), np.ones(m)
        for w in range(m):
            sel = self.wi == w
            lo, hi = (self.hx[sel] - self.gw[sel] / 2).min(), (self.hx[sel] + self.gw[sel] / 2).max()
            self.wcx[w], self.wcy[w], self.wwid[w] = (lo + hi) / 2, self.hy[sel].mean(), max(0.5, hi - lo)
        # neighbours inside the same word (elastic coupling)
        left, right = np.maximum(self.ar - 1, 0), np.minimum(self.ar + 1, n - 1)
        self.ml = (self.wi[left] == self.wi) & (self.ar > 0)
        self.mr = (self.wi[right] == self.wi) & (self.ar < n - 1)
        self.nl, self.nr = np.where(self.ml, left, self.ar), np.where(self.mr, right, self.ar)
        cnt = self.ml.astype(float) + self.mr
        self.ninv = np.where(cnt > 0, 1.0 / np.maximum(cnt, 1.0), 0.0)
        self.ml, self.mr = self.ml.astype(float), self.mr.astype(float)
        # seeds: counter based, no generator state
        self.gseed = np.array([seed64(seed, g.word, g.i) for g in glyphs], dtype=np.uint64)  # not the glyph's place in this sim: a word looks the same wherever it is simulated
        self.seed01 = u01(mix(self.gseed))
        self.wseed = np.array([seed64(seed, w) for w, _, _ in spans], dtype=np.uint64)
        # bounds (per glyph: an anchor outside the margin is never pulled in)
        x0, y0, x1, y1 = bounds
        self.lox, self.hix = np.minimum(x0 + MARGIN, self.hx), np.maximum(x1 - MARGIN, self.hx)
        self.loy, self.hiy = np.minimum(y0 + MARGIN, self.hy), np.maximum(y1 - MARGIN * 0.9, self.hy)
        self.MS = B.morph_targets(self, x1 - x0)
        # studio only (marea.ui.oleaje): pointer forces on a live simulation. Never switched on for a render or an export.
        self.live = False
        self.pointer: tuple[float, float, str] | None = None
        self.drag, self.drag_xy = -1, (0.0, 0.0)
        self._derive()
        self._init_state()
        self.frame = Frame(n)

    def _init_state(self):
        """Tick 0 with the current params: anchors, zero velocities, the lineEnter events applied."""
        n, m = self.n, self.m
        self.floor_y = np.minimum(self.hy + self.P.floor_em, self.bounds[3])
        self.S = np.zeros((NCH, n))
        self.W = np.zeros((NW, m))
        self.W[DUR] = 1.7
        self.S[X], self.S[Y], self.S[SC], self.S[A], self.S[DELAY] = self.hx, self.hy, 1.0, 1.0, -1.0
        self.trail = np.zeros((TRAIL_LEN + 1, 5, n))
        self.trail_tick = np.full(TRAIL_LEN + 1, -1, dtype=np.int64)
        self.G = np.zeros((MAX_GHOSTS, 9))  # glyph, spawn tick, x, y, rot, scale, scale rate, alpha, fade
        self.gn = 0
        self.ta = np.ones(n)
        self._t1, self._t2 = np.zeros(n), np.zeros(n)
        self._bind()
        self.tick = 0
        self.ev_i = 0
        self.t_sim = 0.0
        self.drag = -1
        self._compile_events()
        self._run_events()
        self._bound()
        self.snaps = {0: self._pack()}
        self._b0 = np.zeros_like(self.S)
        self._b1 = np.zeros_like(self.S)
        self._cn = -1
        self._mixed = np.zeros_like(self.S)

    def _compile_events(self):
        idle = self.P.morph_hold + 1.1 if self.P.behavior == "morph" else 0.0
        self.ev = compile_events(self.origin, list(zip(self.wb, self.we)), self.line_end, self.lead, self.P.bpm, self.P.beat_offset_s, idle)

    def reset(self):
        """Back to tick 0 with the current params (bit-identical to a newly built simulation)."""
        self._init_state()

    def retune(self, params: KineticParams):
        """Studio only: change the params of a running simulation without a visible jump (the state keeps going). A different behavior
        restarts it. Snapshots are dropped, so a later backward seek re-simulates from tick 0 with the new params."""
        p = params.clamped()
        if p.behavior == "semantic":
            raise ValueError("resolve the 'semantic' behavior to a concrete one per word before simulating")
        changed = p.behavior != self.P.behavior
        self.P = p
        self._derive()
        if changed:
            self.reset()
            return
        self.floor_y = np.minimum(self.hy + p.floor_em, self.bounds[3])
        self._compile_events()
        self.ev_i = sum(1 for e in self.ev if e[0] <= self.tick)  # what already happened stays happened
        self.snaps = {}  # new ones are taken as the simulation moves on

    # ---- studio-only pointer interaction --------------------------------------------------------------------------------------
    def set_pointer(self, x: float | None, y: float = 0.0, mode: str = "repel"):
        """Cursor field at (x, y) em: `repel` pushes the letters away, `attract` pulls them in; `off` or x=None does nothing."""
        self.pointer = None if x is None or mode == "off" else (float(x), float(y), mode)

    def grab(self, x: float, y: float, radius: float = 0.65) -> int:
        """Pick the letter nearest to (x, y) within `radius` em and make it follow the pointer; -1 if there is none."""
        d2 = (self.x - x) ** 2 + (self.y - y) ** 2
        i = int(np.argmin(d2))
        if d2[i] > radius * radius:
            return -1
        self.drag, self.drag_xy = i, (float(x), float(y))
        return i

    def drag_to(self, x: float, y: float):
        if self.drag >= 0:
            self.drag_xy = (float(x), float(y))

    def release(self, vx: float = 0.0, vy: float = 0.0):
        """Let go with the pointer's velocity (em/s)."""
        if self.drag >= 0:
            self.vx[self.drag] = min(33.3, max(-33.3, vx)) * 0.7
            self.vy[self.drag] = min(33.3, max(-33.3, vy)) * 0.7
            self.drag = -1

    # ---- plumbing -------------------------------------------------------------------------------------------------------------
    def _bind(self):
        S = self.S
        self.x, self.y, self.vx, self.vy, self.r, self.vr, self.sc, self.vs = S[X], S[Y], S[VX], S[VY], S[R], S[VR], S[SC], S[VS]
        self.q, self.vq, self.sep, self.vsep, self.a, self.flash, self.cuta = S[Q], S[VQ], S[SEP], S[VSEP], S[A], S[FLASH], S[CUTA]
        self.delay, self.kick, self.free, self.rel = S[DELAY], S[KICK], S[FREE], S[REL]
        self._pv = ((self.x, self.vx), (self.y, self.vy), (self.r, self.vr), (self.sc, self.vs), (self.q, self.vq), (self.sep, self.vsep))

    def _derive(self):
        P = self.P
        self.rmf = RMF if self.reduced else 1.0
        self.I = P.intensity * self.rmf
        self.k = 60.0 + 380.0 * P.elasticity
        self.zs = 0.06 + 1.1 * P.damping
        self.c = 2.0 * math.sqrt(self.k) * self.zs
        self.h = DT * P.speed * (0.7 if self.reduced else 1.0)
        self.fdecay = math.exp(-self.h * 6.0)
        self.beh = getattr(B, P.behavior)
        self.want_trail = (P.trails or P.behavior == "echo") and not self.reduced

    def grand(self, salt: int) -> np.ndarray:
        """Per-glyph uniform [0,1): a hash of (glyph seed, that word's event count, salt)."""
        ec = self.W[EC][self.wi].astype(np.uint64)
        return u01(mix(self.gseed ^ (ec * _U(0xD1B54A32D192ED03)) ^ _U((salt * 0x9E3779B97F4A7C15) & _M64)))

    def wrand(self, salt: int) -> np.ndarray:
        ec = self.W[EC].astype(np.uint64)
        return u01(mix(self.wseed ^ (ec * _U(0xD1B54A32D192ED03)) ^ _U((salt * 0x9E3779B97F4A7C15) & _M64)))

    def _pack(self):
        return (self.S.copy(), self.W.copy(), self.trail.copy(), self.trail_tick.copy(), self.G.copy(), self.gn, self.tick, self.ev_i, self.t_sim)

    def _unpack(self, snap):
        np.copyto(self.S, snap[0])
        np.copyto(self.W, snap[1])
        np.copyto(self.trail, snap[2])
        np.copyto(self.trail_tick, snap[3])
        np.copyto(self.G, snap[4])
        self.gn, self.tick, self.ev_i, self.t_sim = snap[5], snap[6], snap[7], snap[8]

    def _run_events(self):
        ev = self.ev
        while self.ev_i < len(ev) and ev[self.ev_i][0] <= self.tick:
            _, kind, w, arg = ev[self.ev_i]
            self.ev_i += 1
            B.on_event(self, kind, w, arg)

    # ---- one tick -------------------------------------------------------------------------------------------------------------
    def _step(self):
        self._run_events()
        h, k, c = self.h, self.k, self.c
        self.t_sim += h
        self.t = self.t_sim
        self.W[PT] += h
        self.ta.fill(1.0)
        d = self.delay
        act = d >= 0.0
        if act.any():
            d[act] -= h
            fire = act & (d < 0.0)
            if fire.any():
                B.fire(self, fire)
        self.beh(self, h)
        if self.live:
            B.live_forces(self, h)
        if self.P.behavior != "fragment":
            B.spr(self, self.vsep, self.sep, 0.0, k, c, h)
        t1 = self._t1
        for pos, vel in self._pv:
            np.multiply(vel, h, out=t1)
            pos += t1
        q = self.q
        out = (q < -0.6) | (q > 1.3)
        if out.any():
            np.clip(q, -0.6, 1.3, out=q)
            self.vq[out] *= -0.3
        neg = self.sc < 0.0
        if neg.any():
            self.sc[neg] = 0.0
            self.vs[neg] = 0.0
        neg = self.sep < 0.0
        if neg.any():
            self.sep[neg] = 0.0
            self.vsep[neg] = 0.0
        self.a += (self.ta - self.a) * min(1.0, h * 4.0)
        self.flash *= self.fdecay
        self._bound()
        if self.P.behavior == "gravity":
            B.collide(self)
        self.tick += 1
        if self.tick % TRAIL_EVERY == 0:
            slot = (self.tick // TRAIL_EVERY) % (TRAIL_LEN + 1)
            tr = self.trail[slot]
            tr[0], tr[1], tr[2], tr[3], tr[4] = self.x, self.y, self.r, self.sc, self.q
            self.trail_tick[slot] = self.tick
        if self.tick % SNAP_EVERY == 0 and self.tick not in self.snaps and len(self.snaps) < MAX_SNAPS:
            self.snaps[self.tick] = self._pack()

    def _bound(self):
        S = self.S
        ok = np.isfinite(S).all(axis=0)
        if not ok.all():  # NaN guard: a broken glyph goes back to its anchor
            bad = ~ok
            S[:, bad] = 0.0
            self.x[bad], self.y[bad], self.sc[bad], self.a[bad], self.delay[bad] = self.hx[bad], self.hy[bad], 1.0, 1.0, -1.0
        for pos, vel, lo_a, hi_a in ((self.x, self.vx, self.lox, self.hix), (self.y, self.vy, self.loy, self.hiy)):
            lo, hi = pos < lo_a, pos > hi_a
            if lo.any():
                pos[lo] = lo_a[lo]
                vel[lo] = np.abs(vel[lo]) * 0.4
            if hi.any():
                pos[hi] = hi_a[hi]
                vel[hi] = -np.abs(vel[hi]) * 0.4

    # ---- seeking --------------------------------------------------------------------------------------------------------------
    def _goto(self, n: int):
        if n < self.tick:
            k = (n // SNAP_EVERY) * SNAP_EVERY
            while k >= 0 and k not in self.snaps:
                k -= SNAP_EVERY
            if k < 0:  # retune() dropped the snapshots: start over with the current params
                self.reset()
            else:
                self._unpack(self.snaps[k])
        while self.tick < n:
            self._step()

    def state_at(self, t_s: float, trails: bool = True) -> Frame:
        """Transforms of every glyph at absolute song time `t_s` (seconds). Same inputs, same output, whatever was sampled before.
        `trails=False` skips the trail and ghost records (a renderer that will not draw them); the transforms are unchanged."""
        u = min(max(0.0, (t_s - self.origin) / DT), float(self.max_tick))
        n = int(u)
        frac = u - n
        if n != self._cn:
            self._goto(n)
            np.copyto(self._b0, self.S)
            self._step()
            np.copyto(self._b1, self.S)
            self._cn = n
        np.subtract(self._b1, self._b0, out=self._mixed)
        self._mixed *= frac
        self._mixed += self._b0
        self._present(min(t_s, self.origin + self.horizon), n, trails)
        return self.frame

    # ---- presentation ---------------------------------------------------------------------------------------------------------
    def env(self, t_s: float) -> tuple[np.ndarray, np.ndarray]:
        """(env, act) per glyph. act is 1 while the word is being sung."""
        P = self.P
        ru = np.clip((t_s - self.wb) / P.settle_s, 0.0, 1.0)
        ru = ru * ru * (3.0 - 2.0 * ru)
        rd = np.clip((t_s - self.we) / P.release_s, 0.0, 1.0)
        rd = rd * rd * (3.0 - 2.0 * rd)
        act = ru * (1.0 - rd)
        env = 1.0 - (1.0 - P.active_gain) * act
        if self.gate:
            env = env * self._gate(t_s)
        return env[..., self.wi], act[..., self.wi]  # t_s may be (m, 1): m instants at once

    def _gate(self, t_s):
        """Per word: 0 before its wordEnter, smoothly up to 1 over GATE_RAMP_S (t_s: a scalar or an (m', 1) array of instants)."""
        u = np.clip((np.asarray(t_s) - (self.wb - self.lead)) / GATE_RAMP_S, 0.0, 1.0)
        return u * u * (3.0 - 2.0 * u)

    def _pose(self, x, y, r, sc, q, t_s):
        env, act = self.env(t_s)
        dx, dy = (x - self.hx) * env, (y - self.hy) * env
        cap = CAP_EM + 4.0 * (1.0 - act)
        k = np.minimum(1.0, cap / (np.hypot(dx, dy) + 1e-9))
        rot = np.clip(np.arctan2(np.sin(r), np.cos(r)) * env, -(CAP_RAD + 8.0 * (1.0 - act)), CAP_RAD + 8.0 * (1.0 - act))
        s_eff, q_eff = 1.0 + (sc - 1.0) * env, q * env
        return self.hx + dx * k, self.hy + dy * k, rot, s_eff * (1.0 - 0.45 * q_eff), s_eff * (1.0 + q_eff), env

    def _present(self, t_s: float, n: int, trails: bool = True):
        F, M = self.frame, self._mixed
        x, y, rot, sx, sy, env = self._pose(M[X], M[Y], M[R], M[SC], M[Q], t_s)
        F.x[:], F.y[:], F.rotation[:], F.scale_x[:], F.scale_y[:] = x, y, rot, sx, sy
        F.alpha[:] = 1.0 + (M[A] - 1.0) * env
        F.split_sep[:] = M[SEP] * env
        F.split_angle[:] = M[CUTA]
        F.flash[:] = M[FLASH] * (self._gate(t_s)[self.wi] if self.gate else 1.0)
        F.vx[:], F.vy[:] = M[VX] * env, M[VY] * env
        bad = ~(np.isfinite(F.x) & np.isfinite(F.y) & np.isfinite(F.rotation) & np.isfinite(F.scale_x) & np.isfinite(F.scale_y))
        if bad.any():  # never hand a NaN to the renderer
            F.x[bad], F.y[bad], F.rotation[bad], F.scale_x[bad], F.scale_y[bad], F.alpha[bad] = self.hx[bad], self.hy[bad], 0.0, 1.0, 1.0, 1.0
        # trails: past tick states, each presented at its own time
        F.n_trail = 0
        if self.want_trail and trails:
            valid = np.flatnonzero((self.trail_tick >= 0) & (self.trail_tick <= n))
            order = valid[np.argsort(self.trail_tick[valid])][-TRAIL_LEN:]
            m = len(order)
            if m:  # every kept pose presented at its own instant, in one vectorised call
                tr = self.trail[order]
                px, py, pr, psx, psy, _ = self._pose(tr[:, 0], tr[:, 1], tr[:, 2], tr[:, 3], tr[:, 4],
                                                     (self.origin + self.trail_tick[order] * DT)[:, None])
                F.trail[:m, 0], F.trail[:m, 1], F.trail[:m, 2], F.trail[:m, 3], F.trail[:m, 4] = px, py, pr, psx, psy
                F.trail_alpha[:m] = (np.arange(m) + 1) / m
            F.n_trail = m
        # echo ghosts: closed form from their spawn record
        F.n_ghost = 0
        G = self.G
        for s in range(min(self.gn, MAX_GHOSTS) if trails else 0):
            age = t_s - (self.origin + G[s, 1] * DT)
            alpha = (G[s, 7] - G[s, 8] * age) * (float(self._gate(t_s)[self.wi[int(G[s, 0])]]) if self.gate else 1.0)
            if age < 0.0 or alpha <= 0.0:
                continue
            j = F.n_ghost
            F.ghost_glyph[j], F.ghost_x[j], F.ghost_y[j], F.ghost_rot[j] = int(G[s, 0]), G[s, 2], G[s, 3], G[s, 4]
            F.ghost_scale[j], F.ghost_alpha[j] = G[s, 5] + G[s, 6] * age, alpha
            F.n_ghost += 1
