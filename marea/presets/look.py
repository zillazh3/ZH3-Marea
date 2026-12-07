"""A song's look, without Qt: lyric mode and every knob that goes with it, plus the one place that turns it into renderer options.

The Editor (preview and export) and the Album (preview and export) resolve through here, so they cannot drift apart. A look never
holds what belongs to the song (title, artist, background, cinematic moments, chorus lines, glitch spans) or to the album (watermark).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace

from marea.engine.engine import Params
from marea.model.background import BackgroundConfig
from marea.model.chroma import AtmosphereOptions, ChromaColors, ChromaOptions
from marea.model.pliegue import PliegueOptions
from marea.presets.schema import FIELDS, FxSettings, _clean, _hex_to_rgb, apply, from_state
from marea.render.scene import Style

MODES = ("standard", "chroma", "pliegue")

# FxSettings field -> (settings key, slider scale, lo, hi); a preset stores the value, the settings the slider position
SLIDERS = {
    "pl_intensity": ("pliegue/intensity", 100, 0, 100),
    "pl_folds": ("pliegue/folds", 1, 2, 4),
    "pl_speed": ("pliegue/speed", 100, 50, 200),
    "pl_texture": ("pliegue/texture", 100, 0, 100),
    "pl_light": ("pliegue/light", 1, -80, 80),
    "pl_wet": ("pliegue/wet", 100, 0, 100),
}
CHECKS = {"pl_semantic": "pliegue/semantic", "pl_oleaje": "pliegue/oleaje", "pl_wave": "pliegue/wave",
          "pl_pen": "pliegue/pen"}
FONT_KEY, FONT_DEFAULT = "pliegue/font", "Segoe Print"
# FxSettings field -> (settings key, option / color role); an empty setting means "from the cover"
COLOR_KEYS = {"pl_paper": ("pliegue/paper", "paper"), "pl_background": ("pliegue/background", "background"),
              "pl_ink": ("pliegue/ink", "ink"), "pl_accent": ("pliegue/accent", "accent")}
# FxSettings field -> PliegueOptions field
_PLIEGUE = {"pl_intensity": "intensity", "pl_folds": "folds", "pl_speed": "fold_speed", "pl_texture": "texture",
            "pl_light": "light_deg", "pl_wet": "wet", "pl_semantic": "semantic_on", "pl_oleaje": "oleaje_on",
            "pl_wave": "chorus_wave", "pl_pen": "pen", "pl_font": "font",
            **{name: role for name, (_, role) in COLOR_KEYS.items()}}

_STYLE_KEYS = tuple(k for k, (sec, tgt, _, _) in FIELDS.items() if tgt == "style" and sec != "marca_de_agua") + ("credit",)
_PARAM_KEYS = tuple(k for k, (_, tgt, _, _) in FIELDS.items() if tgt == "params") + ("reduce",)
_FX_KEYS = tuple(k for k, (sec, tgt, _, _) in FIELDS.items() if tgt == "fx" and sec != "cinematica")


@dataclass
class ChromaKnobs:
    animation: float = 0.65
    semantic: float = 0.55
    accent: float = 0.35
    texture: bool = False
    reduced: bool = False


@dataclass
class TrackLook:
    mode: str = "standard"
    style: Style = field(default_factory=Style)
    params: Params = field(default_factory=Params)
    fx: FxSettings = field(default_factory=FxSettings)
    chroma: ChromaKnobs = field(default_factory=ChromaKnobs)
    colors: ChromaColors = field(default_factory=ChromaColors)
    atmosphere: AtmosphereOptions = field(default_factory=AtmosphereOptions)
    preset: str = ""  # name of the applied Corriente (a label: its values are already in the fields above)

    def to_dict(self) -> dict:
        """The same shape as the project's editor state. Two looks are the same look when these are equal."""

        def pick(obj, keys):
            return {k: list(v) if isinstance(v := getattr(obj, k), tuple) else v for k in keys}

        atmosphere = replace(self.atmosphere, glitch_spans=()).to_dict()
        return {"mode": self.mode, "style": pick(self.style, _STYLE_KEYS), "params": pick(self.params, _PARAM_KEYS),
                "fx": pick(self.fx, _FX_KEYS), "chroma": vars(self.chroma).copy(),
                "chroma_colors": pick(self.colors, ("background", "lyrics", "accent", "invert")),
                "chroma_atmosphere": atmosphere, "preset": self.preset}

    @classmethod
    def from_dict(cls, data) -> "TrackLook":
        """File data is untrusted: only whitelisted keys, with checked types and ranges; anything else keeps its default."""
        data = data if isinstance(data, dict) else {}

        def section(name, keys=None) -> dict:
            value = data.get(name)
            if not isinstance(value, dict):
                return {}
            return value if keys is None else {k: value[k] for k in keys if k in value}

        state = {"style": section("style", _STYLE_KEYS), "params": section("params", _PARAM_KEYS), "fx": section("fx", _FX_KEYS)}
        style, params, _, fx = apply(from_state(state), Style(), Params(), BackgroundConfig(), FxSettings())
        for target, source, key in ((style, state["style"], "credit"), (params, state["params"], "reduce")):
            if isinstance(source.get(key), bool):
                setattr(target, key, source[key])
        raw, knobs = section("chroma"), ChromaKnobs()
        for name, value in vars(knobs).items():
            kind = ("bool", None) if isinstance(value, bool) else ("num", (0.0, 1.0))
            setattr(knobs, name, _clean(*kind, raw.get(name), value))
        mode, preset = data.get("mode"), data.get("preset")
        return cls(mode if mode in MODES else "standard", style, params, fx, knobs,
                   ChromaColors.from_project(data.get("chroma_colors")),
                   replace(AtmosphereOptions.from_project(data.get("chroma_atmosphere")), glitch_spans=()),
                   preset[:60] if isinstance(preset, str) else "")


# ---------------- the Editor's remembered settings (anything with `.value(key, default, type=)`) ----------------
def pliegue_values(settings) -> dict:
    """The Pliegue look as FxSettings fields (what a preset captures)."""
    defaults, out = PliegueOptions(), {}
    for name, (key, scale, lo, hi) in SLIDERS.items():
        fallback = round(getattr(defaults, _PLIEGUE[name]) * scale)
        try:
            value = int(settings.value(key, fallback, type=int))
        except (TypeError, ValueError, OverflowError):
            value = fallback
        out[name] = max(lo, min(hi, value)) / scale
    for name, key in CHECKS.items():
        out[name] = settings.value(key, getattr(defaults, _PLIEGUE[name]), type=bool)
    out["pl_font"] = str(settings.value(FONT_KEY, FONT_DEFAULT) or "")
    for name, (key, _) in COLOR_KEYS.items():
        out[name] = _hex_to_rgb(str(settings.value(key, "") or ""))
    return out


def chroma_knobs(settings) -> ChromaKnobs:
    def fraction(name: str, default: int) -> float:
        try:
            value = int(settings.value(f"chroma/{name}", default, type=int))
        except (TypeError, ValueError, OverflowError):
            value = default
        return max(0, min(100, value)) / 100

    return ChromaKnobs(fraction("animation", 65), fraction("semantic", 55), fraction("accent", 35),
                       settings.value("chroma/texture", False, type=bool), settings.value("chroma/reduced", False, type=bool))


def remembered_atmosphere(settings) -> AtmosphereOptions:
    try:
        data = json.loads(settings.value("chroma/atmosphere", "{}"))
    except (TypeError, ValueError):
        data = None
    return replace(AtmosphereOptions.from_project(data), glitch_spans=())


def look_from_settings(settings) -> TrackLook:
    """The look a new album starts from: the Editor's remembered mode and knobs. What the Editor never remembers stays at its default."""
    mode = settings.value("chroma/mode")
    return TrackLook(mode=mode if mode in MODES else "standard",
                     fx=FxSettings(adapt_bg=settings.value("wordfx/adapt_bg", True, type=bool), **pliegue_values(settings)),
                     chroma=chroma_knobs(settings), atmosphere=remembered_atmosphere(settings))


# ---------------- the resolver ----------------
def full_frame_options(look: TrackLook, *, chorus: tuple | None = None, glitch_spans: tuple = (), palette: tuple = (),
                       transparent: bool = False, watermark: bool = True,
                       reduced: bool = False) -> ChromaOptions | PliegueOptions | None:
    """Options of the look's full-frame lyric renderer, or None in Standard. `reduced` is the caller's reduced-motion wish."""
    if look.mode == "chroma":
        k = look.chroma
        return ChromaOptions(animation=k.animation, semantic=k.semantic, accent=k.accent, texture=k.texture,
                             reduced=k.reduced or reduced, palette=palette, transparent=transparent, watermark=watermark,
                             colors=look.colors, atmosphere=replace(look.atmosphere, glitch_spans=glitch_spans))
    if look.mode == "pliegue":
        values = {option: getattr(look.fx, name) for name, option in _PLIEGUE.items()}
        values["folds"] = int(values["folds"])
        return PliegueOptions(**values, chorus_lines=chorus, reduced=reduced, palette=palette, transparent=transparent,
                              watermark=watermark)
    return None
