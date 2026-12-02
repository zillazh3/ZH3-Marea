"""Options of the Pliegue (origami fold) lyric mode."""
from dataclasses import dataclass


@dataclass(frozen=True)
class PliegueOptions:
    intensity: float = 0.65  # 0..1, global: fold depth, bounce and every semantic / Oleaje movement
    folds: int = 3  # most panels a strip opens into (2..4)
    fold_speed: float = 1.0
    texture: float = 0.8  # paper fibers and film grain, 0..1
    light_deg: float = -35.0  # horizontal direction of the single light, negative = from the left
    chorus_wave: bool = True
    semantic_on: bool = True  # WordFX layer: colors and paper behaviors
    oleaje_on: bool = True  # Oleaje layer: per-letter motion of the assigned presets
    chorus_lines: tuple | None = None  # line indices marked by hand; None = detect repeated blocks
    reduced: bool = False  # no motion: strips fade in already open, the grain holds still
    palette: tuple = ()  # dominant colors of the cover art
    transparent: bool = False
    watermark: bool = True
