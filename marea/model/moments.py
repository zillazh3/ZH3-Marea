"""Cinematic moments: lyric-driven emotional beats (anticipation -> attack -> sustain -> release) that sit on top of any background.

The editor decides, the render only reads: `build_moments` scores every lyric line (emotion, audio energy, chorus, held note, climax,
instrumental break after it), picks few and long moments, and returns a picklable `MomentPlan`. `MomentPlan.sample(t_s, state)` is a
pure function of song time, so preview and export agree frame for frame. No Qt, no Skia. Every tunable lives in `MomentTuning`.

Timing vocabulary of a `Moment`: `start_ms` is where the anticipation begins, `end_ms` is where the release begins, and the envelope
is back to 0 at `fade_end_ms = end_ms + release_ms`. The minimum duration counts from `start_ms` to `end_ms`, so the slow release always
comes on top of it.
"""
from __future__ import annotations

import bisect
from functools import lru_cache
import math
from dataclasses import dataclass, field

import numpy as np

from marea.engine.curves import clamp, clamp01, smoothstep

FREQUENCIES = ("rare", "balanced", "frequent")
TIERS = ("soft", "medium", "peak")
MARKS = ("on", "off")
LENGTHS = ("phrase", "stanza")
LOST_RATE = 100.0  # Hz of the time-dilation table
NEUTRAL_RGB = (128, 128, 128)  # colour of a moment whose lyrics carry no emotion


@dataclass(frozen=True)
class MomentTuning:
    """Every magic number of the feature. Seconds are written as *_ms where the lyrics model uses milliseconds."""
    # envelope
    pre_bars: float = 0.75            # anticipation length in bars (when the audio gives a beat grid)
    pre_default_ms: float = 1200.0    # ... and without one
    pre_min_ms: float = 500.0
    pre_max_ms: float = 2600.0
    pre_level: float = 0.20           # envelope height reached at the end of the anticipation
    attack_ms: float = 1300.0
    release_ms: float = 2000.0
    release_peak_ms: float = 2500.0
    # timing
    merge_gap_ms: float = 1500.0      # qualifying lines closer than this become one moment
    phrase_gap_ms: float = 2500.0     # a line this close is "related": the moment extends over it to reach the minimum duration
    tail_hold_ms: float = 900.0       # keep holding after the last sung word
    break_hold_cap_ms: float = 4000.0  # how far a strong moment may hold into the instrumental break that follows
    break_ms: float = 2000.0          # a gap this long after a line counts as an instrumental break
    bar_snap_start: tuple = (0.25, 1.25)  # the anticipation starts on the latest downbeat this many bars before the line (a window of one bar always holds one)
    # stanza length (MomentSettings.length == "stanza"): the moment covers the emotional run of the trigger line's stanza and eases off as the emotion fades
    stanza_gap_ms: float = 2500.0     # a gap this long between two lines ends a stanza (so does an audio pause across it, or a verse <-> repeated-block change)
    stanza_max_lines: int = 8         # a run of lines with no cut is split after this many lines ...
    stanza_max_s: float = 40.0        # ... or this many seconds
    stanza_line_score: float = 0.28   # the run spans the stanza's lines that score at least this (the trigger line itself scores far higher: the last line of a chorus)
    decay_ratio: float = 0.6          # with audio: the moment keeps holding after the last strong line while the energy stays above this share of the stanza's peak
    decay_max_ms: float = 4000.0      # ... for at most this long
    settle_level: float = 0.6         # the intensity eases from 1 to this level over the dissipation tail, then the release goes on to 0
    settle_max_ms: float = 4000.0
    stanza_budget_factor: float = 1.4  # a stanza moment is long: the coverage budget grows by this much
    # selection (indexed like FREQUENCIES)
    cooldown_s: tuple = (18.0, 10.0, 5.0)  # silence between the end of one release and the start of the next anticipation
    max_coverage: tuple = (0.22, 0.35, 0.50)
    peak_per_s: float = 1.0 / 75.0    # peaks = round(song seconds * this), clamped to [1, peak_max]
    peak_max: int = 3
    min_score: float = 0.28           # below this a line never triggers
    medium_score: float = 0.42
    peak_score: float = 0.50
    # scoring weights (renormalised over the signals that exist, e.g. without audio the energy weight drops out)
    w_emotion: float = 0.30
    w_energy: float = 0.20
    w_chorus: float = 0.20
    w_held: float = 0.15
    w_climax: float = 0.10
    w_break: float = 0.05
    w_silence: float = 0.06           # only when the audio has pauses
    w_build: float = 0.06             # only when the audio has an energy contrast curve
    silence_window_ms: float = 1500.0  # a line that starts this soon after a pause is a dramatic re-entry
    silence_full_ms: float = 2500.0   # a pause this long scores 1
    build_full: float = 0.4           # contrast (next 1.6 s minus previous 1.6 s of the normalised RMS) that scores 1
    held_ms: tuple = (600.0, 1800.0)  # word length range that maps to held-note 0..1
    climax_from: tuple = (0.55, 0.85)  # song position range where the climax weight ramps up
    chorus_similarity: float = 0.80
    # look at depth 1 (the tier and the user's intensity scale it)
    tier_depth: tuple = (0.45, 0.70, 1.00)
    intensity_range: tuple = (0.5, 1.5)  # user intensity 0..1 -> multiplier of the tier depth
    depth_max: float = 1.5
    bg_zoom: float = 0.06
    lyric_zoom: float = 0.025
    dilation: float = 0.65            # fraction of the background speed that is lost
    dilation_hold_s: float = 8.0      # full slow motion this long after the attack; a longer sustain (stanza moments) eases it back ...
    dilation_ease_s: float = 4.0      # ... over this long ...
    dilation_floor: float = 0.35      # ... down to this share of it, so a 30 s moment is not a 30 s crawl
    inactive_opacity: float = 0.45    # opacity multiplier of non-active lines
    focus_blur: float = 4.0           # extra blur sigma of non-active lines (design px, times the scene scale)
    line_scale: float = 0.04
    glow: float = 0.60                # extra glow gain
    breath: float = 0.25              # glow modulation with the audio energy
    grade: float = 0.35
    vignette: float = 0.45
    letterbox: float = 0.07           # bar height as a fraction of the canvas height (medium and peak tiers)
    # held notes: the glow keeps burning after a long word ends, then eases out
    held_word_ms: float = 900.0       # words at least this long get the extension
    hold_ext_ms: float = 800.0        # without audio: how long the glow outlives the word
    hold_ext_min_ms: float = 300.0    # with audio: the extension lasts while the energy stays above `hold_rms_ratio` of the word's, within [min, max]
    hold_ext_max_ms: float = 1600.0
    hold_rms_ratio: float = 0.6
    hold_glow: float = 1.0            # the extension holds the glow level the word ended with, times this
    # breath beat (peak tier): a hush right before the key word, then the word lands
    breath_ms: float = 450.0
    breath_dip: float = 0.45          # share of the moment's glow that goes quiet during the hush
    breath_time_stop: float = 0.92    # share of the background speed that is lost at the bottom of the hush
    hit_glow: float = 0.9             # extra glow gain at the hit, decaying
    hit_onset_ms: float = 120.0       # the hit and the end of the hush are smooth over this long
    hit_tau_ms: float = 700.0
    hit_zoom: float = 0.008           # tiny background push at the hit
    # gentle tracking of the sung line and light leaks (peak tier)
    spacing: float = 0.04             # em added after every letter of the active line at depth 1 (the row grows about its centre, capped by its free margin)
    spacing_margin: float = 0.8
    hold_spacing: float = 1.5         # a held word opens its letters this many times wider than the line while it is held
    leak: float = 0.16                # light-leak alpha at depth 1
    leak_radius: float = 0.55         # leak radius as a fraction of the larger canvas side
    # particles (peak tier, behind the lyrics): slow embers in the emotion colour, positions a pure function of song time
    particles: int = 28               # how many; the layer's static parameters are drawn once from a fixed seed
    particle_alpha: float = 0.55      # peak alpha at depth 1
    particle_radius: tuple = (0.004, 0.011)  # fraction of the larger canvas side
    particle_rise: tuple = (0.012, 0.04)     # canvas heights per second, upwards
    particle_sway: float = 0.02       # horizontal drift amplitude, fraction of the width


TUNING = MomentTuning()


MARK_STRIDE = 10 ** 12  # the k-th repeat of a start gets `start + k * MARK_STRIDE`, so simultaneous lines (duets) are marked apart


def mark_keys(lines) -> list[int]:
    """Key of every line in `MomentSettings.marks`: its start in ms; for lines that share a start, the later ones add `k * MARK_STRIDE`."""
    seen: dict[int, int] = {}
    out = []
    for ln in lines:
        s = int(ln.start)
        out.append(s + MARK_STRIDE * seen.get(s, 0))
        seen[s] = seen.get(s, 0) + 1
    return out


def mark_start(key: int) -> int:
    """The start in ms a mark key refers to."""
    return key % MARK_STRIDE


def _marks_from(raw) -> dict:
    """Marks from a saved file; an entry that is not a (start ms, state) pair is skipped, never fatal."""
    marks = {}
    for entry in raw if isinstance(raw, (list, tuple)) else ():
        try:
            k, v = entry
            marks[int(k)] = str(v)
        except (TypeError, ValueError):
            continue
    return marks


def remap_marks(old_lyrics, new_lyrics, marks: dict) -> dict:
    """Marks are keyed by a line's start in ms. When the lyrics are replaced, keep the marks of lines whose text survived (same index first,
    else the nearest line with the same text) at their new start; marks of lines that are gone are dropped instead of lingering unused."""
    out = {}
    olds, news = old_lyrics.lines, new_lyrics.lines
    index, new_keys = {k: i for i, k in enumerate(mark_keys(olds))}, mark_keys(news)
    for k, v in marks.items():
        i = index.get(k)
        if i is None:
            continue
        same = [j for j, ln in enumerate(news) if ln.text == olds[i].text]
        if same:
            out[new_keys[min(same, key=lambda j: abs(j - i))]] = v
    return out


@dataclass
class MomentSettings:
    """What the user sets (persisted with the cinematic config)."""
    enabled: bool = True
    intensity: float = 0.5            # 0 subtle .. 1 dramatic
    frequency: str = "balanced"
    min_duration_s: float = 6.0
    letterbox: bool = True
    time_dilation: bool = True
    grade: bool = True
    marks: dict = field(default_factory=dict)  # line start ms -> "on" (force a moment there) | "off" (never one there); absent = automatic
    length: str = "phrase"            # "phrase": the trigger line plus its tail | "stanza": its whole emotional stanza (see `default_moments`)

    def clamped(self) -> "MomentSettings":
        return MomentSettings(
            enabled=bool(self.enabled), intensity=clamp(float(self.intensity), 0.0, 1.0),
            frequency=self.frequency if self.frequency in FREQUENCIES else "balanced",
            min_duration_s=clamp(float(self.min_duration_s), 3.0, 15.0),
            letterbox=bool(self.letterbox), time_dilation=bool(self.time_dilation), grade=bool(self.grade),
            marks={int(k): v for k, v in self.marks.items() if v in MARKS},
            length=self.length if self.length in LENGTHS else "phrase")

    def to_dict(self) -> dict:
        c = self.clamped()
        return {"enabled": c.enabled, "intensity": round(c.intensity, 3), "frequency": c.frequency,
                "min_duration_s": round(c.min_duration_s, 2), "letterbox": c.letterbox,
                "time_dilation": c.time_dilation, "grade": c.grade, "marks": [[k, c.marks[k]] for k in sorted(c.marks)],
                "length": c.length}

    @classmethod
    def from_dict(cls, raw) -> "MomentSettings":
        d = raw if isinstance(raw, dict) else {}
        base = cls()
        try:
            return cls(
                enabled=bool(d.get("enabled", base.enabled)), intensity=float(d.get("intensity", base.intensity)),
                frequency=str(d.get("frequency", base.frequency)), min_duration_s=float(d.get("min_duration_s", base.min_duration_s)),
                letterbox=bool(d.get("letterbox", base.letterbox)), time_dilation=bool(d.get("time_dilation", base.time_dilation)),
                grade=bool(d.get("grade", base.grade)), marks=_marks_from(d.get("marks")),
                length=str(d.get("length", base.length))).clamped()  # a file without the key keeps the phrase length it was made with
        except (TypeError, ValueError):
            return base


def default_moments() -> MomentSettings:
    """Settings of a NEW project or preset: stanza length. (`MomentSettings()` itself stays "phrase" so anything saved earlier re-exports the same.)"""
    return MomentSettings(length="stanza")


@dataclass
class Moment:
    start_ms: float
    end_ms: float
    pre_ms: float
    attack_ms: float
    release_ms: float
    tier: str
    depth: float
    rgb: tuple[int, int, int] | None = None  # emotion colour of the grade; None = no tint
    saturation: float = 1.0                  # emotion saturation target of the grade
    score: float = 0.0
    key_ms: float | None = None              # peak tier: start of the word that lands after the breath (None = no breath beat)
    breath_ms: float = 0.0
    holds: dict = field(default_factory=dict)  # word begin ms -> (word end s, glow-extension end s) of every held word inside the moment
    forced: bool = False                     # the user marked the line
    settle_ms: float = 0.0                   # stanza length: the intensity eases from 1 to `settle_level` over this long before `end_ms` ...
    settle_level: float = 0.6                # ... and the release then goes on from that level (0 settle_ms = today's flat sustain)

    @property
    def fade_end_ms(self) -> float:
        return self.end_ms + self.release_ms

    def envelope_at(self, t_ms: float) -> float:
        """0..1: anticipation (0 -> pre_level), attack (smoothstep up), sustain (1), release (smoothstep down). Never snaps."""
        if t_ms <= self.start_ms or t_ms >= self.fade_end_ms:
            return 0.0
        lvl = TUNING.pre_level
        a0 = self.start_ms + self.pre_ms
        if t_ms < a0:
            return lvl * smoothstep((t_ms - self.start_ms) / self.pre_ms)
        a1 = a0 + self.attack_ms
        if t_ms < a1:
            return lvl + (1.0 - lvl) * smoothstep((t_ms - a0) / self.attack_ms)
        if t_ms <= self.end_ms:
            if self.settle_ms > 0.0 and t_ms > self.end_ms - self.settle_ms:  # the emotion is dissipating
                return 1.0 - (1.0 - self.settle_level) * smoothstep((t_ms - (self.end_ms - self.settle_ms)) / self.settle_ms)
            return 1.0
        return (self.settle_level if self.settle_ms > 0.0 else 1.0) * (1.0 - smoothstep((t_ms - self.end_ms) / self.release_ms))

    def hush_at(self, t_ms: float) -> float:
        """0..1: the near-stillness before the key word (rises over `breath_ms`, lets go as the word lands)."""
        if self.key_ms is None:
            return 0.0
        k, on = self.key_ms, TUNING.hit_onset_ms
        if self.breath_ms > 0.0 and k - self.breath_ms < t_ms < k:
            return smoothstep((t_ms - (k - self.breath_ms)) / self.breath_ms)
        return 1.0 - smoothstep((t_ms - k) / on) if k <= t_ms < k + on else 0.0

    def hit_at(self, t_ms: float) -> float:
        """0..1: the word landing: a smooth onset, then a decay that reaches exactly 0 after 4 time constants."""
        if self.key_ms is None or t_ms <= self.key_ms:
            return 0.0
        x = (t_ms - self.key_ms) / TUNING.hit_tau_ms
        if x >= 4.0:
            return 0.0
        return smoothstep((t_ms - self.key_ms) / TUNING.hit_onset_ms) * (math.exp(-x) - math.exp(-4.0)) / (1.0 - math.exp(-4.0))


class MomentState:
    """Reused per-frame output of `MomentPlan.sample` (no allocation per frame). Fields other than `lost_s` only mean something while `env > 0`."""
    __slots__ = ("env", "depth", "bg_zoom", "lyric_zoom", "focus", "line_scale", "glow", "grade", "sat", "rgb", "vignette",
                 "letterbox", "lost_s", "hush", "hit", "spacing", "leak", "particles", "holds")

    def __init__(self):
        self.env = self.depth = self.bg_zoom = self.lyric_zoom = self.focus = self.line_scale = 0.0
        self.glow = 1.0
        self.grade = self.vignette = self.letterbox = self.lost_s = 0.0
        self.sat = 1.0
        self.rgb = NEUTRAL_RGB
        self.hush = self.hit = self.spacing = self.leak = self.particles = 0.0
        self.holds: dict = {}


@dataclass
class MomentPlan:
    moments: list[Moment] = field(default_factory=list)
    letterbox: bool = True
    grade: bool = True
    time_dilation: bool = True
    lost: np.ndarray = field(default_factory=lambda: np.zeros(1), compare=False)  # seconds of background time lost so far, at LOST_RATE Hz
    rms: np.ndarray | None = field(default=None, compare=False, repr=False)  # the audio's normalised RMS: the glow breathes with it (no wordfx needed)
    rms_rate: float = 100.0
    rms_offset_ms: float = 0.0  # audio time = song time + this

    def __post_init__(self):
        self.moments.sort(key=lambda m: m.start_ms)
        self._starts = [m.start_ms for m in self.moments]
        if len(self.lost) <= 1 and self.moments and self.time_dilation:
            self.lost = _build_lost(self.moments)

    def __bool__(self) -> bool:
        return bool(self.moments)

    @property
    def total_lost_s(self) -> float:
        return float(self.lost[-1])

    def _active(self, t_ms: float) -> Moment | None:
        i = bisect.bisect_right(self._starts, t_ms) - 1  # moments never overlap (cooldown), so the last one started is the only candidate
        if i >= 0 and t_ms < self.moments[i].fade_end_ms:
            return self.moments[i]
        return None

    def rms_at(self, t_s: float) -> float | None:
        """Normalised RMS at song time, or None when the plan was built without audio."""
        r = self.rms
        if r is None or len(r) == 0:
            return None
        i = int((t_s * 1000.0 + self.rms_offset_ms) / 1000.0 * self.rms_rate)
        return float(r[min(max(i, 0), len(r) - 1)])

    def lost_at(self, t_s: float) -> float:
        x = t_s * LOST_RATE
        lost = self.lost
        if x <= 0.0 or len(lost) <= 1:
            return 0.0
        i = int(x)
        if i >= len(lost) - 1:
            return float(lost[-1])
        f = x - i
        return float(lost[i]) * (1.0 - f) + float(lost[i + 1]) * f

    def sample(self, t_s: float, st: MomentState, rms: float = 0.5) -> MomentState:
        """Fill `st` for song time `t_s`. `rms` (0..1, 0.5 neutral) makes the glow breathe with the vocal energy."""
        st.lost_s = self.lost_at(t_s) if self.time_dilation else 0.0
        m = self._active(t_s * 1000.0)
        e = m.envelope_at(t_s * 1000.0) if m is not None else 0.0
        st.env = e
        if e <= 1e-4:
            st.env = 0.0
            return st
        T, d = TUNING, m.depth
        de = d * e
        st.depth = d
        st.bg_zoom = T.bg_zoom * de
        st.lyric_zoom = T.lyric_zoom * de
        st.focus = min(1.0, d) * e
        st.line_scale = T.line_scale * de
        t_ms = t_s * 1000.0
        hush, hit = m.hush_at(t_ms), m.hit_at(t_ms)
        st.hush, st.hit, st.holds = hush, hit, m.holds
        st.bg_zoom += T.hit_zoom * hit * e
        st.glow = 1.0 + T.glow * de * (1.0 + T.breath * (2.0 * clamp01(rms) - 1.0)) * (1.0 - T.breath_dip * hush) + T.hit_glow * hit * e
        st.spacing = T.spacing * de if m.tier != "soft" else 0.0
        st.leak = T.leak * de if (self.grade and m.tier == "peak") else 0.0
        st.particles = T.particle_alpha * de if (self.grade and m.tier == "peak") else 0.0
        st.grade = T.grade * de if (self.grade and m.rgb is not None) else 0.0
        st.vignette = T.vignette * de if self.grade else 0.0
        st.sat = 1.0 + (m.saturation - 1.0) * min(1.0, de) if self.grade else 1.0
        st.rgb = m.rgb if m.rgb is not None else NEUTRAL_RGB
        st.letterbox = T.letterbox * e if (self.letterbox and m.tier != "soft") else 0.0
        return st


def _build_lost(moments: list[Moment]) -> np.ndarray:
    n = int(max(m.fade_end_ms for m in moments) / 1000.0 * LOST_RATE) + 2
    rate = np.zeros(n)
    step_ms = 1000.0 / LOST_RATE
    for m in moments:
        ease_from = m.start_ms + m.pre_ms + m.attack_ms + TUNING.dilation_hold_s * 1000.0
        for k in range(max(0, int(m.start_ms / step_ms)), min(n, int(m.fade_end_ms / step_ms) + 1)):
            env = m.envelope_at(k * step_ms)
            keep = 1.0 - (1.0 - TUNING.dilation_floor) * smoothstep((k * step_ms - ease_from) / (TUNING.dilation_ease_s * 1000.0))  # long sustain: the slow motion eases back
            rate[k] = min(0.97, TUNING.dilation * keep * m.depth * env + TUNING.breath_time_stop * m.hush_at(k * step_ms) * env)
    return np.concatenate([[0.0], np.cumsum(rate[:-1])]) / LOST_RATE  # non-decreasing; the rate is capped under 1 so the background clock always moves on


# ---------------------------------------------------------------- scoring

def _words(line) -> list[tuple[int, int]]:
    """(begin, end) ms of every word of the line (a word ends at a syllable with `word_end`)."""
    out, b, last_end = [], None, 0
    for s in line.syllables:
        if b is None:
            b = s.begin
        last_end = s.end
        if s.word_end:
            out.append((b, s.end))
            b = None
    if b is not None:
        out.append((b, last_end))
    return out


def _word_spans(line) -> list[float]:
    return [float(e - b) for b, e in _words(line)]


class _Energy:
    """Windowed means of the normalised RMS curve (audio time = song time + offset)."""

    def __init__(self, analysis, offset_ms: float):
        self.rate, self.off = float(analysis.rate), float(offset_ms)
        rms = np.asarray(analysis.rms, dtype=np.float64)
        self.n = len(rms)
        self.cs = np.concatenate([[0.0], np.cumsum(rms)])
        self.p90 = float(np.percentile(rms, 90)) + 1e-6 if self.n else 1.0

    def mean(self, t0_ms: float, t1_ms: float) -> float:
        i0 = int(clamp((t0_ms + self.off) / 1000.0 * self.rate, 0, self.n - 1))
        i1 = int(clamp((t1_ms + self.off) / 1000.0 * self.rate, i0 + 1, self.n))
        return float((self.cs[i1] - self.cs[i0]) / max(1, i1 - i0))

    def line(self, start: float, end: float) -> tuple[float, float]:
        m = self.mean(start, end)
        level = clamp01(m / self.p90)
        rise = clamp01((m - self.mean(start - 2000.0, start)) / self.p90 * 2.5)
        return level, rise


def _downbeats(analysis, offset_ms: float) -> tuple[list[float], float]:
    """(downbeats in song ms, bar length ms). The bar phase is the one whose beats carry the strongest accents."""
    beats = [b - offset_ms for b in (getattr(analysis, "beats_ms", None) or [])]
    if len(beats) < 8:
        return [], 0.0
    sc = [0.0] * 4
    for t, strength in analysis.accents_ms:
        t -= offset_ms
        k = bisect.bisect_left(beats, t)
        for j in (k - 1, k):
            if 0 <= j < len(beats) and abs(beats[j] - t) <= 120.0:
                sc[j % 4] += strength
    phase = max(range(4), key=lambda p: (sc[p], -p))
    return beats[phase::4], float(np.median(np.diff(beats))) * 4.0


SIGNALS = ("emotion", "energy", "chorus", "held", "climax", "break", "silence", "build")


@lru_cache(maxsize=8)
def _repetition(norms: tuple, similarity: float):
    from marea.hooks.analyze import repetition_maps
    return repetition_maps(list(norms), similarity)


def _line_signals(lyrics, T, analysis, offset_ms, lib, matches, song_ms) -> list[dict]:
    """Per line, each scoring signal in 0..1 (None = the signal does not exist: no emotion data, no audio)."""
    lines = lyrics.lines
    n = len(lines)
    energy = _Energy(analysis, offset_ms) if analysis is not None and len(analysis.rms) else None
    pauses = list(analysis.pauses_ms) if analysis is not None else []
    contrast = np.asarray(analysis.contrast, dtype=np.float64) if analysis is not None and len(analysis.contrast) else None
    if contrast is not None and not contrast.any():
        contrast = None  # an all-zero curve means "not measured": the signal is left out, not scored 0

    emo = None
    if lib is not None and matches is not None:
        emo = [0.0] * n
        for m in matches.values():
            pr = [lib.categories[c].priority for c in m.categories if c in lib.categories and lib.categories[c].kind == "emotion"]
            if pr and 0 <= m.line < n:
                emo[m.line] += max(pr)
        top = max(emo) or 1.0
        emo = [v / top for v in emo]

    from marea.hooks.analyze import normalize
    block, single = _repetition(tuple(normalize(l.text) for l in lines), T.chorus_similarity)

    out = []
    for i, line in enumerate(lines):
        sig = dict.fromkeys(SIGNALS)
        level = 0.0
        if emo is not None:
            sig["emotion"] = emo[i]
        if energy is not None:
            level, rise = energy.line(line.start, line.end)
            sig["energy"] = 0.65 * level + 0.35 * rise
        if block[i]:
            sig["chorus"] = 1.0 if (i + 1 >= n or not block[i + 1]) else 0.7  # the last line of a repeated block is the strongest
        else:
            sig["chorus"] = 0.4 if single[i] else 0.0
        held = 0.0
        if not line.approx:
            spans = _word_spans(line)
            if spans:
                held = smoothstep((max(max(spans), 1.25 * spans[-1]) - T.held_ms[0]) / (T.held_ms[1] - T.held_ms[0]))
        sig["held"] = held
        pos = smoothstep((line.start / max(song_ms, 1.0) - T.climax_from[0]) / (T.climax_from[1] - T.climax_from[0]))
        sig["climax"] = pos * (level if energy is not None else 1.0)
        nxt = lines[i + 1].start if i + 1 < n else song_ms
        sig["break"] = smoothstep((nxt - line.end - 0.6 * T.break_ms) / (0.8 * T.break_ms))
        f_ms = line.start + offset_ms  # audio time of the line's first word
        if pauses:  # the line breaks a silence: the longer the pause that just ended, the more dramatic
            gap = [(b - a) for a, b in pauses if -200.0 <= f_ms - b <= T.silence_window_ms]
            sig["silence"] = clamp01(max(gap) / T.silence_full_ms) if gap else 0.0
        if contrast is not None:  # the music is about to rise
            k = int(clamp(f_ms / 1000.0 * float(analysis.rate), 0, len(contrast) - 1))
            sig["build"] = clamp01(float(contrast[k]) / T.build_full)
        out.append(sig)
    return out


def _combine(sig: dict, T) -> float:
    """Weighted mean of the signals that exist."""
    parts = [(getattr(T, "w_" + k), v) for k, v in sig.items() if v is not None]
    total = sum(w for w, _ in parts)
    return sum(w * v for w, v in parts) / total if total > 0 else 0.0


def _line_scores(lyrics, T, analysis, offset_ms, lib, matches, song_ms) -> list[float]:
    return [_combine(sig, T) for sig in _line_signals(lyrics, T, analysis, offset_ms, lib, matches, song_ms)]


def score_lines(lyrics, analysis=None, audio_offset_ms: float = 0.0, lib=None, matches=None, song_ms: float | None = None,
                signals: list | None = None) -> list[float]:
    """The score (0..1) of every lyric line over the WHOLE song: chorus repetition, energy normalisation and climax position need all of it.
    Selection (`build_moments`) is the cheap part that follows and can be rerun per clip range with these scores.
    signals: a list that receives the per-line signal dicts (`SIGNALS` -> 0..1 or None) the scores were made of, to explain them."""
    if not lyrics.lines:
        return []
    if song_ms is None:
        song_ms = float(max(l.end for l in lyrics.lines) + 1500.0)
    if lib is not None and matches is None:
        from marea.wordfx.matcher import match_lyrics
        matches = match_lyrics(lyrics, lib)
    sig = _line_signals(lyrics, TUNING, analysis, audio_offset_ms, lib, matches, song_ms)
    if signals is not None:
        signals[:] = sig
    return [_combine(s, TUNING) for s in sig]


# ---------------------------------------------------------------- building

def _stanza_bounds(lines, T, analysis, offset_ms: float) -> list[tuple[int, int]]:
    """Stanzas as (first, last) line indexes. The lyrics model has no stanza structure, so a cut falls between two lines when the gap is long
    (`stanza_gap_ms`), a quiet stretch of the audio crosses it, or one line is inside a repeated block and the other is not (verse <-> chorus);
    a run with no cut is split at `stanza_max_lines` / `stanza_max_s`. A pure function of the lyrics and the analysis."""
    n = len(lines)
    if not n:
        return []
    from marea.hooks.analyze import normalize
    block, _ = _repetition(tuple(normalize(l.text) for l in lines), T.chorus_similarity)
    pauses = [(a - offset_ms, b - offset_ms) for a, b in (analysis.pauses_ms if analysis is not None else ())]
    out, a = [], 0
    for k in range(n):
        cut = k + 1 >= n
        if not cut:
            g0, g1 = float(lines[k].end), float(lines[k + 1].start)
            cut = (g1 - g0 >= T.stanza_gap_ms or bool(block[k]) != bool(block[k + 1]) or any(p0 < g1 and p1 > g0 for p0, p1 in pauses)
                   or k + 1 - a >= T.stanza_max_lines or lines[k + 1].end - lines[a].start > T.stanza_max_s * 1000.0)
        if cut:
            out.append((a, k))
            a = k + 1
    return out


def _dissipation_end(energy, pauses, lines, first: int, last: int, limit_ms: float, T) -> float:
    """Where the emotion has faded after the run's last line: the moment keeps holding while the energy stays above `decay_ratio` of the
    run's peak (at most `decay_max_ms`, never past the next line's anticipation or into a pause)."""
    end = float(lines[last].end)
    peak = max(energy.mean(lines[k].start, lines[k].end) for k in range(first, last + 1))
    t, stop = end, min(end + T.decay_max_ms, limit_ms)
    while t < stop and energy.mean(t, t + 100.0) >= T.decay_ratio * peak:
        t += 100.0
    for p0, _ in pauses:
        if end <= p0 < t:
            t = p0
    return t


def _emotion_color(matches, lib) -> tuple[tuple[int, int, int] | None, float]:
    if lib is None or not matches:
        return None, 1.0
    from marea.wordfx.composer import anchor_color, blend_categories
    vs = [blend_categories(m.categories, lib) for m in matches if m.categories and any(c in lib.categories for c in m.categories)]
    if not vs:
        return None, 1.0
    val, aro, tem = (sum(v[k] for v in vs) / len(vs) for k in (0, 1, 3))
    return anchor_color(val, tem, aro), 1.0 + 0.25 * clamp(val, -1.0, 1.0)


def _key_word(lines, first: int, last: int, by_line, lib, earliest: float, latest: float) -> float | None:
    """Start (ms) of the word that lands after the breath: the most meaningful one of the moment's lines (emotion priority), else the longest.
    It must come late enough for the breath to fit after the attack, and be worth landing on (an emotional word or a long note)."""
    best = None
    for li in range(first, last + 1):
        ms = {m.begin_ms: m for m in by_line.get(li, ())}
        for b, e in _words(lines[li]):
            if not earliest <= b <= latest:
                continue
            m = ms.get(b)
            prio = 0.0
            if m is not None:
                emo = [lib.categories[c].priority for c in m.categories if lib is not None and c in lib.categories
                       and lib.categories[c].kind == "emotion"]
                prio = float(max(emo)) if emo else 0.0
            if prio <= 0.0 and e - b < TUNING.held_ms[0]:
                continue
            cand = (prio, e - b, b)
            if best is None or cand > best:
                best = cand
    return float(best[2]) if best else None


def _holds(lines, start: float, end: float, fade_end: float, energy) -> dict:
    """{word begin ms: (word end s, extension end s)} for every held word of the moment (never in approx lines, whose timings are invented)."""
    T, out = TUNING, {}
    for line in lines:
        if line.approx or line.end <= start or line.start >= end:
            continue
        for b, e in _words(line):
            if e - b < T.held_word_ms or e <= start or b >= end:
                continue
            ext = e + T.hold_ext_ms
            if energy is not None:  # the glow lives on while the voice stays strong
                level, t = energy.mean(b, e), float(e)
                while t < e + T.hold_ext_max_ms and energy.mean(t, t + 100.0) >= T.hold_rms_ratio * level:
                    t += 100.0
                ext = clamp(t, e + T.hold_ext_min_ms, e + T.hold_ext_max_ms)
            ext = min(ext, fade_end)
            if ext > e + 50.0:
                out[round(b)] = (e / 1000.0, ext / 1000.0)  # the key the render looks up: round(word.b * 1000)
    return out


def build_moments(lyrics, settings: MomentSettings | None = None, *, analysis=None, audio_offset_ms: float = 0.0, lib=None,
                  matches=None, song_ms: float | None = None, start_limit_ms: float = 0.0,
                  end_limit_ms: float | None = None, range_ms: tuple[float, float] | None = None,
                  scores: list[float] | None = None, report: list | None = None) -> MomentPlan:
    """Plan the cinematic moments of a song (or of a clip of it).

    analysis: `AudioAnalysis` of the local audio (energy, beat grid) or None. lib/matches: wordfx library and `match_lyrics` result
    (emotion); with a lib but no matches they are computed here. start/end limits (song-local ms) keep every envelope inside them: an
    album uses them so a moment is fully released before a track change.
    range_ms: the clip that will be shown/exported. Every envelope (anticipation to release) then lies inside it, so a clip never starts or
    ends in the middle of a moment, and the peak quota and the coverage budget are per clip. Consequence: the first line of a clip cannot
    trigger (no room for the anticipation) and a moment needs its minimum duration plus the release before the clip ends.
    scores: `score_lines(...)` of the whole song when the caller already has them (they do not depend on the range).
    report: if a list, receives `(line_index, reason)` for every line (trigger / covered / muted / below_min_score / no_room_start /
    too_short_after_limit / cooldown / coverage): why a line did or did not get a moment, for tuning."""
    st = (settings or MomentSettings()).clamped()
    T = TUNING
    lines = lyrics.lines
    flags = dict(letterbox=st.letterbox, grade=st.grade, time_dilation=st.time_dilation)
    if not st.enabled or not lines:
        return MomentPlan(**flags)
    if song_ms is None:
        song_ms = float(max(l.end for l in lines) + 1500.0)
    if lib is not None and matches is None:
        from marea.wordfx.matcher import match_lyrics
        matches = match_lyrics(lyrics, lib)

    scores = list(scores) if scores is not None else _line_scores(lyrics, T, analysis, audio_offset_ms, lib, matches, song_ms)
    real = list(scores)  # the tier and the stored score keep the honest value; marks only change who may trigger
    forced = []
    mkeys = mark_keys(lyrics.lines)
    for i, ln in enumerate(lyrics.lines):
        mark = st.marks.get(mkeys[i])
        if mark == "off":
            scores[i] = 0.0  # never a trigger, never a merge partner
        elif mark == "on":
            forced.append(i)
            scores[i] = max(scores[i], T.min_score)  # a forced line also qualifies as a merge partner of its neighbours
    energy = _Energy(analysis, audio_offset_ms) if analysis is not None and len(analysis.rms) else None
    downs, bar_ms = _downbeats(analysis, audio_offset_ms) if analysis is not None else ([], 0.0)
    pre_nom = clamp(T.pre_bars * bar_ms, T.pre_min_ms, T.pre_max_ms) if bar_ms else T.pre_default_ms
    min_ms = st.min_duration_s * 1000.0
    fi = FREQUENCIES.index(st.frequency)
    rng = (float(range_ms[0]), float(range_ms[1])) if range_ms is not None and range_ms[1] > range_ms[0] else None
    span_ms = rng[1] - rng[0] if rng else song_ms  # the quota and the budget are per clip when there is one
    stanza_mode = st.length == "stanza"
    cooldown_ms, budget_ms = T.cooldown_s[fi] * 1000.0, T.max_coverage[fi] * span_ms * (T.stanza_budget_factor if stanza_mode else 1.0)
    peak_n = int(clamp(round(span_ms / 1000.0 * T.peak_per_s), 1, T.peak_max))
    scale = T.intensity_range[0] + st.intensity * (T.intensity_range[1] - T.intensity_range[0])
    lo = max(0.0, float(start_limit_ms), rng[0] if rng else 0.0)
    hi = min(x for x in (end_limit_ms, rng[1] if rng else None) if x is not None) if (end_limit_ms is not None or rng) else None
    why: dict[int, str] = {}  # per line: what happened to it (for `report`)
    for i, sc in enumerate(scores):
        why[i] = "muted" if st.marks.get(mkeys[i]) == "off" else "below_min_score" if sc < T.min_score else ""

    def drop(i: int, reason: str) -> None:  # a line already shown as a trigger or covered by one keeps that
        if why[i] not in ("trigger", "covered"):
            why[i] = reason

    by_line: dict[int, list] = {}
    for m in (matches or {}).values():
        by_line.setdefault(m.line, []).append(m)

    stanzas, stanza_of, muted, pauses = [], {}, [k for k, ln in enumerate(lines) if st.marks.get(mkeys[k]) == "off"], []
    if stanza_mode:
        stanzas = _stanza_bounds(lines, T, analysis, audio_offset_ms)
        stanza_of = {k: n for n, (a, b) in enumerate(stanzas) for k in range(a, b + 1)}
        pauses = [(a - audio_offset_ms, b - audio_offset_ms) for a, b in (analysis.pauses_ms if analysis is not None else ())]

    chosen: list[Moment] = []
    peaks = 0
    covered = 0.0
    forced_set = set(forced)  # the user's marks go first: automatic picks then keep their distance from them
    auto = sorted((i for i, s in enumerate(scores) if s >= T.min_score and i not in forced_set), key=lambda i: (-scores[i], i))
    for i in forced + auto:
        is_forced = i in forced_set
        score = real[i]
        tier = ("peak" if peaks < peak_n and score >= T.peak_score else "medium" if (score >= T.medium_score or is_forced) else "soft")
        release = T.release_peak_ms if tier == "peak" else T.release_ms
        first = i
        if stanza_mode:
            # the emotional run of the trigger line's stanza: its first to its last line that carries emotion, never across a muted line
            a, b = stanzas[stanza_of[i]]
            a = max([a] + [k + 1 for k in muted if k < i])
            b = min([b] + [k - 1 for k in muted if k > i])
            strong = [k for k in range(a, b + 1) if scores[k] >= T.stanza_line_score or k == i]
            first, j = strong[0], strong[-1]
            s_line, end = float(lines[first].start), float(lines[j].end)
            nxt = float(lines[j + 1].start) if j + 1 < len(lines) else song_ms
            end += T.tail_hold_ms
            if energy is not None:  # keep holding while the music stays strong, never into the next line's anticipation or a pause
                end = max(end, _dissipation_end(energy, pauses, lines, first, j, nxt - T.pre_min_ms, T))
        else:
            s_line = float(lines[i].start)
            # forward span: merge qualifying neighbours, extend over related ones until the minimum, then hold the tail
            j, end = i, float(lines[i].end)
            while j + 1 < len(lines):
                gap = lines[j + 1].start - end
                merge = gap < T.merge_gap_ms and scores[j + 1] >= T.min_score
                reach = gap < T.phrase_gap_ms and (end + T.tail_hold_ms) - (s_line - pre_nom) < min_ms
                if not (merge or reach):
                    break
                j += 1
                end = max(end, float(lines[j].end))
            end += T.tail_hold_ms
            nxt = float(lines[j + 1].start) if j + 1 < len(lines) else song_ms
        if tier != "soft" and nxt - lines[j].end >= T.break_ms and not (stanza_mode and energy is not None):  # a strong line before an instrumental break: keep the mood over the music (stanza length with audio follows the energy instead)
            end = max(end, min(lines[j].end + T.tail_hold_ms + T.break_hold_cap_ms, nxt - T.pre_min_ms))

        # start: on the downbeat before the line when there is a grid, else a fixed anticipation
        start = s_line - pre_nom
        if downs:
            cands = [d for d in downs if s_line - T.bar_snap_start[1] * bar_ms <= d <= s_line - T.bar_snap_start[0] * bar_ms]
            if cands:
                start = cands[-1]
        start = max(start, lo)
        if s_line - start < T.pre_min_ms:  # no room for the anticipation before the start limit
            drop(i, "no_room_start")
            continue
        pre = clamp(s_line - start, T.pre_min_ms, T.pre_max_ms)
        start = s_line - pre
        end = max(end, start + min_ms)
        if downs:  # release on a downbeat (the next one at or after the natural end, within a bar)
            k = bisect.bisect_left(downs, end)
            if k < len(downs) and downs[k] - end <= bar_ms:
                end = downs[k]
        if hi is not None and end + release > hi:
            end = hi - release
        if end - start < min_ms:
            drop(i, "too_short_after_limit")
            continue

        fade_end = end + release
        if any(not (start >= c.fade_end_ms + cooldown_ms or fade_end + cooldown_ms <= c.start_ms) for c in chosen):
            drop(i, "cooldown")
            continue
        if chosen and not is_forced and covered + (fade_end - start) > budget_ms:
            drop(i, "coverage")
            continue

        attack = T.attack_ms
        if pre + attack > 0.8 * (end - start):  # tiny custom minimum: keep the ramps proportional
            k = 0.8 * (end - start) / (pre + attack)
            pre, attack = pre * k, attack * k
        rgb, sat = _emotion_color([m for li in range(first, j + 1) for m in by_line.get(li, ())], lib)
        key = _key_word(lines, first, j, by_line, lib, start + pre + attack + T.breath_ms, end - 300.0) if tier == "peak" else None
        settle = clamp(end - float(lines[j].end), 0.0, min(T.settle_max_ms, max(0.0, end - (start + pre + attack)))) if stanza_mode else 0.0
        chosen.append(Moment(start, end, pre, attack, release, tier, min(T.depth_max, T.tier_depth[TIERS.index(tier)] * scale),
                             rgb, sat, score, key, T.breath_ms if key is not None else 0.0,
                             _holds(lines, start, end, fade_end, energy), is_forced, settle, T.settle_level))
        covered += fade_end - start
        peaks += tier == "peak"
        why[i] = "trigger"
        for k in range(first, j + 1):
            if k != i:
                why[k] = "covered"
    if report is not None:
        report.extend(sorted((i, r or "below_priority") for i, r in why.items()))
    if energy is not None:
        flags.update(rms=np.asarray(analysis.rms, dtype=np.float32), rms_rate=float(analysis.rate), rms_offset_ms=float(audio_offset_ms))
    return MomentPlan(chosen, **flags)
