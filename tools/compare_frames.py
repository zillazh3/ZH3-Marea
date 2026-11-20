"""Frame parity check:  python tools/compare_frames.py BEFORE_DIR AFTER_DIR [--min-psnr 50] [--max-diff 2]

Compares the frame_<n>.npy files written by `bench_render.py --dump` (same names in both folders). Prints max abs
difference and PSNR per frame; exits 1 if any frame is below the PSNR floor or above the max difference.
"""
import argparse
import sys
from pathlib import Path

import numpy as np


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    mse = np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2)
    return float("inf") if mse == 0 else 10 * np.log10(255.0**2 / mse)


def compare(before: Path, after: Path, min_psnr: float, max_diff: int) -> bool:
    ok = True
    names = sorted(f.name for f in before.glob("frame_*.npy"))
    if not names:
        print(f"no frames in {before}")
        return False
    for name in names:
        a, b = np.load(before / name), np.load(after / name)
        diff = int(np.abs(a.astype(int) - b.astype(int)).max())
        db = psnr(a, b)
        bad = db < min_psnr or diff > max_diff
        ok &= not bad
        print(f"{name:<18} max diff {diff:3d}  PSNR {db:7.2f} dB  {'FAIL' if bad else 'ok'}")
    return ok


def _selfcheck():
    x = np.zeros((4, 4, 3), np.uint8)
    assert psnr(x, x) == float("inf")
    y = x.copy()
    y[0, 0, 0] = 255
    assert 10 < psnr(x, y) < 40


if __name__ == "__main__":
    _selfcheck()
    ap = argparse.ArgumentParser()
    ap.add_argument("before", type=Path)
    ap.add_argument("after", type=Path)
    ap.add_argument("--min-psnr", type=float, default=50.0)
    ap.add_argument("--max-diff", type=int, default=2)
    a = ap.parse_args()
    sys.exit(0 if compare(a.before, a.after, a.min_psnr, a.max_diff) else 1)
