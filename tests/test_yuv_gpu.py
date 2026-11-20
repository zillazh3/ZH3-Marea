"""GPU RGB -> planar yuv420p: command line and layout helpers here; the checks that need real OpenGL run in tests/yuv_gpu_check.py."""
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from marea.export import ffmpeg

SCRIPT = Path(__file__).with_name("yuv_gpu_check.py")


def test_command_skips_the_cpu_conversion_for_yuv_input(tmp_path):
    yuv = ffmpeg.build_command(tmp_path / "o.mp4", 1080, 1920, 60, "nvenc", pix_in="yuv420p")
    assert "-f rawvideo -pix_fmt yuv420p -s 1080x1920 -r 60 -i -" in " ".join(yuv)
    vf = yuv[yuv.index("-vf") + 1]
    assert "scale" not in vf and "setparams=range=tv:colorspace=bt709" in vf  # only labels the frames: converting them would shift the colours
    assert "h264_nvenc" in yuv and "bt709" in yuv
    assert "scale=out_color_matrix=bt709" in " ".join(ffmpeg.build_command(tmp_path / "o.mp4", 1080, 1920, 60, "nvenc"))  # the RGBA path is unchanged
    with pytest.raises(ValueError):  # alpha targets keep RGBA: NVENC / yuv420p cannot carry alpha
        ffmpeg.build_command(tmp_path / "o.webm", 64, 64, 30, target="webm", pix_in="yuv420p")


def test_white_frame_layout():
    f = ffmpeg.white_yuv420(8, 4)
    raw = f.reshape(-1)
    assert f.shape == (6, 8) and f.dtype == np.uint8
    assert (raw[:32] == 235).all() and (raw[32:] == 128).all()  # Y plane, then U and V


def test_gpu_converter_in_a_real_opengl_process():
    """pytest's Qt platform is `offscreen` (no OpenGL), so the GPU checks run in a child process with the native one."""
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
    r = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, timeout=240, env=env)
    if r.returncode == 3:
        pytest.skip("no OpenGL 3.3 context on this machine")
    assert r.returncode == 0, r.stdout + r.stderr
