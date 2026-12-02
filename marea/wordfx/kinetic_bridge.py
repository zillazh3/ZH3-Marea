"""Adapter between the lyric scene and `marea.kinetic`: one `LineSim` per (line, kinetic assignment), built lazily from the line's
static layout, sampled once per frame, and handed to the draw code as plain per-letter lists (`KinView`). No skia in here.

Coordinates: line-local em (font size = 1) taken from the layout *without* the moments' tracking, so the simulation never depends on
how far the line has scrolled or how wide the letters are spread this frame. The draw adds the offsets to wherever the letter really is.
"""
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np

from marea.kinetic.sim import Glyph, LineSim
from marea.render.text import LINE_H, PAD_V
from marea.wordfx.fxtypes import KineticWord

KIN_PAD_EM = 3.0  # layers of a kinetic line grow this much (em) on every side so falling or scattered letters are not cut
_MAX_SIMS = 32


@dataclass(slots=True)
class KinView:
    """Per-letter motion of one word at one instant. Offsets are em from the letter's anchor; angles in radians."""
    dx: list
    dy: list
    rot: list
    sx: list
    sy: list
    alpha: list
    flash: list
    sep: list
    cut: list
    vx: list
    vy: list
    trail: list  # [(dx, dy, rot, sx, sy, fade, moving)] oldest first; per-letter lists, fade 0..1, moving = this pose differs from now
    ghosts: list  # [(letter, dx, dy, rot, scale, alpha)] expanding outline copies (echo)
    blur: bool
    echo: bool


@dataclass(slots=True)
class KinStudio:
    """What the Oleaje studio asks of the scene (preview only: an export never has one). `live`: pointer forces on (Free text)."""
    live: bool = False
    pointer: tuple[float, float] | None = None  # device px of the preview surface
    mode: str = "repel"  # cursor field: repel / attract / off
    pressed: bool = False  # the button is down: grab the nearest letter
    anchors: bool = False  # draw each letter's anchor and its offset


class _Group:
    __slots__ = ("sim", "sig", "slices", "last")

    def __init__(self, sim, sig, slices):
        self.sim, self.sig, self.slices, self.last = sim, sig, slices, None


def host_group(sim: LineSim, slices: dict) -> _Group:
    """For a renderer with its own layout (Chroma, Pliegue): a simulation plus {word id: (first, last) glyph} to `sample`."""
    return _Group(sim, None, slices)


def sample(group: _Group, t_s: float, extras: bool = False) -> dict:
    """{word id: KinView} of a hosted simulation at `t_s`."""
    return KineticLines._views(group, t_s, extras)


def pick_hero(candidates) -> int:
    """The one word of a line that gets strong motion: `candidates` are (match score, duration, length, index); -1 when there is none."""
    return max(candidates)[-1] if candidates else -1


class KineticLines:
    def __init__(self, fonts):
        self.fonts = fonts
        self._groups: OrderedDict = OrderedDict()
        self.overlay: list = []  # studio anchors: [(anchor x, anchor y, x, y)] per simulation of the last call, em

    def line_views(self, L, lay, rows, widths, size: float, t_s: float, reduce: bool, extras: bool = True,
                   studio: KinStudio | None = None, ptr: tuple[float, float] | None = None) -> dict:
        """{id(word): KinView} for the words of this line that carry a kinetic assignment. `extras=False` (a dimmed, blurred line) leaves
        out trails, motion blur and ghosts: they would cost draw calls nobody can see. `studio` and `ptr` (line-local em) only come from
        the Oleaje studio: they retune a running simulation when its params change and feed the pointer to a live one."""
        self.overlay = []
        members: dict[KineticWord, list] = {}
        for ri, (row, rw) in enumerate(zip(rows, widths)):
            x0 = lay.width - lay.pad_r - rw if L.duet else lay.pad_l
            for w, wx, _ww in row:
                if w.kin is not None and not w.bg:
                    members.setdefault(w.kin, []).append((w, ri, x0 + wx))
        out = {}
        for kin, ws in members.items():
            grp = self._group(L, lay, size, reduce, kin, ws, studio)
            if studio is not None:
                grp.sim.live = studio.live
                if studio.live:
                    self._pointer(grp, studio, ptr, t_s)
            out.update(self._views(grp, t_s, extras, self.overlay if studio is not None and studio.anchors else None))
        return out

    @staticmethod
    def _pointer(grp: _Group, studio: KinStudio, ptr, t_s: float):
        sim = grp.sim
        if ptr is None:
            if sim.drag >= 0:
                sim.release()
            sim.set_pointer(None)
            return
        x, y = ptr
        sim.set_pointer(x, y, studio.mode)
        if studio.pressed and sim.drag < 0:
            sim.grab(x, y)
        elif studio.pressed:
            sim.drag_to(x, y)
        elif sim.drag >= 0:  # let go with the pointer's speed over the last frame
            lt, lx, ly = grp.last or (t_s, x, y)
            dt = t_s - lt
            sim.release((x - lx) / dt if 0.0 < dt < 0.2 else 0.0, (y - ly) / dt if 0.0 < dt < 0.2 else 0.0)
        grp.last = (t_s, x, y)

    def _group(self, L, lay, size: float, reduce: bool, kin: KineticWord, ws: list, studio: KinStudio | None = None) -> _Group:
        key = (id(L), kin.preset_id, kin.line_seed) if studio is not None else (id(L), kin)  # the studio edits params of a running sim
        sig = (size, lay.width, len(L.words), reduce, tuple(id(w) for w, _, _ in ws))
        g = self._groups.get(key)
        if g is not None and g.sig == sig:
            self._groups.move_to_end(key)
            if studio is not None and g.sim.P != kin.params.clamped():
                g.sim.retune(kin.params)
            return g
        from marea.wordfx import render  # shares the draw code's glyph advances so the anchors match the letters exactly
        index = {id(w): i for i, w in enumerate(L.words)}
        glyphs, spans, slices = [], [], {}
        for w, ri, x in ws:
            g0 = len(glyphs)
            for i, lt in enumerate(render._letters_cached(self.fonts, w.text, size)):
                glyphs.append(Glyph(lt.ch, (x + lt.x + lt.w / 2) / size, PAD_V + (ri + 0.5) * LINE_H, lt.w / size, index[id(w)], i))
            spans.append((index[id(w)], w.b, w.e))
            slices[id(w)] = (g0, len(glyphs))
        bounds = (-KIN_PAD_EM + 0.2, -KIN_PAD_EM + 0.2, lay.width / size + KIN_PAD_EM - 0.2, lay.h_inactive / size + KIN_PAD_EM - 0.2)
        sim = LineSim(glyphs, spans, kin.params, kin.line_seed, bounds, line_start_s=L.start, line_end_s=L.end, reduced=reduce,
                      gate=kin.on_start)
        g = self._groups[key] = _Group(sim, sig, slices)
        while len(self._groups) > _MAX_SIMS:
            self._groups.popitem(last=False)
        return g

    @staticmethod
    def _views(grp: _Group, t_s: float, extras: bool, overlay: list | None = None) -> dict:
        sim = grp.sim
        f = sim.state_at(t_s, extras)
        hx, hy = sim.hx, sim.hy
        if overlay is not None:
            overlay.append((hx.tolist(), hy.tolist(), f.x.tolist(), f.y.tolist()))
        dx, dy = (f.x - hx).tolist(), (f.y - hy).tolist()
        rot, sx, sy, alpha = f.rotation.tolist(), f.scale_x.tolist(), f.scale_y.tolist(), f.alpha.tolist()
        flash, sep, cut, vx, vy = f.flash.tolist(), f.split_sep.tolist(), f.split_angle.tolist(), f.vx.tolist(), f.vy.tolist()
        trail = []
        if f.n_trail:  # a past pose that is the same as the present one would be hidden under the letter: not worth a draw call
            T = f.trail[:f.n_trail]
            tdx, tdy = T[:, 0] - hx, T[:, 1] - hy
            moving = (np.abs(tdx - (f.x - hx)) + np.abs(tdy - (f.y - hy)) + 0.5 * np.abs(T[:, 2] - f.rotation)
                      + np.abs(T[:, 3] - f.scale_x) + np.abs(T[:, 4] - f.scale_y)) > 0.012
            # every other pose (the newest included): half the draw calls for the same look, each drawn twice as strong in the renderer
            trail = [(tdx[j].tolist(), tdy[j].tolist(), T[j, 2].tolist(), T[j, 3].tolist(), T[j, 4].tolist(), float(f.trail_alpha[j]),
                      moving[j].tolist()) for j in range(f.n_trail - 1, -1, -2)[::-1] if moving[j].any()]
        ghosts = [(int(f.ghost_glyph[k]), float(f.ghost_x[k] - hx[f.ghost_glyph[k]]), float(f.ghost_y[k] - hy[f.ghost_glyph[k]]),
                   float(f.ghost_rot[k]), float(f.ghost_scale[k]), float(f.ghost_alpha[k])) for k in range(f.n_ghost)]
        out = {}
        for wid, (a, b) in grp.slices.items():
            out[wid] = KinView(
                dx[a:b], dy[a:b], rot[a:b], sx[a:b], sy[a:b], alpha[a:b], flash[a:b], sep[a:b], cut[a:b], vx[a:b], vy[a:b],
                [(tdx[a:b], tdy[a:b], tr[a:b], tsx[a:b], tsy[a:b], fade, mv[a:b]) for tdx, tdy, tr, tsx, tsy, fade, mv in trail],
                [(gi - a, *rest) for gi, *rest in ghosts if a <= gi < b], sim.P.blur and extras, sim.P.behavior == "echo")
        return out
