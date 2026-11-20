"""Adapter between the lyric scene and `marea.kinetic`: one `LineSim` per (line, kinetic assignment), built lazily from the line's
static layout, sampled once per frame, and handed to the draw code as plain per-letter lists (`KinView`). No skia in here.

Coordinates: line-local em (font size = 1) taken from the layout *without* the moments' tracking, so the simulation never depends on
how far the line has scrolled or how wide the letters are spread this frame. The draw adds the offsets to wherever the letter really is.
"""
from collections import OrderedDict
from dataclasses import dataclass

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
    trail: list  # [(dx, dy, rot, sx, sy, fade)] oldest first; each is a per-letter list, fade is 0..1
    ghosts: list  # [(letter, dx, dy, rot, scale, alpha)] expanding outline copies (echo)
    blur: bool
    echo: bool


class _Group:
    __slots__ = ("sim", "sig", "slices")

    def __init__(self, sim, sig, slices):
        self.sim, self.sig, self.slices = sim, sig, slices


class KineticLines:
    def __init__(self, fonts):
        self.fonts = fonts
        self._groups: OrderedDict = OrderedDict()

    def line_views(self, L, lay, rows, widths, size: float, t_s: float, reduce: bool) -> dict:
        """{id(word): KinView} for the words of this line that carry a kinetic assignment."""
        members: dict[KineticWord, list] = {}
        for ri, (row, rw) in enumerate(zip(rows, widths)):
            x0 = lay.width - lay.pad_r - rw if L.duet else lay.pad_l
            for w, wx, _ww in row:
                if w.kin is not None and not w.bg:
                    members.setdefault(w.kin, []).append((w, ri, x0 + wx))
        out = {}
        for kin, ws in members.items():
            grp = self._group(L, lay, size, reduce, kin, ws)
            out.update(self._views(grp, t_s))
        return out

    def _group(self, L, lay, size: float, reduce: bool, kin: KineticWord, ws: list) -> _Group:
        key = (id(L), kin)
        sig = (size, lay.width, len(L.words), reduce, tuple(id(w) for w, _, _ in ws))
        g = self._groups.get(key)
        if g is not None and g.sig == sig:
            self._groups.move_to_end(key)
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
        sim = LineSim(glyphs, spans, kin.params, kin.line_seed, bounds, line_start_s=L.start, line_end_s=L.end, reduced=reduce)
        g = self._groups[key] = _Group(sim, sig, slices)
        while len(self._groups) > _MAX_SIMS:
            self._groups.popitem(last=False)
        return g

    @staticmethod
    def _views(grp: _Group, t_s: float) -> dict:
        sim = grp.sim
        f = sim.state_at(t_s)
        hx, hy = sim.hx, sim.hy
        dx, dy = (f.x - hx).tolist(), (f.y - hy).tolist()
        rot, sx, sy, alpha = f.rotation.tolist(), f.scale_x.tolist(), f.scale_y.tolist(), f.alpha.tolist()
        flash, sep, cut, vx, vy = f.flash.tolist(), f.split_sep.tolist(), f.split_angle.tolist(), f.vx.tolist(), f.vy.tolist()
        trail = [((f.trail[j, 0] - hx).tolist(), (f.trail[j, 1] - hy).tolist(), f.trail[j, 2].tolist(), f.trail[j, 3].tolist(),
                  f.trail[j, 4].tolist(), float(f.trail_alpha[j])) for j in range(f.n_trail)]
        ghosts = [(int(f.ghost_glyph[k]), float(f.ghost_x[k] - hx[f.ghost_glyph[k]]), float(f.ghost_y[k] - hy[f.ghost_glyph[k]]),
                   float(f.ghost_rot[k]), float(f.ghost_scale[k]), float(f.ghost_alpha[k])) for k in range(f.n_ghost)]
        out = {}
        for wid, (a, b) in grp.slices.items():
            out[wid] = KinView(
                dx[a:b], dy[a:b], rot[a:b], sx[a:b], sy[a:b], alpha[a:b], flash[a:b], sep[a:b], cut[a:b], vx[a:b], vy[a:b],
                [(tdx[a:b], tdy[a:b], tr[a:b], tsx[a:b], tsy[a:b], fade) for tdx, tdy, tr, tsx, tsy, fade in trail],
                [(gi - a, *rest) for gi, *rest in ghosts if a <= gi < b], sim.P.blur, sim.P.behavior == "echo")
        return out
