"""Sesión de revisión (sin Qt): la alineación que se está corrigiendo y todo lo que se puede hacer con ella. La UI solo la dibuja.

- Editar tiempos de una línea, palabra o sílaba: se valida primero y solo se aplica si no introduce errores nuevos. Lo editado queda
  `manual_override` y ya no cuenta como «por revisar».
- El desfase global es aparte: nunca toca los tiempos de las unidades.
- Recalcular una sección usa un tramo acotado de las emisiones ya cacheadas (sin reprocesar la canción) y `merge` conserva lo fijado a mano.
"""
import copy
import re
from dataclasses import asdict
from pathlib import Path

from marea.i18n import t
from marea.lab import alignment as A
from marea.lab.align_job import (
    IDENTITY,
    LINK_GAP_MS,
    assign_unit_ids,
    link_secondary_lines,
    needs_review,
    norm_words,
    recompute_line_stats,
    remap_line,
    request_layers,
    review_issues,
)
from marea.lab.alignment import BG_ROLES, ROLES, Alignment, AlignmentError, Line, Unit, Word, line_from_dict
from marea.lab.ttml_out import export_ttml, write_new
from marea.model.lyrics import Lyrics, parse_ttml
from marea.sysutil import unique_path

UNDO_LIMIT = 50
REALIGN_MARGIN_MS = 1500  # cuánto se mira antes y después de la sección al recalcularla
PLACED_MARGIN_MS = 400  # ... y cuánto si la persona ya la colocó a mano (moverla o recortarla es decir dónde está): no debe irse a otra frase


def _units(line: Line):
    """The words, syllables and vowels of a line."""
    return [x for w in line.words for x in (w, *w.syllables, *(v for s in w.syllables for v in s.vowels))]


def _move(line: Line, delta: int):
    for u in (line, *line.pauses, *_units(line)):
        u.start, u.end = u.start + delta, u.end + delta


def _new_id(al: Alignment) -> str:
    have, n = {l.id for l in al.lines}, 0
    while f"manual{n}" in have:
        n += 1
    return f"manual{n}"


def _fresh_copy(al: Alignment, source: Line, delta: int) -> Line:
    """A copy of `source` moved by `delta` as a new, person-made line with its own ids and no tie to the source file."""
    line = copy.deepcopy(source)
    _move(line, delta)
    line.id, line.ref = _new_id(al), {}
    assign_unit_ids(line)
    for u in _units(line):
        u.ref = {}
    line.manual_override, line.role_reviewed, line.source, line.review_state = True, True, "manual", "accepted"
    return line


class Session:
    def __init__(self, alignment: Alignment, original: bytes | None = None):
        self.alignment, self.original = alignment, original
        link_secondary_lines(alignment.lines)  # heals backing lines tied to a main line that is no longer where they sound
        if self._trim_tiny_overlaps(alignment):  # repairs overlaps up to 50 ms from the 23 ms onset correction plus frame rounding
            self.alignment = self._free_edit(alignment)
        self._undo: list[Alignment] = []
        self._redo: list[Alignment] = []

    # ---- consulta ----
    def find(self, uid: str) -> tuple[str, Unit | Line, Line] | None:
        """(tipo, unidad, línea) de un id de línea, palabra o sílaba; None si no existe."""
        for line in self.alignment.lines:
            if line.id == uid:
                return "line", line, line
            for w in line.words:
                if w.id == uid:
                    return "word", w, line
                for s in w.syllables:
                    if s.id == uid:
                        return "syllable", s, line
        return None

    def review_ids(self) -> list[str]:
        return needs_review(self.alignment)

    def review_issues(self) -> dict[str, list[tuple[str, str]]]:
        return review_issues(self.alignment)

    @property
    def text_editable(self) -> bool:
        """Explicit corrections are allowed; the source file is never modified."""
        return True

    def pending_ids(self) -> list[str]:
        return [l.id for l in self.alignment.lines if l.review_state == "pending"]

    def accept(self, line_id: str) -> list[str]:
        found = self.find(line_id)
        if found is None or found[0] != "line":
            return [t("errors.lab.session.selectAccept")]
        self._push()
        found[1].review_state, found[1].role_reviewed = "accepted", True
        found[1].ref["checked"] = True  # the person listened: its timing warnings are answered too
        return []

    def reject(self, *line_ids: str) -> list[str]:
        """Removes one or several lines in one undo step."""
        found = [self.find(i) for i in line_ids]
        if not found or any(f is None or f[0] != "line" for f in found):
            return [t("errors.lab.session.selectReject")]
        self._push()
        for _, line, _ in found:
            self.alignment.source_lyrics.setdefault("rejected", []).append({**line.ref, "line": {**asdict(line), "text": line.text}})
            self.alignment.lines.remove(line)
            for child in self.alignment.lines:
                if child.ref.get("parent") == line.id:
                    child.ref.pop("parent")
                    child.ref["standalone"] = True
                    if "ttml_p_index" in child.ref:
                        child.ref.pop("ttml_p_index")
                        child.ref.pop("bg_index", None)
        self.alignment = A.add_line_pauses(self.alignment)
        return []

    def set_identity(self, line_id: str, role: str, agent: str) -> list[str]:
        found = self.find(line_id)
        if found is None or found[0] != "line" or role not in ROLES:
            return [t("errors.lab.session.selectRole")]
        if agent and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", agent):
            return [t("errors.lab.session.agentOrEmpty")]
        self._push()
        line = found[1]
        line.role, line.agent, line.role_reviewed = role, agent, True
        # Imported x-bg containers retain their structure when their role is corrected.
        line.bg = "bg_index" in line.ref or role in BG_ROLES or (role == "uncertain" and line.bg)
        if not line.bg:
            line.ref.pop("parent", None)
            line.ref.pop("standalone", None)
        link_secondary_lines(self.alignment.lines)
        self.alignment = A.add_line_pauses(self.alignment)
        return []

    def set_text(self, uid: str, text: str) -> list[str]:
        found = self.find(uid)
        text = text.strip()
        if found is None or not text:
            return [t("errors.lab.session.selectUnitText")]
        kind, unit, line = found
        if kind != "line" and any(c.isspace() for c in text):
            return [t("errors.lab.session.editWholeLine")]
        if text == unit.text:
            return []
        if self.original is not None:
            from marea.lab.ttml_out import ensure_editable
            try:
                ensure_editable(self.original, line)
            except AlignmentError as e:
                return e.errors
        self._push()
        if kind == "line":
            # No guessed subdivisions: retain a single approximate interval until explicitly realigned.
            line.words = [Word(text, line.start, line.end, confidence=0.0, approximate=True,
                               source="manual", id=line.id + ".W0")]
        else:
            unit.text, unit.approximate, unit.confidence = text, True, 0.0
            if kind == "word":
                unit.syllables = []
            else:
                word = next(w for w in line.words if any(s is unit for s in w.syllables))
                word.text = "".join(s.text for s in word.syllables)
                unit.vowels = []
        line.ref["text_edited"] = True
        line.ref.pop("checked", None)
        line.approximate, line.confidence = True, 0.0
        return []

    def add_performance(self, text: str, start: int, end: int, role: str = "uncertain", agent: str = "") -> list[str]:
        if not text.strip() or not 0 <= start < end <= self.alignment.duration_ms or role not in ROLES:
            return [t("errors.lab.session.textAndInterval")]
        if agent and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", agent):
            return [t("errors.lab.session.agentInvalid")]
        cand = copy.deepcopy(self.alignment)
        uid = _new_id(cand)
        cand.lines.append(Line(start, end, [Word(text.strip(), start, end, confidence=0.0, approximate=True, id=uid + ".W0")],
                               id=uid, role=role, agent=agent, bg=role in (*BG_ROLES, "uncertain"), approximate=True, source="manual"))
        self._push()
        self.alignment = self._free_edit(cand)
        return []

    # ---- structure: insert, copy, paste, link, repeats ----
    def insert_line(self, text: str, start: int, end: int, tag: str = "lead") -> tuple[list[str], str]:
        """(errors, id) of a new line with a Studio tag."""
        role, agent = IDENTITY[tag]
        uid = _new_id(self.alignment)
        errors = self.add_performance(text, int(start), int(end), role, agent)
        return errors, "" if errors else uid

    def copy_lines(self, ids) -> list[Line]:
        wanted = set(ids)
        return [copy.deepcopy(l) for l in sorted(self.alignment.lines, key=lambda l: (l.start, l.end, l.id)) if l.id in wanted]

    def paste_lines(self, clip: list[Line], at_ms: float) -> tuple[list[str], list[str]]:
        """Puts copies of `clip` so that the first one starts at `at_ms`, keeping their relative timing. (errors, new ids)."""
        if not clip:
            return [t("errors.lab.session.nothingToPaste")], []
        delta = int(at_ms) - min(l.start for l in clip)
        if min(l.start for l in clip) + delta < 0 or max(l.end for l in clip) + delta > self.alignment.duration_ms:
            return [t("errors.lab.session.pasteOutside")], []
        cand = copy.deepcopy(self.alignment)
        renamed, made = {}, []
        for source in sorted(clip, key=lambda l: l.bg):  # main lines first, so their backing voices can point at the copies
            line = _fresh_copy(cand, source, delta)
            if line.bg and source.ref.get("parent") in renamed:
                line.ref["parent"] = renamed[source.ref["parent"]]
            renamed[source.id] = line.id
            cand.lines.append(line)
            made.append(line.id)
        self._push()
        self.alignment = self._free_edit(cand)
        return [], made

    def duplicate(self, ids) -> tuple[list[str], list[str]]:
        clip = self.copy_lines(ids)
        return self.paste_lines(clip, max((l.end for l in clip), default=0))

    def _detach(self, al: Alignment, line: Line) -> list[str]:
        """Cuts an imported line loose from its place in the source file: the old span is dropped on export and written anew."""
        if "ttml_p_index" in line.ref and self.original is not None:
            from marea.lab.ttml_out import ensure_editable
            try:
                ensure_editable(self.original, line)
            except AlignmentError as e:
                return e.errors
            al.source_lyrics.setdefault("rejected", []).append(dict(line.ref))
        line.ref = {k: v for k, v in line.ref.items() if k == "checked"}
        return []

    def set_parent(self, bg_id: str, main_id: str) -> list[str]:
        """Ties a backing voice to a chosen main line."""
        cand = copy.deepcopy(self.alignment)
        by_id = {l.id: l for l in cand.lines}
        bg, main = by_id.get(bg_id), by_id.get(main_id)
        if bg is None or main is None or not bg.bg or main.bg:
            return [t("errors.lab.session.selectBackingAndLead")]
        if max(bg.start, main.start) - min(bg.end, main.end) > LINK_GAP_MS:
            return [t("errors.lab.session.parentTooFar")]
        errors = self._detach(cand, bg)
        if errors:
            return errors
        bg.ref["parent"] = main_id
        self._push()
        self.alignment = self._free_edit(cand)
        return []

    def repeat_matches(self, ids) -> list[list[str]]:
        """Other runs of main lines that sing the same words as the selected ones."""
        mains = sorted((l for l in self.alignment.lines if not l.bg), key=lambda l: (l.start, l.end, l.id))
        wanted = set(ids)
        texts = [norm_words(l.text) for l in mains]
        want = [texts[i] for i, l in enumerate(mains) if l.id in wanted]
        out, i, n = [], 0, len(want)
        while n and i + n <= len(mains):
            run = [l.id for l in mains[i:i + n]]
            if texts[i:i + n] == want and not wanted & set(run):
                out.append(run)
                i += n
            else:
                i += 1
        return out

    def apply_timing(self, src_ids, runs: list[list[str]]) -> list[str]:
        """Gives each run in `runs` the word timing and the backing voices of the selected lines, anchored where the run starts."""
        cand = copy.deepcopy(self.alignment)
        by_id = {l.id: l for l in cand.lines}
        src = sorted((by_id[i] for i in set(src_ids) if i in by_id and not by_id[i].bg), key=lambda l: l.start)
        if not src or not runs:
            return [t("errors.lab.session.nothingToPaste")]

        def children(parent):
            return sorted((l for l in cand.lines if l.bg and l.ref.get("parent") == parent.id), key=lambda l: l.start)

        def retime(target: Line, source: Line, delta: int) -> list[str]:
            if "ttml_p_index" in target.ref and self.original is not None:
                from marea.lab.ttml_out import ensure_editable
                try:
                    ensure_editable(self.original, target)
                except AlignmentError as e:
                    return e.errors
            words = copy.deepcopy(source.words)
            if len(words) == len(target.words):
                for new, old in zip(words, target.words):
                    if new.text != old.text:  # keep the target's own spelling; its syllables cannot be guessed
                        new.text, new.syllables = old.text, []
            moved = Line(source.start, source.end, words)
            _move(moved, delta)
            target.start, target.end, target.words, target.pauses = moved.start, moved.end, moved.words, []
            assign_unit_ids(target)
            for u in _units(target):
                u.ref, u.manual_override, u.approximate, u.confidence = {}, True, False, 1.0
            target.manual_override, target.ref["text_edited"] = True, True
            return []

        for run in runs:
            for source, uid in zip(src, run):
                target = by_id[uid]
                delta = target.start - source.start
                if source.end + delta > cand.duration_ms:
                    return [t("errors.lab.session.pasteOutside")]
                have = children(target)
                errors = retime(target, source, delta)
                for voice in children(source):
                    if voice.end + delta > cand.duration_ms or voice.start + delta < 0:
                        continue
                    twin = next((b for b in have if norm_words(b.text) == norm_words(voice.text)), None)
                    if twin is not None:
                        have.remove(twin)
                        errors += retime(twin, voice, delta)
                    else:
                        line = _fresh_copy(cand, voice, delta)
                        line.ref["parent"] = target.id
                        cand.lines.append(line)
                if errors:
                    return errors
        self._push()
        self.alignment = self._free_edit(cand)
        return []

    def split_performance(self, line_id: str, word_index: int) -> list[str]:
        found = self.find(line_id)
        if found is None or found[0] != "line" or not 0 < word_index < len(found[1].words):
            return [t("errors.lab.session.selectWordToSplit")]
        line = found[1]
        original_ref = dict(line.ref)
        if self.original is not None:
            from marea.lab.ttml_out import ensure_editable
            try:
                ensure_editable(self.original, line)
            except AlignmentError as e:
                return e.errors
        self._push()
        right = copy.deepcopy(line)
        right.id = line.id + ".split"
        while self.find(right.id):
            right.id += ".split"
        right.words, line.words = right.words[word_index:], line.words[:word_index]
        for target in (line, right):
            target.start, target.end = target.words[0].start, target.words[-1].end
        line.ref = {**original_ref, "text_edited": True}
        right.ref = ({"parent": original_ref["parent"]} if right.bg and original_ref.get("parent")
                     else {"standalone": True} if right.bg else {})
        self.alignment.lines.append(right)
        link_secondary_lines(self.alignment.lines)
        return []

    # ---- edición ----
    def _push(self):
        self._undo.append(copy.deepcopy(self.alignment))
        del self._undo[:-UNDO_LIMIT]
        self._redo.clear()  # a new edit ends the redo branch

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(self.alignment)
        self.alignment = self._undo.pop()
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(self.alignment)
        self.alignment = self._redo.pop()
        return True

    def set_times(self, uid: str, start: int, end: int) -> list[str]:
        """Fija inicio/fin (ms) de una línea, palabra o sílaba. Devuelve los errores NUEVOS (lista vacía = aplicado)."""
        found = self.find(uid)
        if found is None:
            return [t("errors.lab.session.unitNotFound", id=repr(uid))]
        if start >= end:
            return [t("errors.lab.session.startBeforeEnd", start=start, end=end)]
        cand = copy.deepcopy(self.alignment)
        kind, unit, line = Session(cand).find(uid)
        unit.start, unit.end = int(start), int(end)
        unit.manual_override, unit.approximate, unit.confidence, unit.source = True, False, 1.0, "manual"
        if kind == "syllable":  # la palabra es lo que cubren sus sílabas, y la línea lo que cubren sus palabras
            word = next(w for w in line.words if any(s is unit for s in w.syllables))
            unit.vowels = [v for v in unit.vowels if unit.start <= v.start and v.end <= unit.end]
            word.start, word.end = min(s.start for s in word.syllables), max(s.end for s in word.syllables)
        if kind in ("syllable", "word"):
            line.start, line.end = min(w.start for w in line.words), max(w.end for w in line.words)
        A.assign_layers(cand.lines)
        cand.lines.sort(key=lambda l: (l.start, l.end, l.id))
        cand = A.add_line_pauses(cand)  # the pauses between lines follow the edit before it is validated
        before = set(A.validate(self.alignment))
        errors = [e for e in A.validate(cand) if e not in before]
        if errors:
            return errors
        self._push()
        self.alignment = A.add_line_pauses(cand)
        return []

    @staticmethod
    def _trim_tiny_overlaps(al: Alignment, tolerance_ms: int = 50) -> bool:
        changed = False
        for line in al.lines:
            prev = None
            for u in line.leaves:
                if prev is not None and 0 < prev.end - u.start <= tolerance_ms and u.start > prev.start:
                    prev.end, changed = u.start, True
                prev = u
        return changed

    def _free_edit(self, cand: Alignment):
        """Studio edits never bounce: the envelopes follow their children, the pauses follow the lines, and the result is applied."""
        for line in cand.lines:
            for w in line.words:
                for s in w.syllables:
                    s.vowels = [v for v in s.vowels if v.end > s.start and v.start < s.end]
                    for v in s.vowels:
                        v.start, v.end = max(v.start, s.start), min(v.end, s.end)
                if w.syllables:
                    w.start, w.end = min(s.start for s in w.syllables), max(s.end for s in w.syllables)
            if line.words:
                line.start, line.end = min(w.start for w in line.words), max(w.end for w in line.words)
        link_secondary_lines(cand.lines)  # a backing line that moved belongs to the main line it now sounds with
        cand.lines.sort(key=lambda l: (l.start, l.end, l.id))
        return A.add_line_pauses(cand)

    def trim(self, line_id: str, start: int, end: int) -> list[str]:
        """Trims a clip to [start, end] (clamped to the song). The edge units follow the edges and whatever no longer fits is squeezed
        in between, so any trim is possible: nothing is refused for crossing a neighbour. One undo step."""
        found = self.find(line_id)
        if found is None or found[0] != "line":
            return [t("errors.lab.session.lineNotFound", id=repr(line_id))]
        start, end = max(0, int(start)), min(self.alignment.duration_ms, int(end))
        if start >= end:
            return [t("errors.lab.session.startBeforeEnd", start=start, end=end)]
        cand = copy.deepcopy(self.alignment)
        line = Session(cand).find(line_id)[1]
        leaves = [u for w in line.words for u in (w.syllables or [w])]
        if not leaves:
            line.start, line.end = start, end
        else:
            first, last = leaves[0], leaves[-1]
            if (line.start, line.end) == (start, end):
                return []
            n = len(leaves)
            mw = max(1, min(10, (end - start) // (2 * n)))  # room every unit can keep, however tight the clip gets
            if start != line.start:
                first.start, first.manual_override, first.source = start, True, "manual"
            if end != line.end:
                last.end, last.manual_override, last.source = end, True, "manual"
            prev = start
            for i, u in enumerate(leaves):
                u.start = min(max(u.start, prev), end - mw * (n - i))
                u.end = min(max(u.end, u.start + mw), end - mw * (n - i - 1))
                prev = u.end
            last.end = end
            for u in (first, last):
                if u.manual_override:
                    u.approximate, u.confidence = False, 1.0
        self._push()
        self.alignment = self._free_edit(cand)
        return []

    def shift(self, line_id: str, delta_ms: int) -> list[str]:
        """Moves a whole line (its words, syllables and vowels) earlier or later in one step; it stops at the song's edges."""
        cand = copy.deepcopy(self.alignment)
        found = Session(cand).find(line_id)
        if found is None or found[0] != "line":
            return [t("errors.lab.session.lineNotFound", id=repr(line_id))]
        line = found[1]
        delta = max(-line.start, min(cand.duration_ms - line.end, int(delta_ms)))
        if not delta:
            return []
        for u in (line, *(x for w in line.words for x in (w, *w.syllables, *(v for s in w.syllables for v in s.vowels)))):
            u.start, u.end = u.start + delta, u.end + delta
        line.manual_override = True
        self._push()
        self.alignment = self._free_edit(cand)
        return []

    def set_offset(self, ms: int):
        """El desfase global es un ajuste aparte: se guarda como manual y no mueve ninguna unidad."""
        self._push()
        self.alignment.global_offset = {"ms": int(ms), "confidence": 1.0, "method": "manual"}

    # ---- recalcular una sección ----
    def realign_request(self, line_id: str, text: str | None = None) -> dict:
        """Parámetros (`lines`, `window`) del comando `align` para recalcular una línea con las emisiones cacheadas."""
        found = self.find(line_id)
        if found is None or found[0] != "line":
            raise ValueError(t("errors.lab.session.lineNotFound", id=repr(line_id)))
        line = found[1]
        if text is not None and self.original is not None and text != line.text:
            raise ValueError(t("errors.lab.session.applyTextFirst"))
        entry = ({"id": line.id, "text": text} if text is not None and text != line.text
                 else {"id": line.id, "words": [[s.text for s in w.syllables] or [w.text] for w in line.words]})
        entry.update({k: v for k, v in request_layers(Alignment(self.alignment.duration_ms, [line]))[0].items()
                      if k not in ("words", "id")})
        if "text" in entry:
            entry.pop("words", None)
        if text is not None and text != line.text:
            entry.pop("fallback", None)
        margin = PLACED_MARGIN_MS if line.manual_override or any(u.manual_override for u in line.leaves) else REALIGN_MARGIN_MS
        a, b = max(0, line.start - margin), min(self.alignment.duration_ms, line.end + margin)
        return {"lines": [entry], "window": [a, b]}

    def apply_realign(self, line_id: str, data: dict, free: bool = False) -> list[str]:
        """Integra el resultado del sidecar para esa línea. Devuelve errores (lista vacía = aplicado).
        `free=True` (el Studio): recalcular es una orden explícita sobre este clip; lo que se fijó al moverlo o recortarlo no lo frena."""
        found = self.find(line_id)
        if found is None or found[0] != "line":
            return [t("errors.lab.session.lineMissing")]
        old = found[1]
        res = next((l for l in data["lines"] if l["id"] == line_id), None)
        if res is None:
            return [t("errors.lab.session.resultMissingLine")]
        new = remap_line(old, res)
        new.ref = {k: v for k, v in new.ref.items() if k != "checked"}
        if self.original is None:
            assign_unit_ids(new)
            recompute_line_stats(new)
        try:
            merged = A.merge(self.alignment, [line_id], [new], free=free)
        except AlignmentError as e:
            return e.errors
        self._push()
        link_secondary_lines(merged.lines)
        self.alignment = A.add_line_pauses(merged)
        return []

    # ---- salida ----
    def preview_lyrics(self) -> Lyrics:
        """Lo que cargaría el reproductor: se exporta y se vuelve a leer con el parser de la app (valida de paso)."""
        return parse_ttml(export_ttml(self.alignment, self.original, allow_pending=True))

    def export(self, folder: str | Path, name: str) -> tuple[Path, Path]:
        """Write a new TTML and adjacent alignment v2 JSON after candidate review."""
        ttml = write_new(self.alignment, folder, name, self.original)
        js = unique_path(ttml.parent, ttml.stem + ".alignment.json")
        A.save(self.alignment, js)
        return ttml, js
