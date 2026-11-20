"""Kinetic typography engine: deterministic, seekable per-glyph motion driven by lyric events. No Qt, no skia."""
from marea.kinetic.params import BEHAVIORS, RANGES, KineticParams
from marea.kinetic.sim import Frame, Glyph, LineSim

__all__ = ["BEHAVIORS", "RANGES", "KineticParams", "Frame", "Glyph", "LineSim"]
