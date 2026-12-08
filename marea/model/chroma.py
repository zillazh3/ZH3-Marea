"""Project colors and the shared preview/export settings snapshot."""
from dataclasses import dataclass, field, fields

RGB = tuple[int, int, int]
IDENTITY_BLUE = (22, 72, 216)
WHITE = (255, 255, 255)
ALBUM_FALLBACK = (255, 185, 143)

MOODS = ("stellar", "love", "fire", "rain", "void", "memory", "freedom", "euphoria")
FX_IDS = ("sparkles", "shooting", "embers", "hearts", "rain", "bokeh", "aurora", "orbits", "wind", "dust", "pulse")
GLITCH_MODES = ("off", "auto", "custom")
MAX_SPANS = 200
SONG_END_S = 36_000.0


@dataclass(frozen=True)
class ChromaColors:
    background: RGB = IDENTITY_BLUE
    lyrics: RGB = WHITE
    accent: RGB | None = None
    invert: bool = True

    @classmethod
    def from_project(cls, data) -> "ChromaColors":
        if not isinstance(data, dict):
            return cls()

        def color(key, default):
            value = data.get(key)
            if (isinstance(value, (list, tuple)) and len(value) == 3
                    and all(type(component) is int and 0 <= component <= 255 for component in value)):
                return tuple(value)
            return default

        return cls(
            background=color("background", IDENTITY_BLUE),
            lyrics=color("lyrics", WHITE),
            accent=color("accent", None),
            invert=data.get("invert") is not False,
        )


def _rgb(value):
    ok = (isinstance(value, (list, tuple)) and len(value) == 3 and all(type(c) is int and 0 <= c <= 255 for c in value))
    return tuple(value) if ok else None


def _number(value, default, lo, hi):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return default
    return max(lo, min(hi, value))


def clean_spans(value) -> tuple[tuple[float, float, float], ...]:
    """Sorted, valid (start, end, amount) glitch spans; bad entries are dropped, overlaps are kept as they are."""
    out = []
    for item in value if isinstance(value, (list, tuple)) else ():
        if not (isinstance(item, (list, tuple)) and len(item) == 3):
            continue
        start, end, amount = (_number(x, None, 0.0, SONG_END_S if i < 2 else 1.0) for i, x in enumerate(item))
        if None in (start, end, amount) or end < start + 0.1:
            continue
        out.append((float(start), float(end), float(amount)))
    return tuple(sorted(out)[:MAX_SPANS])


@dataclass(frozen=True)
class AtmosphereOptions:
    """Chroma-only background atmosphere: semantic sky, glitch on the lyrics and a VHS look. Everything is off by default."""
    enabled: bool = False
    mood: str = "auto"  # "auto" = detected from the lyrics, else one of MOODS
    seed: int = 0  # 0 = derived from the lyrics, so every song gets its own sky
    density: float = 0.5
    intensity: float = 0.6
    links: bool = True
    star_color: RGB | None = None  # None = the phrase's ink
    fx_color: RGB | None = None  # None = the mood's tint
    fx: tuple[str, ...] | None = None  # None = the mood's own effects
    glitch: str = "off"
    glitch_spans: tuple[tuple[float, float, float], ...] = ()  # (start s, end s, amount) edited by hand, used by "custom"
    glitch_amount: float = 0.5  # amount of the detected ("auto") spans
    echo: bool = True  # backing vocals as a giant faint echo behind the lead, instead of a lane below
    echo_amount: float = 0.6
    vhs: bool = False
    vhs_amount: float = 0.5

    @classmethod
    def from_project(cls, data) -> "AtmosphereOptions":
        if not isinstance(data, dict):
            return cls()
        d = cls()
        fx = data.get("fx")
        seed = data.get("seed")
        amount = _number(data.get("glitch_amount"), d.glitch_amount, 0.0, 1.0)
        glitch = data.get("glitch")
        spans = clean_spans(data.get("glitch_spans"))
        if glitch in ("manual", "song"):  # legacy modes: from a start second on / the whole song
            start = 0.0 if glitch == "song" else _number(data.get("glitch_start_s"), 0.0, 0.0, SONG_END_S)
            glitch, spans = "custom", ((start, SONG_END_S, amount),)
        elif glitch not in GLITCH_MODES:
            glitch = d.glitch
        return cls(
            enabled=data.get("enabled") is True,
            mood=data.get("mood") if data.get("mood") in ("auto", *MOODS) else d.mood,
            seed=seed if type(seed) is int and 0 <= seed <= 999_999 else d.seed,
            density=_number(data.get("density"), d.density, 0.0, 1.0),
            intensity=_number(data.get("intensity"), d.intensity, 0.0, 1.0),
            links=data.get("links") is not False,
            star_color=_rgb(data.get("star_color")),
            fx_color=_rgb(data.get("fx_color")),
            fx=tuple(f for f in FX_IDS if f in fx) if isinstance(fx, (list, tuple)) else None,
            glitch=glitch,
            glitch_spans=spans,
            glitch_amount=amount,
            echo=data.get("echo") is not False,
            echo_amount=_number(data.get("echo_amount"), d.echo_amount, 0.0, 1.0),
            vhs=data.get("vhs") is True,
            vhs_amount=_number(data.get("vhs_amount"), d.vhs_amount, 0.0, 1.0),
        )

    def to_dict(self) -> dict:
        out = {f.name: (list(v) if isinstance(v := getattr(self, f.name), tuple) else v) for f in fields(self)}
        out["glitch_spans"] = [list(span) for span in self.glitch_spans]
        return out


@dataclass(frozen=True)
class ChromaOptions:
    animation: float = 0.65
    semantic: float = 0.55
    accent: float = 0.35
    texture: bool = False
    reduced: bool = False
    palette: tuple[RGB, ...] = ()
    transparent: bool = False
    watermark: bool = True
    colors: ChromaColors = field(default_factory=ChromaColors)
    atmosphere: AtmosphereOptions = field(default_factory=AtmosphereOptions)
