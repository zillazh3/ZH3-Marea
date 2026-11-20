"""GPU RGB -> yuv420p checks that need a real OpenGL context (pytest runs with Qt's `offscreen` platform, which has none).

Run by tests/test_yuv_gpu.py in a subprocess with the native platform; also runnable by hand: python tests/yuv_gpu_check.py
Exit codes: 0 all good, 3 no OpenGL 3.3 on this machine, anything else a failed check.
"""
import json
import logging
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import skia

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from marea.demo_cover import demo_cover  # noqa: E402
from marea.demo_song import exact_lyrics  # noqa: E402
from marea.export import ffmpeg  # noqa: E402
from marea.export.job import ExportJob, raw_input_format, render_frames, run_export  # noqa: E402
from marea.render.gpu import make_context  # noqa: E402
from marea.render.scene import Style  # noqa: E402
from marea.sysutil import NO_WINDOW  # noqa: E402

W, H = 128, 64
SIZE, FPS = (180, 320), 30


def planes(buf, w, h):
    raw = np.asarray(buf).reshape(-1)
    return (raw[: w * h].reshape(h, w), raw[w * h: w * h * 5 // 4].reshape(h // 2, w // 2), raw[w * h * 5 // 4:].reshape(h // 2, w // 2))


def check_planes_hold_the_right_colours(ctx):
    """Left half red, right half blue: Y, U and V land in their own planes and on the right side (BT.709 limited range)."""
    s = ctx.make_surface(W, H)
    c = s.getCanvas()
    c.drawRect(skia.Rect.MakeLTRB(0, 0, W / 2, H), skia.Paint(Color=skia.ColorRED))
    c.drawRect(skia.Rect.MakeLTRB(W / 2, 0, W, H), skia.Paint(Color=skia.ColorBLUE))
    y, u, v = planes(ctx.read_yuv420(s), W, H)
    for name, plane, left, right in (("Y", y, 63, 32), ("U", u, 102, 240), ("V", v, 240, 118)):
        for got, want in ((plane[0, 0], left), (plane[-1, 0], left), (plane[0, -1], right), (plane[-1, -1], right)):
            assert abs(int(got) - want) <= 1, f"{name}: got {got}, want {want}"


def check_matches_swscale(ctx):
    s = ctx.make_surface(W, H)
    c = s.getCanvas()
    colors = [skia.ColorWHITE, skia.ColorRED, skia.ColorGREEN, skia.ColorBLUE, skia.ColorYELLOW, skia.ColorCYAN, skia.ColorMAGENTA, skia.ColorBLACK]
    for i, col in enumerate(colors):  # 16 px bars: the 2x2 chroma blocks never straddle a vertical edge
        c.drawRect(skia.Rect.MakeLTRB(i * 16, 0, i * 16 + 16, H / 2), skia.Paint(Color=col))
    grad = skia.GradientShader.MakeLinear([(0, 0), (W, 0)], [skia.Color4f(0.1, 0.3, 0.9, 1), skia.Color4f(1.0, 0.6, 0.1, 1)])
    c.drawRect(skia.Rect.MakeLTRB(0, H / 2, W, H), skia.Paint(Shader=grad))
    rgba = ctx.read_rgba(s)
    ref = subprocess.run([ffmpeg.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}", "-i", "-",
                          "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"],
                         input=rgba.tobytes(), capture_output=True, check=True, creationflags=NO_WINDOW).stdout
    got_y, got_u, got_v = planes(ctx.read_yuv420(s), W, H)
    ref_y, ref_u, ref_v = planes(np.frombuffer(ref, np.uint8), W, H)
    assert np.abs(got_y.astype(int) - ref_y).max() <= 1
    for g, r in ((got_u, ref_u), (got_v, ref_v)):  # a wrong matrix or plane order would give means of tens, not <1
        d = np.abs(g.astype(int) - r)
        print(f"  chroma vs swscale: max {d.max()}  mean {d.mean():.3f}  >2: {(d > 2).mean():.3%}")
        assert d.mean() < 1.0 and d.max() <= 12, (d.max(), d.mean())  # measured 0.48 / 9: swscale's bicubic chroma filter rings at hard edges, the box does not


def check_rejects_sizes_that_do_not_pack(ctx):
    assert not ctx.yuv_fits(130, 66) and ctx.yuv_fits(1080, 1920) and ctx.yuv_fits(1920, 1080) and ctx.yuv_fits(1080, 1080)
    try:
        ctx.read_yuv420(ctx.make_surface(130, 66))
    except ValueError:
        return
    raise AssertionError("a 130x66 surface should be rejected")


def gpu_job(tmp, frames=12, **kw):
    kw.setdefault("style", Style(title="Marea de luz", artist="Demo"))
    return ExportJob(exact_lyrics(), bytes(demo_cover().encodeToData()), Path(tmp) / "clip.mp4", 12500, 12500 + frames / FPS * 1000,
                     size=SIZE, fps=FPS, prefer_gpu=True, **kw)


def check_yuv_frames_and_flash_marker(ctx, tmp):
    frames = list(render_frames(gpu_job(tmp, frames=4, marker="flash"), ctx, yuv=True))
    assert len(frames) == 4 and frames[0].shape == (SIZE[1] * 3 // 2, SIZE[0])
    assert (frames[0] == ffmpeg.white_yuv420(*SIZE)).all() and not (frames[1] == frames[0]).all()


def check_alpha_and_cpu_keep_rgba(ctx, tmp):
    assert raw_input_format(gpu_job(tmp), ctx) == "yuv420p"
    assert raw_input_format(gpu_job(tmp, target="webm"), ctx) == "rgba"
    assert raw_input_format(gpu_job(tmp, target="png"), ctx) == "rgba"
    assert raw_input_format(gpu_job(tmp), make_context(False)) == "rgba"


def check_export_is_a_valid_bt709_mp4(tmp):
    """Runs last: run_export makes and closes its own GL context."""
    records = []
    handler = logging.Handler()
    handler.emit = records.append
    log = logging.getLogger("marea.accel")
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    out = run_export(gpu_job(tmp, frames=30))
    assert any("raw input=yuv420p" in r.getMessage() for r in records), [r.getMessage() for r in records]
    info = json.loads(subprocess.run([ffmpeg.find_ffmpeg("ffprobe"), "-v", "error", "-count_frames", "-show_streams", "-of", "json", str(out)],
                                     capture_output=True, text=True, check=True).stdout)
    (v,) = info["streams"]
    assert (v["codec_name"], v["pix_fmt"], v["nb_read_frames"], v["color_space"], v["color_range"]) == ("h264", "yuv420p", "30", "bt709", "tv"), v


def main() -> int:
    ctx = make_context(True)
    if not ctx.gpu:
        print("no OpenGL 3.3 context")
        return 3
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for check in (check_planes_hold_the_right_colours, check_matches_swscale, check_rejects_sizes_that_do_not_pack):
                check(ctx)
                print("ok", check.__name__)
            for check in (check_yuv_frames_and_flash_marker, check_alpha_and_cpu_keep_rgba):
                check(ctx, tmp)
                print("ok", check.__name__)
    finally:
        ctx.close()
    with tempfile.TemporaryDirectory() as tmp:
        check_export_is_a_valid_bt709_mp4(tmp)
        print("ok check_export_is_a_valid_bt709_mp4")
    return 0


if __name__ == "__main__":
    sys.exit(main())
