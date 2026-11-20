"""Freezes the rendered WordFX frames into tests/fixtures/wordfx_frames.json (sha256 of the RGBA bytes).

    python tools/gen_kinetic_baseline.py

Run it on the code *before* a rendering change to prove the change is a no-op when its feature is off. The hashes depend on the
skia build and the bundled fonts, so regenerate them (and review why they moved) after upgrading either.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.wordfx_baseline import all_hashes, make_plan  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wordfx_frames.json"

if __name__ == "__main__":
    hashes = all_hashes(make_plan())
    FIXTURE.write_text(json.dumps(hashes, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(hashes)} frame hashes to {FIXTURE}")
