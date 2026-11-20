"""Kinetic presets: the 8 built-ins (read-only) and the user store (save, rename, duplicate, delete, import/export).

One JSON schema serves the store file and the export files: `{"schema": "marea.kinetic", "schemaVersion": 1, "presets": [...],
"assignments": {category: preset id}}`. An exported preset is just a store with one preset and no assignments.
"""
import json
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from marea.kinetic.params import KineticParams

SCHEMA = "marea.kinetic"
VERSION = 1
MAX_BYTES = 256 * 1024
MAX_PRESETS = 200
SEMANTIC = "semantic"  # behavior of a preset that means "each word follows its WordFX category"
NONE = "none"  # an assignment meaning "this category never moves" (as opposed to no assignment: the default preset)


class PresetError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Preset:
    id: str
    name: str
    description: str
    params: KineticParams
    builtin: bool = False

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "description": self.description, "params": self.params.to_dict()}


def _b(pid, name, desc, behavior, **p) -> Preset:
    return Preset(pid, name, desc, KineticParams(behavior=behavior, **p).clamped(), True)


BUILTIN: tuple[Preset, ...] = (
    _b("weightless-dream", "Weightless Dream", "Slow, ethereal drift", "float", speed=0.55, intensity=0.9, gravity=0.1, elasticity=0.3,
       damping=0.7, spacing=0.06, size=150, response=0.3, drift=1.05, trails=True),
    _b("shattered-memories", "Shattered Memories", "Letters break apart and rebuild", "fragment", intensity=1.0, elasticity=0.5, damping=0.45,
       spacing=0.02, size=110, response=0.9, dispersion=1.1, trails=True, blur=True),
    _b("heartbeat", "Heartbeat", "Elastic impulses on every word", "elastic", intensity=1.15, elasticity=0.82, damping=0.2, spacing=0.03,
       size=130, response=1.25),
    _b("falling-apart", "Falling Apart", "Every letter falls on its own", "gravity", intensity=0.9, gravity=0.6, elasticity=0.55, damping=0.4,
       bounce=0.42, friction=0.3, cycle=3.5, size=120, spacing=0.02, response=0.6, blur=True),
    _b("liquid-motion", "Liquid Motion", "Continuous fluid deformation", "wave", intensity=1.0, amp=0.45, freq=0.55, phase=0.42,
       elasticity=0.6, damping=0.5, spacing=0.0, size=150, response=0.55, trails=True),
    _b("bass-drop", "Bass Drop", "Dry, hard hits", "impact", intensity=1.0, gravity=0.6, elasticity=0.6, damping=0.35, spacing=0.02, size=110,
       response=1.0, imp_strength=1.0, recovery=0.5, blur=True),
    _b("shape-shift", "Shape Shift", "Compositions that transform", "morph", intensity=0.8, elasticity=0.45, damping=0.55, spacing=0.05,
       size=130, response=0.6, morph_hold=2.0, blur=True),
    _b("lyric-semantics", "Lyric Semantics", "Each word moves by what it means", SEMANTIC, intensity=0.9, gravity=0.55, elasticity=0.55,
       damping=0.4, bounce=0.4, friction=0.3, cycle=2.6, dispersion=0.8, drift=0.8, size=100, spacing=0.02, response=0.8, blur=True),
)
_BUILTIN_BY_ID = {p.id: p for p in BUILTIN}

# WordFX category -> built-in preset. Used until the user assigns something else in Oleaje.
DEFAULT_ASSIGNMENTS = {
    "broken": "shattered-memories", "water": "liquid-motion", "dream": "weightless-dream", "air": "weightless-dream",
    "cloud": "weightless-dream", "love": "heartbeat", "anger": "bass-drop", "scream": "bass-drop", "sadness": "falling-apart",
    "loss": "falling-apart", "time": "shape-shift",
}


def _migrate_0(raw: dict) -> dict:
    """v0 had no schemaVersion and no ids: `{"presets": [{"name": ..., "params": {...}}]}`."""
    raw["presets"] = [{**p, "id": p.get("id") or _new_id()} for p in raw.get("presets", []) if isinstance(p, dict)]
    raw["schema"], raw["schemaVersion"] = SCHEMA, 1
    return raw


MIGRATIONS: dict[int, Callable[[dict], dict]] = {0: _migrate_0}


def migrate(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise PresetError("The file must be a JSON object.")
    v = raw.get("schemaVersion", 0)
    if not isinstance(v, int) or v < 0:
        raise PresetError("Invalid schemaVersion.")
    if v > VERSION:
        raise PresetError(f"This file needs a newer Marea (schemaVersion {v}).")
    while v < VERSION:
        raw = MIGRATIONS[v](raw)
        v = raw["schemaVersion"]
    if raw.get("schema") != SCHEMA:
        raise PresetError("Not a Marea kinetic preset file.")
    return raw


def _new_id() -> str:
    return "u-" + uuid.uuid4().hex[:8]


def _parse_preset(d) -> Preset:
    if not isinstance(d, dict) or not isinstance(d.get("params"), dict):
        raise PresetError("A preset needs a `params` object.")
    name = str(d.get("name", "")).strip()[:80]
    if not name:
        raise PresetError("A preset needs a name.")
    pid = d.get("id") if isinstance(d.get("id"), str) and d["id"] else _new_id()
    return Preset(pid, name, str(d.get("description", ""))[:200], KineticParams.from_dict(d["params"]))


def get_builtin(pid: str) -> Preset | None:
    return _BUILTIN_BY_ID.get(pid)


class Store:
    """User presets plus the category assignments. Built-ins are never stored here."""

    def __init__(self, presets: list[Preset] | None = None, assignments: dict[str, str] | None = None):
        self.presets: dict[str, Preset] = {p.id: p for p in presets or []}
        self.assignments: dict[str, str] = dict(assignments or {})

    def get(self, pid: str) -> Preset | None:
        return _BUILTIN_BY_ID.get(pid) or self.presets.get(pid)

    def all(self) -> list[Preset]:
        return [*BUILTIN, *self.presets.values()]

    def preset_for_category(self, category: str) -> Preset | None:
        if self.assignments.get(category) == NONE:
            return None
        for pid in (self.assignments.get(category), DEFAULT_ASSIGNMENTS.get(category)):  # a dangling assignment falls back to the default
            if pid and (p := self.get(pid)) is not None:
                return p
        return None

    def _room(self):
        if len(self.presets) >= MAX_PRESETS:
            raise PresetError("Too many presets.")

    def add(self, name: str, params: KineticParams, description: str = "") -> Preset:
        self._room()
        p = Preset(_new_id(), (name.strip() or "Preset")[:80], description[:200], params.clamped())
        self.presets[p.id] = p
        return p

    def duplicate(self, pid: str) -> Preset:
        src = self.get(pid)
        if src is None:
            raise PresetError("Unknown preset.")
        return self.add(f"{src.name} copy", src.params, src.description)

    def rename(self, pid: str, name: str) -> None:
        if pid not in self.presets:
            raise PresetError("Built-in presets are read-only.")
        self.presets[pid] = replace(self.presets[pid], name=name.strip()[:80] or self.presets[pid].name)

    def update(self, pid: str, params: KineticParams) -> None:
        if pid not in self.presets:
            raise PresetError("Built-in presets are read-only.")
        self.presets[pid] = replace(self.presets[pid], params=params.clamped())

    def delete(self, pid: str) -> None:
        if pid not in self.presets:
            raise PresetError("Built-in presets are read-only.")
        del self.presets[pid]
        self.assignments = {c: p for c, p in self.assignments.items() if p != pid}

    def assign(self, category: str, pid: str | None) -> None:
        if pid is None:
            self.assignments.pop(category, None)
        elif pid != NONE and self.get(pid) is None:
            raise PresetError("Unknown preset.")
        else:
            self.assignments[category] = pid

    def to_dict(self, ids: list[str] | None = None, with_assignments: bool = True) -> dict:
        sel = self.presets.values() if ids is None else [self.presets[i] if i in self.presets else _BUILTIN_BY_ID[i] for i in ids]
        out = {"schema": SCHEMA, "schemaVersion": VERSION, "presets": [p.to_dict() for p in sel]}
        if with_assignments:
            out["assignments"] = dict(self.assignments)
        return out

    @staticmethod
    def from_dict(raw: dict) -> "Store":
        raw = migrate(raw)
        items = raw.get("presets", [])
        if not isinstance(items, list):
            raise PresetError("`presets` must be a list.")
        store = Store([_parse_preset(d) for d in items[:MAX_PRESETS]])
        asg = raw.get("assignments", {})
        if isinstance(asg, dict):
            store.assignments = {str(c): p for c, p in asg.items() if isinstance(p, str) and (p == NONE or store.get(p))}
        return store

    def import_file(self, path: Path) -> list[Preset]:
        """Add the presets of an exported file under fresh ids. Raises PresetError (nothing is added) on a bad file."""
        incoming = Store.from_dict(_read_json(path)).presets.values()
        added = []
        for p in incoming:
            self._room()
            q = replace(p, id=_new_id())
            self.presets[q.id] = q
            added.append(q)
        return added

    def export_file(self, path: Path, pid: str) -> None:
        _write_json(path, self.to_dict([pid], with_assignments=False))


def _read_json(path: Path) -> dict:
    path = Path(path)
    try:
        if path.stat().st_size > MAX_BYTES:
            raise PresetError("The file is too large.")
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        raise PresetError(f"Cannot read the file: {e}") from e
    except json.JSONDecodeError as e:
        raise PresetError(f"Not valid JSON: {e}") from e


def _write_json(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def user_path() -> Path:
    from marea.paths import app_data  # lazy: the engine and its tests need no Qt
    return app_data() / "kinetic" / "presets.json"


def load_store(path: Path | None = None) -> Store:
    path = Path(path) if path else user_path()
    if not path.exists():
        return Store()
    return Store.from_dict(_read_json(path))


def save_store(store: Store, path: Path | None = None) -> None:
    _write_json(Path(path) if path else user_path(), store.to_dict())
