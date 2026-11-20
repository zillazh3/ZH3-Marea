"""The behaviors of the kinetic engine, vectorised over the glyphs of one line simulation. Ported from the Kinetic Typography Lab
prototype (em units, fixed tick, per-word phase machines, counter-hash randomness).

`s` is the LineSim. Each behavior is `f(s, h)`: it adds spring/force terms to the velocities for one tick of `h` seconds.
`on_event` and `fire` turn lyric events into impulses and phase changes.
"""
import math

import numpy as np

from marea.kinetic.consts import (DRIFT, DROP, DUR, EC, HOLD, MAX_GHOSTS, MI, MP, MT, PH, PT, REBUILD, RISE, WHOLE)
from marea.kinetic.events import BEAT, DT, LINE_ENTER, MORPH_IDLE, WORD_ACTIVE, WORD_ENTER, WORD_EXIT

TAU = 2.0 * math.pi
G_EM = 2800.0 / 120.0  # prototype gravity (px/s^2 at 120 px) in em/s^2 per unit of `gravity`


def spr(s, v, x, tgt, k, c, h):
    """v += (k (tgt - x) - c v) h, with scratch buffers (k, c may be scalars or per-glyph arrays)."""
    t1, t2 = s._t1, s._t2
    np.subtract(tgt, x, out=t1)
    np.multiply(t1, k, out=t1)
    np.multiply(v, c, out=t2)
    np.subtract(t1, t2, out=t1)
    np.multiply(t1, h, out=t1)
    np.add(v, t1, out=v)


def cz(k, z):
    return 2.0 * np.sqrt(k) * z


def ease(t):
    t = np.clip(t, 0.0, 1.0)
    return np.where(t < 0.5, 4.0 * t * t * t, 1.0 - (-2.0 * t + 2.0) ** 3 / 2.0)


def sstep(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _base(s, k, c, h):
    spr(s, s.vr, s.r, 0.0, k, c, h)
    spr(s, s.vs, s.sc, 1.0, k, c, h)
    spr(s, s.vq, s.q, 0.0, k, c, h)


def _anchor(s, k, c, h):
    spr(s, s.vx, s.x, s.hx, k, c, h)
    spr(s, s.vy, s.y, s.hy, k, c, h)


# ---- continuous behaviors ----------------------------------------------------------------------------------------------------
def neutral(s, h):
    spr(s, s.vx, s.x, s.hx, s.k, s.c, h)
    spr(s, s.vy, s.y, s.hy + np.sin(s.t * 1.3 + s.gi * 0.45) * 0.025 * s.I, s.k, s.c, h)
    _base(s, s.k, s.c, h)


def elastic(s, h):
    k, c, I = s.k, s.c, s.I
    ox, oy = s.x - s.hx, s.y - s.hy
    nbx = (ox[s.nl] * s.ml + ox[s.nr] * s.mr) * s.ninv
    nby = (oy[s.nl] * s.ml + oy[s.nr] * s.mr) * s.ninv
    f = np.sin(s.t * 1.9 - (s.hx - s.wcx[s.wi]) * 1.1)
    spr(s, s.vx, s.x, s.hx + nbx * 0.45, k, c, h)
    spr(s, s.vy, s.y, s.hy + nby * 0.45 + f * 0.03 * I, k, c, h)
    spr(s, s.vr, s.r, np.clip(s.vx / 30.0, -0.35, 0.35), k, c, h)
    spr(s, s.vs, s.sc, 1.0, k, c, h)
    kq = k * 1.6
    spr(s, s.vq, s.q, np.clip(-s.vy / 20.0, -0.45, 0.75) * I + f * 0.05 * I, kq, cz(kq, s.zs), h)


def wave(s, h):
    P, I, k = s.P, s.I, s.k
    A = P.amp * 0.6 * (0.4 + 0.6 * I)
    arg = TAU * P.freq * s.t - P.phase * (s.hx - s.wcx[s.wi]) * 2.0
    kk = k * 1.4
    cc = cz(kk, max(0.5, s.zs))
    spr(s, s.vx, s.x, s.hx + A * 0.15 * np.cos(arg * 0.5 + s.seed01 * 6.0), kk, cc, h)
    spr(s, s.vy, s.y, s.hy + A * np.sin(arg), kk, cc, h)
    spr(s, s.vr, s.r, np.cos(arg) * 0.32 * P.amp * I, kk, cc, h)
    spr(s, s.vs, s.sc, 1.0, k, s.c, h)
    spr(s, s.vq, s.q, np.sin(arg) * 0.28 * P.amp * I, kk, cc, h)


def impact(s, h):
    P = s.P
    ki = 40.0 + 520.0 * P.recovery
    ci = cz(ki, s.zs)
    _anchor(s, ki, ci, h)
    spr(s, s.vr, s.r, 0.0, ki, ci, h)
    spr(s, s.vs, s.sc, 1.0, ki, ci, h)
    spr(s, s.vq, s.q, 0.0, ki * 1.3, cz(ki * 1.3, s.zs * 0.8), h)


def float(s, h):  # noqa: A001  (behavior name)
    P, k, t, sd = s.P, s.k, s.t, s.seed01
    d = P.drift * 0.42 * (0.4 + 0.6 * s.I)
    kk = k * 0.12
    cc = cz(kk, 0.6)
    spr(s, s.vx, s.x, s.hx + d * (np.sin(t * 0.31 + sd * 9.0) + 0.5 * np.sin(t * 0.73 + sd * 3.0)), kk, cc, h)
    spr(s, s.vy, s.y, s.hy + d * (np.cos(t * 0.27 + sd * 5.0) + 0.5 * np.sin(t * 0.61 + sd * 11.0)) * 0.8, kk, cc, h)
    spr(s, s.vr, s.r, 0.28 * np.sin(t * 0.4 + sd * 6.0) * P.drift, kk, cc, h)
    spr(s, s.vs, s.sc, 1.0 + 0.06 * np.sin(t * 0.5 + sd * 4.0), kk, cc, h)
    spr(s, s.vq, s.q, 0.0, k, s.c, h)
    s.ta[:] = 0.72 + 0.28 * np.sin(t * 0.6 + sd * 8.0)


def pulse(s, h):
    br = np.sin(s.t * 2.1 - np.abs(s.hx - s.wcx[s.wi]) * 0.6) * 0.035 * s.I
    _anchor(s, s.k, s.c, h)
    spr(s, s.vr, s.r, 0.0, s.k, s.c, h)
    spr(s, s.vs, s.sc, 1.0 + br, s.k, s.c, h)
    spr(s, s.vq, s.q, br * 0.6, s.k, s.c, h)


def echo(s, h):
    k, I, t = s.k, s.I, s.t
    o = np.sin(t * 0.9 + s.li * 0.6)
    kk = k * 0.6
    cc = cz(kk, 0.7)
    spr(s, s.vx, s.x, s.hx + o * 0.07 * I, kk, cc, h)
    spr(s, s.vy, s.y, s.hy + np.cos(t * 0.7 + s.li * 0.4) * 0.03 * I, kk, cc, h)
    spr(s, s.vr, s.r, o * 0.05 * I, kk, cc, h)
    spr(s, s.vs, s.sc, 1.0, k, s.c, h)
    spr(s, s.vq, s.q, 0.0, k, s.c, h)


def stretch(s, h):
    k, I = s.k, s.I
    o = np.sin(s.t * 1.5 + s.li * 0.55)
    kq = k * 0.9
    _anchor(s, k, s.c, h)
    spr(s, s.vq, s.q, (0.25 + 0.3 * o) * I, kq, cz(kq, s.zs * 0.6), h)
    spr(s, s.vs, s.sc, 1.0, k, s.c, h)
    spr(s, s.vr, s.r, o * 0.05 * I, k, s.c, h)


def morph_targets(s, frame_w):
    """(6, n, 5) composition states per glyph: x, y, rotation, scale, squash. State 0 is the layout itself."""
    hx, hy, n = s.hx, s.hy, s.n
    cx, LW = s.wcx[s.wi], s.wwid[s.wi]
    out = np.zeros((6, n, 5))
    out[0, :, 0], out[0, :, 1], out[0, :, 3] = hx, hy, 1.0
    E = np.clip(frame_w * 0.92 / LW, 1.0, 1.6)
    out[1, :, 0], out[1, :, 1], out[1, :, 3], out[1, :, 4] = cx + (hx - cx) * E, hy, 0.82, -0.12
    a, R = (hx - cx) / LW * 1.5, LW / 1.5
    out[2, :, 0], out[2, :, 1], out[2, :, 2], out[2, :, 3] = cx + R * np.sin(a), hy + R * (1 - np.cos(a)) - R * 0.16, a, 0.9
    o = np.where(s.li % 2 == 1, 1.0, -1.0)
    out[3, :, 0], out[3, :, 1], out[3, :, 3] = hx, hy + o * 0.18, np.where(o > 0, 0.72, 1.16)
    out[4, :, 0], out[4, :, 1], out[4, :, 3], out[4, :, 4] = cx + (hx - cx) * 0.62, hy, 1.0, 0.55
    o2 = np.where(s.gi % 2 == 1, 1.0, -1.0)
    out[5, :, 0], out[5, :, 1], out[5, :, 2], out[5, :, 3], out[5, :, 4] = hx, hy + o2 * 0.06, o2 * 0.42, 0.95, 0.1
    return out


def morph(s, h):
    W, wi = s.W, s.wi
    W[MT] += h
    mt = W[MT][wi]
    e = ease(mt / 1.1)[:, None]
    A = s.MS[W[MP][wi].astype(np.int64), s.ar]
    T = A + (s.MS[W[MI][wi].astype(np.int64), s.ar] - A) * e
    k, c = s.k, s.c
    spr(s, s.vx, s.x, T[:, 0], k, c, h)
    spr(s, s.vy, s.y, T[:, 1], k, c, h)
    spr(s, s.vr, s.r, T[:, 2], k, c, h)
    spr(s, s.vs, s.sc, T[:, 3], k, c, h)
    spr(s, s.vq, s.q, T[:, 4], k, c, h)


# ---- phase-machine behaviors -------------------------------------------------------------------------------------------------
def set_gravity(s, wm, ph):
    W = s.W
    W[PH][wm] = ph
    W[PT][wm] = 0.0
    gm = wm[s.wi]
    s.free[gm] = 0.0
    if ph == DROP:
        s.rel[gm] = (0.05 + s.grand(2) * 0.45 + (s.gi % 7) * 0.03)[gm]
    else:
        s.r[gm] = np.arctan2(np.sin(s.r[gm]), np.cos(s.r[gm]))


def gravity(s, h):
    P, k, c, I, W, wi = s.P, s.k, s.c, s.I, s.W, s.wi
    m = (W[PH] == DROP) & (W[PT] > P.cycle + 1.2)
    if m.any():
        set_gravity(s, m, RISE)
    m = (W[PH] == RISE) & (W[PT] > 1.6)
    if m.any():
        set_gravity(s, m, HOLD)
    ph, pt = W[PH][wi], W[PT][wi]
    drop, rise = ph == DROP, ph == RISE
    free = s.free > 0.5
    pre = drop & ~free
    if pre.any():  # letters leave one after another
        s.rel[pre] -= h
        go = pre & (s.rel <= 0.0)
        if go.any():
            r1, r2, r3 = s.grand(31), s.grand(32), s.grand(33)
            s.free[go] = 1.0
            free = s.free > 0.5
            s.vx[go] += (r1[go] - 0.5) * 1.6 * I
            s.vr[go] += (r2[go] - 0.5) * 5.0 * I
            s.vy[go] -= r3[go] * 1.2 * I
    e = np.where(rise, sstep(pt / 1.2), 1.0)
    kk = k * (0.12 + 0.88 * e)
    cc = np.where(drop, c, cz(kk, max(0.75, s.zs)))
    kx, cx = np.where(free, 0.0, kk), np.where(free, 0.0, cc)
    spr(s, s.vx, s.x, s.hx, kx, cx, h)
    spr(s, s.vy, s.y, s.hy, kx, cx, h)
    spr(s, s.vr, s.r, 0.0, kx, cx, h)
    spr(s, s.vs, s.sc, 1.0, k, c, h)
    kq = k * 1.4
    spr(s, s.vq, s.q, 0.0, np.where(free, kq, k), np.where(free, cz(kq, 0.2 + 0.5 * P.damping), c), h)
    if not free.any():
        return
    s.vy += np.where(free, P.gravity * G_EM * h, 0.0)
    s.vx *= np.where(free, 1.0 - 0.15 * h, 1.0)
    s.vr *= np.where(free, 1.0 - 0.4 * h, 1.0)
    x0, y0, x1, y1 = s.bounds
    ry, rx = 0.46 * s.sc, s.gw * 0.45 * s.sc + 0.02
    iu = np.flatnonzero(free & (s.y > s.floor_y - ry))
    if iu.size:
        v = s.vy[iu]
        down = v > 0.0
        s.y[iu] = (s.floor_y - ry)[iu]
        s.vy[iu] = np.where(down, -v * P.bounce, v)
        s.vq[iu] -= np.where(down & (v > 2.0), np.minimum(v / 14.0, 6.0) * s.rmf, 0.0)
        s.vx[iu] *= np.where(down, 1.0 - P.friction * 0.5, 1.0)
        s.vr[iu] = np.where(down, s.vr[iu] * (1.0 - P.friction) + s.vx[iu] / 3.0, s.vr[iu])
        damp = 1.0 - min(1.0, P.friction * 6.0 * h)
        s.vx[iu] *= damp
        s.vr[iu] *= damp
    top = free & (s.y < ry)
    if top.any():
        s.y[top], s.vy[top] = ry[top], np.abs(s.vy[top]) * P.bounce
    lo = free & (s.x < x0 + rx)
    if lo.any():
        s.x[lo], s.vx[lo] = (x0 + rx)[lo], np.abs(s.vx[lo]) * P.bounce
    hi = free & (s.x > x1 - rx)
    if hi.any():
        s.x[hi], s.vx[hi] = (x1 - rx)[hi], -np.abs(s.vx[hi]) * P.bounce


def collide(s):
    """Circle-circle collisions between the letters that are in free fall. Simultaneous (Jacobi) resolution, deterministic."""
    idx = np.flatnonzero(s.free > 0.5)
    if idx.size < 2:
        return
    x, y, vx, vy = s.x[idx], s.y[idx], s.vx[idx], s.vy[idx]
    r = 0.33 * s.sc[idx]
    dx, dy = x[None, :] - x[:, None], y[None, :] - y[:, None]
    d2, R = dx * dx + dy * dy, r[:, None] + r[None, :]
    hit = np.triu((d2 < R * R) & (d2 > 0.01), 1)
    if not hit.any():
        return
    d = np.sqrt(np.where(hit, d2, 1.0))
    nx, ny = np.where(hit, dx / d, 0.0), np.where(hit, dy / d, 0.0)
    o = np.where(hit, (R - d) * 0.5, 0.0)
    ox, oy = nx * o, ny * o
    s.x[idx] += ox.sum(0) - ox.sum(1)
    s.y[idx] += oy.sum(0) - oy.sum(1)
    vn = (vx[None, :] - vx[:, None]) * nx + (vy[None, :] - vy[:, None]) * ny
    j = np.where(hit & (vn < 0.0), -(1.0 + s.P.bounce) * vn * 0.5, 0.0)
    jx, jy = j * nx, j * ny
    s.vx[idx] += jx.sum(0) - jx.sum(1)
    s.vy[idx] += jy.sum(0) - jy.sum(1)


def scatter(s, wm, instant):
    """Break the words in `wm` apart. instant: place the pieces already scattered (the state a line starts in)."""
    P, W = s.P, s.W
    gm = wm[s.wi]
    cx, cy = s.wcx[s.wi], s.wcy[s.wi]
    a = np.arctan2(s.hy - cy, s.hx - cx + 0.01) + (s.grand(41) - 0.5) * 1.8
    r2, r3, r4 = s.grand(42), s.grand(43), s.grand(44)
    amount = P.dispersion * (0.5 + 0.5 * P.intensity) * s.rmf
    if instant:
        d = (0.8 + 1.7 * r2) * amount
        s.x[gm], s.y[gm] = (s.hx + np.cos(a) * d)[gm], (s.hy + np.sin(a) * d)[gm]
        s.r[gm] = ((r3 - 0.5) * 4.0 * P.dispersion * s.rmf)[gm]
        s.sep[gm] = P.dispersion * 0.32
    else:
        sp = (3.0 + 6.0 * r2) * amount
        s.vx[gm] += (np.cos(a) * sp)[gm]
        s.vy[gm] += (np.sin(a) * sp)[gm]
        s.vr[gm] += ((r3 - 0.5) * 10.0 * P.dispersion * s.rmf)[gm]
        s.vsep[gm] += 3.0 * P.dispersion
        s.flash[gm] = 0.8
    s.cuta[gm] = (r4 * math.pi)[gm]
    W[PH][wm] = DRIFT
    W[PT][wm] = 0.0


def fragment(s, h):
    P, k, c, I, W, wi = s.P, s.k, s.c, s.I, s.W, s.wi
    ph, pt = W[PH][wi], W[PT][wi]
    dur = np.maximum(W[DUR][wi], 1e-3)
    drift, reb = ph == DRIFT, ph == REBUILD
    e = ease(pt / dur)
    kk = np.where(reb, k * (0.06 + 1.1 * e), k)
    cc = np.where(reb, cz(kk, 0.9), c)
    kx, cx = np.where(drift, 0.0, kk), np.where(drift, 0.0, cc)
    spr(s, s.vx, s.x, s.hx, kx, cx, h)
    spr(s, s.vy, s.y, s.hy, kx, cx, h)
    spr(s, s.vr, s.r, 0.0, kx, cx, h)
    n = s.t * 1.1 + s.seed01 * 20.0
    f = np.where(drift, 1.0, 0.0)
    s.vx += f * np.sin(n) * 1.5 * I * h
    s.vy += f * np.cos(n * 1.3) * 1.5 * I * h
    drag = np.where(drift, 1.0 - 1.2 * h, 1.0)
    s.vx *= drag
    s.vy *= drag
    s.vr *= np.where(drift, 1.0 - 0.9 * h, 1.0)
    spr(s, s.vsep, s.sep, np.where(drift, P.dispersion * 0.32, 0.0), np.where(drift, 30.0, kk), np.where(drift, 7.0, cc), h)
    spr(s, s.vs, s.sc, np.where(drift, 0.9, 1.0), k, c, h)
    spr(s, s.vq, s.q, 0.0, k, c, h)
    s.ta[drift] = 0.85


# ---- studio-only live forces ---------------------------------------------------------------------------------------------------
def live_forces(s, h):
    """A grabbed letter follows the pointer; the cursor field pushes or pulls the rest (prototype: radius 1.3 em, 14000 px/s^2 at 120 px)."""
    if s.pointer is not None:
        px, py, mode = s.pointer
        dx, dy = s.x - px, s.y - py
        d2 = dx * dx + dy * dy
        near = (d2 < 1.69) & (d2 > 1e-4)
        if s.drag >= 0:
            near[s.drag] = False
        if near.any():
            dist = np.sqrt(d2[near])
            f = (1.0 - dist / 1.3) ** 2 * (1.0 if mode == "repel" else -1.0) * (14000.0 / 120.0) * s.I
            s.vx[near] += dx[near] / dist * f * h
            s.vy[near] += dy[near] / dist * f * h
    d = s.drag
    if d >= 0:
        gx, gy = s.drag_xy
        s.vx[d] = (gx - s.x[d]) * 28.0
        s.vy[d] = (gy - s.y[d]) * 28.0


# ---- events -------------------------------------------------------------------------------------------------------------------
def fire(s, m):
    """Delayed per-glyph kick: the glyphs in mask `m` get their accent now."""
    P, b = s.P, s.P.behavior
    a = s.kick[m]
    if b == "elastic":
        s.vq[m] += a * 7.0
        s.vy[m] -= a * 2.2
        s.flash[m] = np.maximum(s.flash[m], a * 0.35)
    elif b == "pulse":
        s.vs[m] += a * 4.5
        s.vq[m] += a * 1.2
        s.flash[m] = np.maximum(s.flash[m], a * 0.7)
    elif b == "stretch":
        s.vq[m] += a * 6.0
    elif b == "impact":
        st = P.imp_strength
        r1, r2 = s.grand(11)[m], s.grand(12)[m]
        s.vy[m] -= a * 9.0 * st
        s.vq[m] -= a * 1.6 * st
        s.vr[m] += (r1 - 0.5) * 7.0 * a * st
        s.vx[m] += (r2 - 0.5) * 3.0 * a
        s.flash[m] = np.maximum(s.flash[m], a)


def spawn_ghosts(s, gm, amt):
    env, _ = s.env(s.origin + s.tick * DT)
    for g in np.flatnonzero(gm):
        row = s.G[s.gn % MAX_GHOSTS]
        row[:] = (g, s.tick, s.hx[g] + (s.x[g] - s.hx[g]) * env[g], s.hy[g] + (s.y[g] - s.hy[g]) * env[g], s.r[g], s.sc[g],
                  0.9 * amt + 0.3, 0.5 * min(1.0, amt + 0.2), 0.75)
        s.gn += 1


def dispatch(s, gm, wm, a):
    """A word (or beat) event with accent `a` reaches the glyphs in `gm`."""
    P, b = s.P, s.P.behavior
    amt = a * P.response * s.rmf * (0.4 + 0.6 * P.intensity)
    if b in ("elastic", "stretch"):
        s.kick[gm], s.delay[gm] = amt, s.li[gm] * 0.028
    elif b == "pulse":
        s.kick[gm] = amt
        s.delay[gm] = (np.abs(s.hx - s.wcx[s.wi]) / s.wwid[s.wi] * 0.3)[gm]
    elif b == "impact":
        s.kick[gm], s.delay[gm] = amt, s.li[gm] * 0.02
    elif b == "gravity":
        if a >= 0.8:
            hit = gm & (s.free > 0.5) & (s.grand(21) < 0.5)
            s.vy[hit] -= (amt * 8.0 * s.grand(22))[hit]
            s.vr[hit] += ((s.grand(23) - 0.5) * 4.0 * amt)[hit]
    elif b == "float":
        s.vy[gm] -= amt * 0.9
    elif b in ("neutral", "morph"):
        s.vy[gm] -= amt * 0.6
    elif b == "echo":
        if a >= 0.55:
            spawn_ghosts(s, gm, amt)
    elif b == "fragment":
        whole = gm & (s.W[PH][s.wi] == WHOLE)
        s.vx[whole] += ((s.grand(24) - 0.5) * amt)[whole]
        s.vr[whole] += ((s.grand(25) - 0.5) * amt)[whole]


def on_event(s, kind, w, arg):
    b, W = s.P.behavior, s.W
    wm = np.ones(s.m, dtype=bool) if w < 0 else s.widx == w
    gm = wm[s.wi]
    W[EC][wm] += 1.0  # new event -> new random draws
    if kind == LINE_ENTER:
        if b == "fragment":
            scatter(s, wm, True)
        elif b == "gravity":
            W[PH][wm] = HOLD
        elif b == "morph":
            st = 1.0 + np.floor(s.wrand(5) * 5.0)
            W[MI][wm], W[MP][wm], W[MT][wm] = st[wm], st[wm], 9.0
    elif kind == WORD_ENTER:
        if b == "fragment":  # rebuild so the word is whole when it is sung
            W[PH][wm], W[PT][wm], W[DUR][wm] = REBUILD, 0.0, max(0.25, arg)
        elif b == "morph":
            W[MP][wm], W[MI][wm], W[MT][wm] = W[MI][wm], 0.0, 0.0
    elif kind == WORD_ACTIVE:
        dispatch(s, gm, wm, 1.0)
    elif kind == WORD_EXIT:
        dispatch(s, gm, wm, 0.9)
        if b == "gravity":
            set_gravity(s, wm, DROP)
        elif b == "fragment":
            scatter(s, wm, False)
        elif b == "morph":
            nxt = 1.0 + (W[MI] + 1.0 + np.floor(s.wrand(6) * 4.0)) % 5.0
            W[MP][wm], W[MI][wm], W[MT][wm] = W[MI][wm], nxt[wm], 0.0
    elif kind == MORPH_IDLE:
        W[MP][wm], W[MI][wm], W[MT][wm] = W[MI][wm], 1.0 + W[MI][wm] % 5.0, 0.0
    elif kind == BEAT:
        dispatch(s, gm, wm, arg)
