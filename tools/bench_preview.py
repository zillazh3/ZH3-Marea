"""Playing preview, UI-thread cost per frame (render, readback in the CPU path, paint). Real Qt platform, not offscreen.

    python tools/bench_preview.py                      # GL texture (needs OpenGL 3.3)
    python tools/bench_preview.py --mica               # the window as shipped on Windows 11 (translucent: CPU image path)
    python tools/bench_preview.py --style chroma       # standard (default), chroma or pliegue
    MAREA_PREVIEW_GL=0 python tools/bench_preview.py   # CPU copy + QImage
"""
import os
import sys
import tempfile
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PySide6.QtCore import QSettings, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

STYLE = sys.argv[sys.argv.index("--style") + 1] if "--style" in sys.argv else "standard"
QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
app = QApplication(sys.argv)
from marea.demo_cover import demo_cover  # noqa: E402
from marea.ui import theme  # noqa: E402
from marea.ui.preview import PreviewWidget  # noqa: E402
from marea.ui.window import MainWindow, qimage_from_skia  # noqa: E402

theme.load_fonts()
theme.apply(app, "dark")
ini = QSettings(str(Path(tempfile.mkdtemp()) / "t.ini"), QSettings.IniFormat)
ini.setValue("chroma/mode", STYLE)
win = MainWindow(settings=ini, mica="--mica" in sys.argv, cover=qimage_from_skia(demo_cover()))
win.resize(1400, 1000)
win.show()
for _ in range(5):
    app.processEvents()
win.load_demo()
QTest.qWait(800)
pv = win.editor.preview
paint = {"t": 0.0, "n": 0}
orig_gl, orig_img = pv._paint_gl, pv._paint


def timed(fn):
    def w(*a):
        t = perf_counter()
        fn(*a)
        paint["t"] += perf_counter() - t
        paint["n"] += 1
    return w


pv._paint_gl, pv._paint = timed(orig_gl), timed(orig_img)
frames = {"t": 0.0, "n": 0}
orig_render = pv._render


def render():
    t = perf_counter()
    orig_render()
    frames["t"] += perf_counter() - t
    frames["n"] += 1


pv._render = render
pv.set_playing(True)
QTest.qWait(1500)
paint.update(t=0.0, n=0)
frames.update(t=0.0, n=0)
QTest.qWait(8000)
pv.set_playing(False)
print(f"style={STYLE} mica={'--mica' in sys.argv} mode={'GL' if pv._gl_on else 'CPU image'} size={pv.width()}x{pv.height()} render+read {frames['t'] / max(1, frames['n']) * 1000:.2f} ms x{frames['n']}"
      f"  paint {paint['t'] / max(1, paint['n']) * 1000:.2f} ms x{paint['n']}  total/frame {(frames['t'] + paint['t']) / max(1, frames['n']) * 1000:.2f} ms")
win.close()
sys.stdout.flush()
os._exit(0)
