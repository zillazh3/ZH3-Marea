"""De un Alignment (Modo A: `from_ttml`) o un borrador (Modo B: `asr`/texto) a la petición `align` del sidecar y de vuelta."""
import copy
import re
from dataclasses import asdict

from marea.lab.alignment import Alignment, Line, add_line_pauses, assign_layers, estimate_offset, line_from_dict

MIN_OFFSET_CONFIDENCE = 0.7  # ponytail: provisional; por debajo no se aplica ningún desfase global (se pide calibración manual)
REVIEW_BELOW = 0.1  # ponytail: calibrado con 7 canciones de JamendoLyrics (2131 palabras): marca ~42 % y cubre ~90 % de las palabras con error > 500 ms
ROLE_REVIEW_BELOW = 0.6  # capas con rol incierto o poca certeza acústica pasan a revisión humana

# Line tags are English on purpose; the Studio's "?" help explains them in the UI language.
TAGS = ("lead", "backing", "feat", "harmony")
_TAG_RE = re.compile(r"^\((lead|backing|feat|harmony)\)\s*(.+)$", re.I)
_TAG_META = {
    "lead": {"role": "lead", "agent": "v1", "bg": False},
    "backing": {"role": "backing", "bg": True},
    "harmony": {"role": "harmony", "bg": True},
    "feat": {"role": "duet", "agent": "v2", "bg": False},  # v2 is what standard mode draws on the right
}
IDENTITY = {tag: (meta["role"], meta.get("agent", "v1")) for tag, meta in _TAG_META.items()}
_INLINE_TRAIL = re.compile(r"^(.*[^\s(])\s*\(([^()]+)\)[.,!?]*$")
_INLINE_LEAD = re.compile(r"^\(([^()]+)\)[.,!?]*\s*([^\s(].*)$")


def norm_words(text: str) -> list[str]:
    """Words for comparing lyrics: no case, no punctuation."""
    return re.findall(r"\w+", text.casefold())


def request_lines(al: Alignment) -> list[dict]:
    """Líneas principales con texto, en el formato clásico del sidecar: [{"id", "words": [[sílabas]]}]."""
    return [{"id": l.id, "words": [[s.text for s in w.syllables] or [w.text] for w in l.words]}
            for l in al.lines if not l.bg and l.words]


def request_layers(al: Alignment) -> list[dict]:
    """Todas las capas vocales (principal, duetos, coros, armonías, ad-libs…) con sus pistas de ventana para alineación independiente."""
    out = []
    for l in al.lines:
        if not l.words:
            continue
        d = {
            "id": l.id,
            "words": [[s.text for s in w.syllables] or [w.text] for w in l.words],
            "agent": l.agent,
            "bg": l.bg,
            "role": l.role,
            "layer": l.layer,
            "hint": [l.start, l.end],
            "source_stem": l.source_stem,
            "review_state": l.review_state,
            "role_confidence": l.role_confidence,
            "fallback": asdict(l),
        }
        if l.ref.get("parent"):
            d["parent"] = l.ref["parent"]
        if not any(w.syllables for w in l.words) and any(" " in w.text for w in l.words):
            d.pop("words")
            d["text"] = l.text
        out.append(d)
    return out


def remap_line(old: Line, res: dict) -> Line:
    """La línea alineada `res` (dict del sidecar) con la identidad de `old`: id, agente, rol, capa, referencia al TTML y los ids/referencias de
    cada palabra y sílaba (el sidecar no los conoce). Si el número de sílabas cambió, las sílabas nuevas quedan sin referencia."""
    new = line_from_dict({
        **res,
        "id": old.id,
        "agent": res.get("agent", old.agent),
        "bg": res.get("bg", old.bg),
        "role": res.get("role", old.role),
        "role_confidence": res.get("role_confidence", old.role_confidence),
        "layer": res.get("layer", old.layer),
        "ref": old.ref,
        "source": "ctc",
        "source_stem": res.get("source_stem") or old.source_stem,
        "review_state": old.review_state,
        "role_reviewed": old.role_reviewed,
    })
    old_s, new_s = [s for w in old.words for s in w.syllables], [s for w in new.words for s in w.syllables]
    if old_s and len(old_s) == len(new_s):
        for o, n in zip(old_s, new_s):
            n.id, n.ref = o.id, o.ref
    for o, n in zip(old.words, new.words):
        n.id = o.id
    ws = [w.confidence for w in new.words]
    new.confidence, new.approximate = (sum(ws) / len(ws) if ws else 0.0), any(w.approximate for w in new.words)
    return new


def tag_of(entry: dict) -> str:
    """The tag a line is written with ("" for a plain lead or an unclassified line): adlib folds into backing, duet into feat."""
    role = entry.get("role", "") or ("backing" if entry.get("bg") else "lead")
    if role == "uncertain":
        return "backing" if entry.get("bg") else ""  # a doubtful backing voice must not read as lead
    if role == "lead":
        return "" if entry.get("agent", "v1") in ("", "v1") else "feat"
    return {"backing": "backing", "adlib": "backing", "harmony": "harmony", "duet": "feat"}[role]


def format_draft_line(entry: dict) -> str:
    """Formatea una línea de `asr` para el cuadro de borrador sin mezclar coros en la letra principal."""
    text = str(entry.get("text", "")).strip()
    tag = tag_of(entry)
    return f"({tag}) {text}" if tag else text


def split_inline_backing(lines: list[dict]) -> list[dict]:
    """A transcribed "main text (yeah)" is two voices: the part in parentheses becomes its own backing entry, with the time
    shared out by length. Only for the transcription draft; typed parentheses stay as the person wrote them."""
    out = []
    for entry in lines:
        text = str(entry.get("text", "")).strip()
        trail, lead = _INLINE_TRAIL.match(text), _INLINE_LEAD.match(text)
        if tag_of(entry) or not (trail or lead):
            out.append(entry)
            continue
        main, back = (trail[1], trail[2]) if trail else (lead[2], lead[1])
        parts = [{**entry, "text": main.strip()},
                 {**entry, "text": back.strip(), "role": "backing", "bg": True, "role_confidence": 0.5}]
        if lead and not trail:
            parts.reverse()
        if "start" in entry and "end" in entry:
            a, b = entry["start"], entry["end"]
            mid = a + round((b - a) * len(parts[0]["text"]) / (len(parts[0]["text"]) + len(parts[1]["text"])))
            parts[0]["end"], parts[1]["start"] = mid, mid
        out.extend(parts)
    return out


def _parse_tag(raw: str) -> tuple[str, dict]:
    m = _TAG_RE.match(raw.strip())
    if not m or not m.group(2).strip():
        return raw.strip(), {}
    return m.group(2).strip(), dict(_TAG_META[m.group(1).lower()])


def text_request_lines(texts: list[str], draft: list[dict] | None = None) -> list[dict]:
    """Modo B: el texto (ya corregido) línea por línea; reconoce las etiquetas `(lead)`, `(backing)`, `(feat)` y `(harmony)`
    para mantener cada capa vocal independiente sin alterar el formato simple `[{"id", "text"}]` de líneas principales."""
    pool = list(draft or [])
    used: set[int] = set()
    out = []
    for i, raw in enumerate(texts):
        if not raw.strip():
            continue
        text, meta = _parse_tag(raw)
        if not text:
            continue
        entry = {"id": f"L{i}", "text": text, **meta}
        want = tag_of(meta)

        def fits(d):  # a draft only matches the same tag; dropping a tag is a decision, not a typo
            return tag_of(d) == want

        match = next((k for k, d in enumerate(pool) if k not in used and str(d.get("text", "")).strip() == text and fits(d)), None)
        # Keep identity when a user corrects a draft in place; reordered exact matches take precedence.
        if match is None and i < len(pool) and i not in used and len(texts) == len(pool) and fits(pool[i]):
            match = i
        if match is not None:
            d = pool[match]
            used.add(match)
            entry.update({key: d[key] for key in ("role", "agent", "bg", "source_stem", "review_state", "role_confidence", "layer") if key in d})
            entry.update(meta)
            if not meta and entry.get("role") == "uncertain" and not entry.get("bg") and d.get("review_state") != "pending":
                entry.update(_TAG_META["lead"], role_confidence=1.0)  # the person read the draft and left the line plain: it is lead
            if "start" in d and "end" in d:
                entry["hint"] = [int(d["start"]), int(d["end"])]
        out.append(entry)
    return out


LINK_GAP_MS = 3000  # a backing line may trail or lead its main line by this much and still belong to it


def link_secondary_lines(lines: list[Line]) -> list[Line]:
    """Enlaza voces secundarias (`bg=True`) sin TTML de origen a la línea principal con la que suenan (mayor solape, o la más cercana dentro
    de `LINK_GAP_MS`), o las marca `standalone=True`. Un enlace que ya no coincide en el tiempo (la voz se movió, se recalculó o se
    renumeró) se rehace: el TTML ensancha el párrafo principal hasta cubrir a sus voces de fondo, y un enlace lejano lo estiraría."""
    mains = [l for l in lines if not l.bg and l.id]
    by_id = {l.id: l for l in mains}

    def gap(a: Line, b: Line) -> int:  # negative = they overlap
        return max(a.start, b.start) - min(a.end, b.end)

    for line in lines:
        if not line.bg:
            continue
        if line.ref.get("standalone") or "ttml_p_index" in line.ref:
            continue
        current = by_id.get(line.ref.get("parent", ""))
        if current is not None and gap(line, current) <= LINK_GAP_MS:
            continue
        # an echo repeats words of its main line: among the lines it sounds with, the one holding more of them wins, then the same text
        words = norm_words(line.text)

        def score(m):
            have = set(norm_words(m.text))
            shared = sum(w in have for w in words) / len(words) if words else 0.0
            return gap(line, m) > LINK_GAP_MS, -shared, norm_words(m.text) != words, gap(line, m)

        best = min(mains, key=score, default=None)
        line.ref = {k: v for k, v in line.ref.items() if k not in ("parent", "standalone")}
        if best is not None and gap(line, best) <= LINK_GAP_MS:
            line.ref["parent"] = best.id
        else:
            line.ref["standalone"] = True
    assign_layers(lines)
    return lines


def assign_unit_ids(line: Line) -> None:
    """Assign hierarchical word and syllable IDs within a line."""
    for n, w in enumerate(line.words):
        w.id = f"{line.id}.W{n}"
        for k, s in enumerate(w.syllables):
            s.id = f"{w.id}.S{k}"


def recompute_line_stats(line: Line) -> None:
    """Update line confidence and approximate flag from its words."""
    ws = [w.confidence for w in line.words]
    line.confidence = sum(ws) / len(ws) if ws else 0.0
    line.approximate = any(w.approximate for w in line.words)


def from_text_result(data: dict, kind: str = "text") -> Alignment:
    """Modo B: Alignment nuevo a partir del resultado del sidecar (sin TTML de origen: enlaza capas secundarias independientes)."""
    lines = []
    for r in data["lines"]:
        ref = {}
        if r.get("parent"):
            ref["parent"] = r["parent"]
        if r.get("standalone"):
            ref["standalone"] = True
        clean = {k: v for k, v in r.items() if k not in ("parent", "standalone")}
        line = line_from_dict({**clean, "ref": ref, "source": "ctc"})
        assign_unit_ids(line)
        recompute_line_stats(line)
        lines.append(line)
    link_secondary_lines(lines)
    al = Alignment(data["duration_ms"], lines, data["language"], data["audio_sha256"], {"kind": kind},
                   {"aligner": data["model"], "device": data["device"]["device"], "source": data.get("source", "mix"),
                    "separate": data.get("separate", ""), "karaoke": data.get("karaoke", ""), "stems": data.get("stems", {})})
    return add_line_pauses(al)


def apply_result(al: Alignment, data: dict) -> Alignment:
    """Devuelve una copia con todas las capas alineadas independientemente. Conserva ids, agente, rol y referencias al TTML; recalcula
    pausas entre líneas por capa y el desfase global sobre las líneas principales. Si una voz de fondo no vino en `data` (p. ej. un
    sidecar simulado de solo voz principal), cae al desplazamiento por desfase global y queda marcada `approximate` para revisión."""
    out, by_id, pairs = copy.deepcopy(al), {l["id"]: l for l in data["lines"]}, []
    for i, old in enumerate(out.lines):
        res = by_id.get(old.id)
        if res is None:
            continue
        new = remap_line(old, res)
        if not old.bg:
            pairs.append((old.start, new.start))
        out.lines[i] = new
    est = estimate_offset(pairs)
    if est["confidence"] < MIN_OFFSET_CONFIDENCE:
        est = {**est, "ms": 0, "method": "median_delta_rejected"}
    out.global_offset = est
    for line in out.lines:
        if line.bg and line.id not in by_id:  # voz de fondo sin alinear: solo el desfase global, y a revisión
            for u in (line, *line.words, *(s for w in line.words for s in w.syllables)):
                u.start, u.end = u.start + est["ms"], u.end + est["ms"]
                u.confidence, u.approximate = 0.0, True
    assign_layers(out.lines)
    out.language, out.audio_sha256, out.duration_ms = data["language"], data["audio_sha256"], data["duration_ms"]
    out.pipeline = {"aligner": data["model"], "device": data["device"]["device"], "source": data.get("source", "mix"),
                    "separate": data.get("separate", ""), "karaoke": data.get("karaoke", ""), "stems": data.get("stems", {})}
    return add_line_pauses(out)


BLOCKING = ("pending", "zero_len")  # the rest are things to look at; these stop the export


def _flags(al: Alignment, below: float):
    """(line id, flagged id, kind) for everything a person should look at."""
    for line in al.lines:
        own = line.id or f"line:{line.text[:16]}"
        plain_lead = line.role == "lead" and line.agent in ("", "v1")  # nothing to classify: with stems every lead starts at 0.0
        if line.review_state == "pending":
            yield line.id, own, "pending"
        elif (not line.role_reviewed and not line.manual_override and not plain_lead
              and (line.role == "uncertain" or line.role_confidence < ROLE_REVIEW_BELOW)):
            yield line.id, own, "role"
        checked = line.ref.get("checked")
        for w in line.words:
            for u in (w.syllables or [w]):
                uid = u.id or f"{line.id}:{u.text}"
                if u.manual_override or checked:  # lo fijó o lo revisó una persona
                    continue
                if u.end <= u.start:
                    yield line.id, uid, "zero_len"
                elif u.approximate:
                    yield line.id, uid, "approx"
                elif u.confidence < below:
                    yield line.id, uid, "low_conf"


def needs_review(al: Alignment, below: float = REVIEW_BELOW) -> list[str]:
    """ids de líneas (si su clasificación de capa es incierta) y palabras/sílabas (confianza baja, tiempo aproximado o largo cero) a revisar."""
    return [uid for _, uid, _ in _flags(al, below)]


def review_issues(al: Alignment, below: float = REVIEW_BELOW) -> dict[str, list[tuple[str, str]]]:
    """{line id: [(kind, "block" | "warn")]} with the reasons, blocking ones first; lines with nothing to say are absent."""
    kinds: dict[str, dict] = {}
    for line_id, _, kind in _flags(al, below):
        kinds.setdefault(line_id, {})[kind] = None
    mains = [l for l in al.lines if not l.bg]
    for region in al.source_lyrics.get("overlaps") or []:
        a, b = region["start"], region["end"]
        best = max(mains, key=lambda l: min(l.end, b) - max(l.start, a), default=None)
        if best is None or min(best.end, b) <= max(best.start, a) or best.ref.get("checked"):
            continue
        if not any(l.bg and l.start < b and a < l.end for l in al.lines):  # two voices heard, no lyric for the second
            kinds.setdefault(best.id, {})["overlap"] = None
    return {line_id: sorted(((k, "block" if k in BLOCKING else "warn") for k in found), key=lambda i: i[1] != "block")
            for line_id, found in kinds.items()}


def verse_labels(lines: list[Line]) -> dict[str, str]:
    """Main lines are numbered in time order; a backing voice takes its main line's number plus a letter ("3a"); "–" if on its own."""
    ordered = sorted(lines, key=lambda l: (l.start, l.end, l.id))
    out = {l.id: str(n) for n, l in enumerate((l for l in ordered if not l.bg), 1)}
    count: dict[str, int] = {}
    for line in ordered:
        if not line.bg:
            continue
        parent = out.get(line.ref.get("parent", ""))
        if parent is None:
            out[line.id] = "–"
        else:
            count[parent] = count.get(parent, 0) + 1
            out[line.id] = parent + chr(96 + min(count[parent], 26))
    return out
