"""Procedural paper for the Pliegue mode: tileable fiber relief, film grain and handmade (deckled) edges. All seeded."""
from functools import lru_cache

import numpy as np
import skia

SHEET, FILM = 512, 256
SEED = 1948


def _noise(rng, n, sigma_x, sigma_y):
    """Unit-variance gaussian noise blurred in the frequency domain, so the tile wraps without a seam."""
    spectrum = np.fft.rfft2(rng.standard_normal((n, n)))
    fy, fx = np.fft.fftfreq(n)[:, None], np.fft.rfftfreq(n)[None, :]
    spectrum *= np.exp(-2 * np.pi ** 2 * ((fx * sigma_x) ** 2 + (fy * sigma_y) ** 2))
    out = np.fft.irfft2(spectrum, s=(n, n))
    return out / (out.std() or 1.0)


def _image(value, light_rgb, dark_rgb, scale):
    """Signed field -> overlay: positive lightens, negative darkens, alpha is the strength."""
    pixels = np.empty(value.shape + (4,), dtype=np.uint8)
    pixels[..., :3] = np.where(value[..., None] >= 0, np.uint8(light_rgb), np.uint8(dark_rgb))
    pixels[..., 3] = np.clip(np.abs(value) * scale, 0, 255).astype(np.uint8)
    return skia.Image.fromarray(pixels, colorType=skia.ColorType.kRGBA_8888_ColorType, alphaType=skia.AlphaType.kUnpremul_AlphaType)


@lru_cache(maxsize=4)
def sheet(light):
    """Paper surface lit from `light` (x, y, z): tooth and fibers embossed, soft mottling, a few dark flecks."""
    rng = np.random.default_rng(SEED)
    height = (0.9 * _noise(rng, SHEET, 0.9, 0.9) + 0.7 * _noise(rng, SHEET, 6.0, 0.8) + 0.5 * _noise(rng, SHEET, 0.8, 6.0)
              + 0.6 * _noise(rng, SHEET, 3.0, 3.0))
    lx, ly = light[0], light[1]
    norm = max(1e-6, (lx * lx + ly * ly) ** 0.5)
    relief = height - np.roll(height, (round(2 * ly / norm), round(2 * lx / norm)), (0, 1))
    value = 0.75 * relief + 0.55 * _noise(rng, SHEET, 22.0, 22.0) + 0.25 * _noise(rng, SHEET, 70.0, 70.0)
    flecks = _noise(rng, SHEET, 1.4, 1.4)
    value -= np.where(flecks > 3.0, (flecks - 3.0) * 5.0, 0.0)
    return _image(value, (255, 253, 247), (74, 58, 42), 22)


@lru_cache(maxsize=1)
def film():
    rng = np.random.default_rng(SEED + 1)
    return _image(_noise(rng, FILM, 0.55, 0.55), (255, 255, 255), (0, 0, 0), 26)


def tile_paint(image, scale, dx=0.0, dy=0.0, alpha=1.0):
    matrix = skia.Matrix.Scale(scale, scale)
    matrix.postTranslate(dx, dy)
    shader = image.makeShader(skia.TileMode.kRepeat, skia.TileMode.kRepeat,
                              skia.SamplingOptions(skia.FilterMode.kLinear), matrix)
    paint = skia.Paint(Shader=shader)
    paint.setAlphaf(max(0.0, min(1.0, alpha)))
    return paint


class Deckle:
    """Irregular edge offsets, continuous along a strip so neighbouring panels meet exactly."""

    def __init__(self, seed, amplitude):
        rng = np.random.default_rng(seed)
        self._coarse, self._fine = rng.uniform(-1, 1, 64), rng.uniform(-1, 1, 257)
        self.amplitude = amplitude

    def __call__(self, position, size):
        u = position / size  # position along the edge, in ems
        coarse = np.interp((u * 2.3) % 63, np.arange(64), self._coarse)
        fine = np.interp((u * 17.0) % 256, np.arange(257), self._fine)
        return float(self.amplitude * (0.7 * coarse + 0.3 * fine))
