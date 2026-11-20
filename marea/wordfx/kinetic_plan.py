"""Which words move kinetically and with which preset. WordFX decides *what* here; `marea.kinetic` decides *how* each letter moves.

Pure data in, pure data out (picklable), so preview and export read the same assignments.
"""
from dataclasses import replace

from marea.kinetic.presets import SEMANTIC, Preset, Store
from marea.model.lyrics import Lyrics
from marea.wordfx import songs
from marea.wordfx.composer import seed_for
from marea.wordfx.fxtypes import FxWord, KineticWord
from marea.wordfx.matcher import Match

NONE = "none"


def _by_category(fx: FxWord | None, store: Store) -> Preset | None:
    """The preset of the word's first category (they come by priority) that has a concrete one; semantic presets are never a category's."""
    if fx is None:
        return None
    for c in fx.match.categories:
        p = store.preset_for_category(c)
        if p is not None and p.params.behavior != SEMANTIC:
            return p
    return None


def resolve(lyrics: Lyrics, words: dict[tuple[int, int], FxWord], store: Store, overrides: list[songs.Override],
            matches: dict[tuple[int, int], Match], *, track: str, line_keys: list[str], intensity: float = 1.0,
            mult: dict[tuple[int, int], float] | None = None, on_start: bool = False) -> dict[tuple[int, int], KineticWord]:
    """(line, word) -> KineticWord. Precedence: word override > line override > lemma override > the preset assigned to the word's
    category (FX words only) > nothing. An explicit "none" switches a word off. A `semantic` preset means "by category" for each word."""
    mult = mult or {}
    explicit = songs.kinetic_map(overrides, lyrics, matches)
    chosen: dict[tuple[int, int], Preset] = {}
    for key, pid in explicit.items():
        if pid == NONE:
            continue
        p = store.get(pid)
        if p is None:
            continue  # an id that no longer exists (deleted preset): the word falls back to nothing, never to a crash
        chosen[key] = _by_category(words.get(key), store) if p.params.behavior == SEMANTIC else p
    for key, fx in words.items():
        if key not in explicit and (p := _by_category(fx, store)) is not None:
            chosen[key] = p
    out = {}
    for key, p in chosen.items():
        if p is None or key[0] >= len(line_keys):
            continue
        params = replace(p.params, intensity=p.params.intensity * max(0.0, min(1.5, intensity)) * mult.get(key, 1.0)).clamped()
        if params.intensity > 0.0:
            out[key] = KineticWord(params, p.id, seed_for(track, line_keys[key[0]], 0), on_start)
    return out
