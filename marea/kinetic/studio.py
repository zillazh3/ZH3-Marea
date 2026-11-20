"""Logic of the Oleaje studio without Qt: what the preview plays, the plan it is drawn with, the parameter tween and the assignments.

The preview is the real renderer: a one-line `Lyrics` and a `FxPlan` whose kinetic store holds the params being edited under one id
(`STUDIO_ID`), so editing sliders never touches a saved preset. Nothing in here is imported by the editor or the export.
"""
from dataclasses import dataclass, fields, replace

from marea.kinetic.params import KineticParams
from marea.kinetic.presets import NONE, Preset, Store, save_store
from marea.model.lyrics import Line, Lyrics, Syllable
from marea.wordfx import library, rules as rules_mod, songs
from marea.wordfx.matcher import word_groups
from marea.wordfx.plan import build_plan

STUDIO_ID = "studio"
WORD_MS = 450  # even timing of the Free text words
LINE_START_MS = 1500  # the free line starts here (the simulation begins 1.5 s earlier, at 0)
LEAD_MS, TAIL_MS = 1500, 2500  # a selected line plays from this long before it to this long after (entrances and exits show)
MAX_WORDS, MAX_CHARS = 12, 120
DEFAULT_TEXT = "Marea de luz"


def free_lyrics(text: str) -> tuple[Lyrics, tuple[float, float]]:
    """Free text with even timing -> (one-line lyrics, preview range in ms)."""
    words = (text or "").split()[:MAX_WORDS] or DEFAULT_TEXT.split()
    words = [w[:MAX_CHARS] for w in words]
    syls = [Syllable(w, LINE_START_MS + i * WORD_MS, LINE_START_MS + (i + 1) * WORD_MS, word_end=i < len(words) - 1) for i, w in enumerate(words)]
    line = Line(syls[0].begin, syls[-1].end, syllables=syls)
    return Lyrics([line]), (0.0, float(line.end + TAIL_MS))


def line_lyrics(lyrics: Lyrics, index: int) -> tuple[Lyrics, tuple[float, float]] | None:
    """The song's line `index` alone, with its real timing -> (lyrics, preview range in ms); None if it is not a sung line."""
    if not 0 <= index < len(lyrics.lines) or not lyrics.lines[index].syllables:
        return None
    line = lyrics.lines[index]
    return Lyrics([line], lyrics.source), (max(0.0, line.start - LEAD_MS), float(line.end + TAIL_MS))


def sung_lines(lyrics: Lyrics) -> list[int]:
    return [i for i, ln in enumerate(lyrics.lines) if ln.syllables]


def plan_for(lyrics: Lyrics, params: KineticParams, lib=None, rules=None):
    """The preview's plan: every word of line 0 follows `params`. WordFX stays on (ambient + the library's FX), like in the editor."""
    store = Store([Preset(STUDIO_ID, "Studio", "", params)])
    return build_plan(lyrics, lib or library.load(), track_id="studio", overrides=[songs.Override(line=0, kinetic=STUDIO_ID)],
                      rules=rules or rules_mod.load(), kinetic_store=store, matches={})


class Tween:
    """Smooth change from the params on screen to the ones just chosen (ease in-out). Pure: callers pass the clock. Numbers glide,
    switches (behavior, trails, blur) jump at once. `duration=0` (reduced motion) makes every change instant."""

    def __init__(self, params: KineticParams, duration: float = 0.9):
        self.duration = duration
        self.a = self.b = params
        self.t0 = 0.0

    def to(self, params: KineticParams, now: float, duration: float | None = None):
        self.a, self.b, self.t0 = self.at(now), params, now
        if duration is not None:
            self.duration = duration

    def done(self, now: float) -> bool:
        return self.duration <= 0.0 or now - self.t0 >= self.duration

    def at(self, now: float) -> KineticParams:
        if self.done(now):
            return self.b
        u = (now - self.t0) / self.duration
        e = u * u * (3.0 - 2.0 * u)
        out = {}
        for f in fields(KineticParams):
            x, y = getattr(self.a, f.name), getattr(self.b, f.name)
            numeric = isinstance(x, (int, float)) and isinstance(y, (int, float)) and not isinstance(x, bool)
            out[f.name] = x + (y - x) * e if numeric else y
        return replace(self.b, **out).clamped()


@dataclass(slots=True)
class LineRow:
    index: int
    text: str
    words: list[str]


class AssignModel:
    """Where presets are assigned: WordFX categories (in the presets file) and the open song's lines and words (in its overrides file).
    Every `set_*` saves right away and raises PresetError / SongError when it cannot (nothing is half-written)."""

    def __init__(self, store: Store, track_id: str = "", lyrics: Lyrics | None = None, store_path=None):
        self.store, self.track, self.lyrics, self.store_path = store, track_id, lyrics, store_path
        self.entries: dict[tuple, str] = {}  # ("line", li) | ("word", li, wi) | ("lemma", lemma) -> preset id or "none"
        if track_id:
            for o in songs.load(track_id):
                if o.kinetic and not (o.categories or o.vector or o.disable or o.intensity != 1.0):
                    self.entries[self._key(o)] = o.kinetic

    @staticmethod
    def _key(o: songs.Override) -> tuple:
        return ("lemma", o.lemma) if o.lemma else ("line", o.line) if o.word is None else ("word", o.line, o.word)

    @property
    def has_song(self) -> bool:
        return bool(self.track and self.lyrics is not None)

    def categories(self) -> list[str]:
        return sorted(library.load().categories)

    def category(self, cat: str) -> str | None:
        return self.store.assignments.get(cat)

    def set_category(self, cat: str, pid: str | None):
        """`None` = back to the default, `NONE` = never moves."""
        before = dict(self.store.assignments)
        try:
            self.store.assign(cat, pid)
            save_store(self.store, self.store_path)
        except Exception:
            self.store.assignments = before
            raise

    def lines(self) -> list[LineRow]:
        if self.lyrics is None:
            return []
        return [LineRow(i, ln.text, ["".join(s.text for s in g).strip() for g in word_groups(ln.syllables)])
                for i, ln in enumerate(self.lyrics.lines) if ln.syllables]

    def assigned(self, line: int, word: int | None = None) -> str | None:
        return self.entries.get(("line", line) if word is None else ("word", line, word))

    def set_line(self, line: int, pid: str | None):
        self._set(("line", line), pid)

    def set_word(self, line: int, word: int, pid: str | None):
        self._set(("word", line, word), pid)

    def _set(self, key: tuple, pid: str | None):
        if not self.has_song:
            raise songs.SongError("Open a song first.")
        if pid not in (None, NONE) and self.store.get(pid) is None:
            raise songs.SongError("Unknown preset.")
        new = dict(self.entries)
        if pid is None:
            new.pop(key, None)
        else:
            new[key] = pid
        songs.save_kinetic(self.track, [self._override(k, v) for k, v in new.items()])
        self.entries = new

    @staticmethod
    def _override(key: tuple, pid: str) -> songs.Override:
        if key[0] == "lemma":
            return songs.Override(lemma=key[1], kinetic=pid)
        return songs.Override(line=key[1], word=key[2] if key[0] == "word" else None, kinetic=pid)
