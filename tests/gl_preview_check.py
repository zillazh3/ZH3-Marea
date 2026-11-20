"""The preview's GL view in a process of its own (real Qt platform with OpenGL; the test session runs offscreen).

Prints `OK <details>` / `SKIP <reason>`; exits 1 on a failed check.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
app = QApplication(sys.argv)

from marea.engine.engine import Params  # noqa: E402
from marea.project import demo_project  # noqa: E402
from marea.render.gpu import make_context  # noqa: E402
from marea.render.scene import Style  # noqa: E402
from marea.ui.preview import PreviewWidget  # noqa: E402


def finish(code):
    """Leave without tearing Qt/GL down: destroying the GL contexts at interpreter exit can hang the process."""
    sys.stdout.flush()
    os._exit(code)


def fail(msg):
    print("FAIL", msg)
    finish(1)


probe = make_context(True)
if not probe.gpu or not probe.shared:
    print("SKIP no OpenGL 3.3 context or no shared context")
    probe.close()
    finish(0)
probe.close()


def pump(n=6):
    for _ in range(n):
        app.processEvents()


proj = demo_project()
pw = PreviewWidget(prefer_gpu=True, async_video=False)
pw.resize(560, 760)  # wider than the 9:16 frame: there is a margin on each side
pw.show()
pump()
pw.set_project(proj, Style(title="Marea de luz", artist="Demo"), Params(), (6000.0, 20000.0))
pump()
pw._timer.stop()
if not pw._gl_on or pw._tex is None:
    fail(f"the GL view is not on (gl_on={pw._gl_on}, tex={pw._tex})")
pw._render()
pump()
img = pw._view.grabFramebuffer().convertToFormat(pw._view.grabFramebuffer().Format.Format_RGBA8888)
view = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)[:, :img.width()].copy()
box, _ = pw._box()
dpr = pw.devicePixelRatioF()
x0, y0, x1, y1 = (round(v * dpr) for v in (box.left(), box.top(), box.right(), box.bottom()))
inner = view[y0 + 12:y1 - 12, x0 + 12:x1 - 12, :3].astype(int)
pw.ctx.make_current()  # the view's paint left its own context current
ref_full = pw.ctx.read_rgba(pw._surface)  # what the QImage path would have drawn
if ref_full.shape[0] <= 0:
    fail("no reference frame")
# the view is a bilinear scale of the same pixels: compare at the view's scale (mean abs error of a resampled reference)
import skia  # noqa: E402

ref = skia.Image.fromarray(np.ascontiguousarray(ref_full), colorType=skia.kRGBA_8888_ColorType)
surf = skia.Surface(x1 - x0, y1 - y0)
surf.getCanvas().drawImageRect(ref, skia.Rect(0, 0, x1 - x0, y1 - y0), skia.SamplingOptions(skia.FilterMode.kLinear))
exp = surf.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)[12:-12, 12:-12, :3].astype(int)
if exp.shape != inner.shape:
    fail(f"shape {exp.shape} != {inner.shape}")
err = float(np.abs(exp - inner).mean())
if err > 3.0:
    fail(f"the GL view differs from the frame: mean abs error {err:.2f}")
if x0 < 10 or view[y0 + 100, 3, 3] != 0:
    fail("outside the frame must be transparent so the page shows through")
corner = view[y0 + 1, x0 + 1]
if corner[3] > 40:
    fail(f"the rounded corner is not cut (alpha {corner[3]})")
if float(inner.std()) < 5:
    fail("the frame is flat: nothing was drawn")

# F3 overlay and moments timeline draw over the GL view too
pw.toggle_debug()
pump()
img2 = pw._view.grabFramebuffer().convertToFormat(pw._view.grabFramebuffer().Format.Format_RGBA8888)
view2 = np.frombuffer(img2.constBits(), np.uint8).reshape(img2.height(), img2.bytesPerLine() // 4, 4)[:, :img2.width()]
if np.array_equal(view, view2):
    fail("the F3 overlay did not reach the GL view")

# a rebuild (canvas change) keeps working and the textures of the old surface are gone
pw.set_canvas((1920, 1080))
pump()
pw._render()
pump()
if not pw._gl_on or pw._tex is None:
    fail("the GL view is lost after changing the canvas")
pw.shutdown()

# inside a translucent top-level (the Mica window) a GL child would make the whole window see-through: the image path must be used
from PySide6.QtWidgets import QVBoxLayout, QWidget  # noqa: E402

host = QWidget()
host.setAttribute(Qt.WA_TranslucentBackground)
lay = QVBoxLayout(host)
tw = PreviewWidget(prefer_gpu=True, async_video=False)
lay.addWidget(tw)
host.resize(420, 760)
host.show()
pump()
tw.set_project(proj, Style(title="Marea de luz", artist="Demo"), Params(), (6000.0, 20000.0))
pump()
tw._timer.stop()
if tw._gl_on or tw._view is not None or tw._image is None:
    fail(f"a translucent window must keep the image path (gl_on={tw._gl_on})")
tw.shutdown()
print("OK", round(err, 3))
finish(0)
