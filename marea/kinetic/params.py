"""Parameters of the kinetic engine. Pure data: no Qt, no skia."""
from dataclasses import dataclass, fields, replace

BEHAVIORS = ("neutral", "elastic", "gravity", "fragment", "wave", "impact", "morph", "float", "pulse", "echo", "stretch")

# name -> (min, max): the single source for clamping imported presets and for the studio sliders.
RANGES: dict[str, tuple[float, float]] = {
    "speed": (0.1, 2.5), "intensity": (0.0, 1.5), "gravity": (0.0, 1.0), "elasticity": (0.0, 1.0), "damping": (0.0, 1.0),
    "spacing": (-0.15, 0.8), "size": (40.0, 220.0), "response": (0.0, 1.5), "bounce": (0.0, 0.95), "friction": (0.0, 1.0),
    "cycle": (1.0, 8.0), "dispersion": (0.0, 1.5), "amp": (0.0, 1.0), "freq": (0.05, 2.5), "phase": (0.0, 1.5),
    "imp_strength": (0.0, 1.5), "recovery": (0.0, 1.0), "morph_hold": (0.6, 5.0), "drift": (0.0, 1.5),
    "settle_s": (0.05, 0.6), "active_gain": (0.0, 0.2), "release_s": (0.1, 1.0), "floor_em": (0.8, 6.0),
    "bpm": (0.0, 220.0), "beat_offset_s": (-2.0, 2.0),
}


# Behavior-specific params: only these matter to that behavior, so the studio shows only them (the rest of RANGES is common to all).
RELEVANT: dict[str, tuple[str, ...]] = {
    "neutral": (), "elastic": (), "pulse": (), "echo": (), "stretch": (),
    "gravity": ("gravity", "bounce", "friction", "cycle", "floor_em"),
    "fragment": ("dispersion",),
    "wave": ("amp", "freq", "phase"),
    "impact": ("imp_strength", "recovery"),
    "morph": ("morph_hold",),
    "float": ("drift",),
}
SPECIFIC = frozenset(f for fs in RELEVANT.values() for f in fs)


@dataclass(frozen=True, slots=True)
class KineticParams:
    behavior: str = "neutral"
    speed: float = 1.0
    intensity: float = 0.8
    gravity: float = 0.55
    elasticity: float = 0.55
    damping: float = 0.35
    spacing: float = 0.04  # studio layout only; WordFX keeps the lyric's own spacing
    size: float = 120.0  # studio layout only; WordFX uses the lyric's own size
    response: float = 0.8  # how hard word/beat events kick
    bounce: float = 0.45
    friction: float = 0.25
    cycle: float = 3.2  # gravity: seconds on the ground before the letters rise again
    dispersion: float = 0.7
    amp: float = 0.35
    freq: float = 0.6
    phase: float = 0.5
    imp_strength: float = 0.8
    recovery: float = 0.55
    morph_hold: float = 2.2
    drift: float = 0.6
    settle_s: float = 0.12  # readability: a sung word is back on its anchors this long after wordActive
    active_gain: float = 0.04  # share of the motion that survives while the word is being sung
    release_s: float = 0.25  # how fast full motion returns after wordExit
    floor_em: float = 2.0  # gravity: the floor sits this far under the anchor (or at the frame bottom)
    trails: bool = False
    blur: bool = False
    bpm: float = 0.0  # optional beat grid; 0 = off (events come from the lyric timing only)
    beat_offset_s: float = 0.0

    def clamped(self) -> "KineticParams":
        """Same params with every numeric field inside RANGES, NaN/inf replaced by the default, unknown behavior -> neutral."""
        d = KineticParams()
        out = {}
        for f in fields(self):
            v = getattr(self, f.name)
            if f.name in RANGES:
                lo, hi = RANGES[f.name]
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    v = getattr(d, f.name)
                v = getattr(d, f.name) if v != v or v in (float("inf"), float("-inf")) else min(hi, max(lo, v))
            elif f.name == "behavior":
                v = v if v in BEHAVIORS or v == "semantic" else "neutral"  # "semantic" is resolved per word before simulating
            else:
                v = bool(v)
            out[f.name] = v
        return replace(self, **out)

    def to_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @staticmethod
    def from_dict(raw: dict) -> "KineticParams":
        known = {f.name for f in fields(KineticParams)}
        return KineticParams(**{k: v for k, v in (raw or {}).items() if k in known}).clamped()
