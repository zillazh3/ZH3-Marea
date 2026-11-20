"""The preview shows skia's GL texture directly (no CPU copy). It needs a real OpenGL platform, so the check runs in a process of its own."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _run(extra_env=None):
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}  # the test session runs Qt offscreen, which has no OpenGL
    env.update(extra_env or {})
    r = subprocess.run([sys.executable, str(ROOT / "tests" / "gl_preview_check.py")], capture_output=True, text=True, timeout=180, env=env, cwd=ROOT)
    return r, (r.stdout.strip().splitlines() or [""])[-1]


def test_the_gl_view_matches_the_frame_and_keeps_the_overlays():
    r, out = _run()
    if out.startswith("SKIP"):
        pytest.skip(out)
    assert r.returncode == 0 and out.startswith("OK"), (r.stdout, r.stderr[-800:])


def test_the_environment_switch_falls_back_to_the_cpu_copy():
    r, out = _run({"MAREA_PREVIEW_GL": "0"})
    if out.startswith("SKIP"):
        pytest.skip(out)
    assert r.returncode == 1 and "GL view is not on" in out, (r.stdout, r.stderr[-800:])


def test_offscreen_previews_keep_the_image_path(qapp):
    from marea.ui.preview import PreviewWidget
    pw = PreviewWidget(prefer_gpu=False, async_video=False)
    try:
        assert pw._view is None and not pw._gl_on
    finally:
        pw.shutdown()
