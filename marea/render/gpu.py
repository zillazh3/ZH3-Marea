"""Contexto OpenGL sin ventana (Qt) + superficies GPU de skia, para el export y las pruebas.

La preview dentro de la app usará el contexto de su propio widget; esto es para renderizar sin ventana.
Llamar a `close()` antes de salir: si no, el proceso puede colgarse al destruir el contexto GL.
"""
import logging
import struct

import numpy as np
import skia
from PySide6.QtGui import QOffscreenSurface, QOpenGLContext, QSurfaceFormat
from PySide6.QtWidgets import QApplication

from marea.i18n import t

# RGB -> planar yuv420p (BT.709, limited range: the matrix `scale=out_color_matrix=bt709:out_range=tv` applies) in ONE pass.
# The output is an A8 surface of W x 1.5H whose bytes are exactly the I420 layout: the first H rows are Y; the next H/4 rows are U
# (each row holds two chroma rows side by side) and the last H/4 rows are V. Chroma is the 2x2 box mean of the source pixels.
# Needs an even width and a height divisible by 4.
_YUV_SKSL = """
uniform shader src;
uniform float2 dim;
float4 main(float2 p) {
    float x = floor(p.x), y = floor(p.y);
    float W = dim.x, H = dim.y;
    float v;
    if (y < H) {
        float3 c = src.eval(float2(x + 0.5, y + 0.5)).rgb;
        v = 16.0 + 219.0 * dot(c, float3(0.2126, 0.7152, 0.0722));
    } else {
        float j = y - H;
        float isV = step(H * 0.25, j);
        j -= isV * H * 0.25;
        float right = step(W * 0.5, x);
        float2 o = float2(2.0 * (x - right * W * 0.5), 2.0 * (2.0 * j + right));
        float3 c = (src.eval(o + float2(0.5, 0.5)).rgb + src.eval(o + float2(1.5, 0.5)).rgb
                  + src.eval(o + float2(0.5, 1.5)).rgb + src.eval(o + float2(1.5, 1.5)).rgb) * 0.25;
        float yy = dot(c, float3(0.2126, 0.7152, 0.0722));
        v = 128.0 + 224.0 * mix((c.b - yy) / 1.8556, (c.r - yy) / 1.5748, isV);
    }
    return float4(0.0, 0.0, 0.0, v / 255.0);
}
"""
_yuv_effect: skia.RuntimeEffect | None = None
_GL_TEXTURE_2D = 0x0DE1
log = logging.getLogger("marea.accel")


def _yuv_shader_effect() -> skia.RuntimeEffect:
    global _yuv_effect
    if _yuv_effect is None:
        result = skia.RuntimeEffect.MakeForShader(_YUV_SKSL)
        if isinstance(result, tuple):  # (effect, error) on some skia-python builds
            result = result[0]
        if result is None:
            raise RuntimeError("YUV shader failed to compile")
        _yuv_effect = result
    return _yuv_effect


class CpuContext:
    """Mismo contrato que GpuContext pero en CPU (raster): ~50× más lento; para equipos sin OpenGL y para tests."""

    gpu = False
    yuv = False  # no GPU converter: callers keep the RGBA path

    def make_surface(self, w: int, h: int) -> skia.Surface:
        return skia.Surface(w, h)

    def read_rgba(self, surface: skia.Surface) -> np.ndarray:
        return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)

    def close(self):
        pass


def make_context(prefer_gpu: bool = True, require: bool = False):
    """GpuContext si hay OpenGL 3.3; si no, CpuContext. `require`: sin GPU lanza el error en vez de caer a la CPU (modo «GPU»)."""
    if prefer_gpu:
        try:
            ctx = GpuContext()
            log.info("render context: GPU (OpenGL 3.3 + skia)")
            return ctx
        except RuntimeError as e:
            if require:
                raise
            log.warning("render context: no GPU (%s); using the CPU raster fallback", e)
    else:
        log.info("render context: CPU (by choice)")
    return CpuContext()


class GpuContext:
    gpu = True
    yuv = True

    def __init__(self):
        self._yuv_out: dict[tuple[int, int], skia.Surface] = {}
        self._app = QApplication.instance() or QApplication([])  # QApplication: la UI comparte el mismo proceso
        fmt = QSurfaceFormat()
        fmt.setVersion(3, 3)
        fmt.setProfile(QSurfaceFormat.CoreProfile)
        fmt.setStencilBufferSize(8)
        self._surface = QOffscreenSurface()
        self._surface.setFormat(fmt)
        self._surface.create()
        self._gl = QOpenGLContext()
        self._gl.setFormat(fmt)
        share = QOpenGLContext.globalShareContext()  # exists when the app set AA_ShareOpenGLContexts: the preview widget then sees our textures
        if share is not None:
            self._gl.setShareContext(share)
        self.shared = share is not None
        if not (self._gl.create() and self._gl.makeCurrent(self._surface)):
            raise RuntimeError(t("errors.gpu.noContext"))
        self.ctx = skia.GrDirectContext.MakeGL()
        if self.ctx is None:
            raise RuntimeError(t("errors.gpu.skiaContext"))

    def make_current(self):
        """Skia must find ITS context current: the preview widget makes its own current while it paints, so every render calls this first."""
        self._gl.makeCurrent(self._surface)

    def texture_of(self, surface: skia.Surface) -> int | None:
        """Name of the GL texture behind `surface`, for a widget whose context shares ours (the frame never goes through the CPU), or None."""
        if not self.shared:
            return None
        self.make_current()
        self.ctx.flushAndSubmit(skia.GrSyncCpu.kYes)  # the other context must see finished pixels
        bt = surface.getBackendTexture(skia.Surface.BackendHandleAccess.kFlushRead_BackendHandleAccess)
        info = skia.GrGLTextureInfo()
        if not bt.isValid() or not bt.getGLTextureInfo(info) or info.fTarget != _GL_TEXTURE_2D:
            return None
        bt.glTextureParametersModified()  # the widget sets its own filtering on the texture
        return int(info.fID)

    def make_surface(self, w: int, h: int) -> skia.Surface:
        return skia.Surface.MakeRenderTarget(self.ctx, skia.Budgeted.kNo, skia.ImageInfo.MakeN32Premul(w, h))

    def read_rgba(self, surface: skia.Surface) -> np.ndarray:
        """Frame como array (alto, ancho, 4) uint8 RGBA, tal cual se manda a ffmpeg."""
        self.ctx.flushAndSubmit()
        return surface.makeImageSnapshot().toarray(colorType=skia.kRGBA_8888_ColorType)

    @staticmethod
    def yuv_fits(w: int, h: int) -> bool:
        return w % 2 == 0 and h % 4 == 0

    def read_yuv420(self, surface: skia.Surface) -> np.ndarray:
        """Opaque frame as planar yuv420p bytes, shape (1.5*alto, ancho), converted on the GPU: 1.5 B/px instead of 4 and no CPU swscale.
        Only for opaque targets (alpha is ignored)."""
        w, h = surface.width(), surface.height()
        if not self.yuv_fits(w, h):
            raise ValueError(f"yuv420 needs an even width and a height divisible by 4, got {w}x{h}")
        out = self._yuv_out.get((w, h))
        if out is None:
            out = self._yuv_out[w, h] = skia.Surface.MakeRenderTarget(self.ctx, skia.Budgeted.kNo, skia.ImageInfo.MakeA8(w, h * 3 // 2))
        src = surface.makeImageSnapshot().makeShader(skia.SamplingOptions(skia.FilterMode.kNearest))
        kids = skia.VectorRuntimeEffectChildPtr([skia.RuntimeEffectChildPtr(src)])
        shader = _yuv_shader_effect().makeShader(skia.Data.MakeWithCopy(struct.pack("ff", w, h)), skia.SpanRuntimeEffectChildPtr(kids))
        out.getCanvas().drawPaint(skia.Paint(Shader=shader, BlendMode=skia.BlendMode.kSrc))
        buf = np.empty((h * 3 // 2, w), np.uint8)  # new each frame: the writer thread may still hold the previous one
        if not out.readPixels(skia.ImageInfo.MakeA8(w, h * 3 // 2), buf, w, 0, 0):  # NOT toarray: that path costs ~35 ms
            raise RuntimeError("GPU YUV readback failed")
        return buf

    def close(self):
        self.make_current()
        self._yuv_out.clear()
        self.ctx.releaseResourcesAndAbandonContext()
        self._gl.doneCurrent()
