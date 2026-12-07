"""Building a song's effects plan, shared by the Editor (which caches the base between slider moves) and the Album. No Qt."""
from marea.wordfx import library, plan, rules, songs
from marea.wordfx.matcher import match_lyrics
from marea.wordfx.profile import classify


def load_base(lyrics, track_id: str = "", stats=None) -> tuple:
    """(library, rules, raw matches, mood profile): everything about a song that does not depend on the sliders."""
    key = plan.track_key(lyrics, track_id)
    lib, rls = library.load(), rules.load()
    matches = match_lyrics(lyrics, lib, rules=rls)
    return lib, rls, matches, songs.load_profile(key) or classify(lyrics, lib, stats, track_id=key, rules=rls)


def make_plan(lyrics, base: tuple, *, for_chroma: bool, intensity: float = 1.0, adapt_bg: bool = True, kinetic_store=None,
              on_start: bool = False, **inputs) -> plan.FxPlan:
    """`for_chroma`: the full-frame renderers take the plan at full strength, uncorrected for a background, with Oleaje always on.
    `inputs`: track_id, palette, analysis, audio_stats, audio_offset_ms (see `plan.build_plan`)."""
    lib, rls, matches, profile = base
    if for_chroma:
        intensity, adapt_bg, on_start = 1.0, False, True
    return plan.build_plan(lyrics, lib, intensity=intensity, adapt_bg=adapt_bg, rules=rls, matches=matches, profile=profile,
                           kinetic_store=kinetic_store, kinetic_on_start=on_start, **inputs)
