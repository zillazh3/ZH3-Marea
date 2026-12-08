"""A letter whose own shape deforms into cloud: a shader blends the glyph's signed distance field toward a cloud silhouette around
its syllable, from the foot up, with a slow warp. It stays legible: the blend stops at `MOST`.

Everything is a closed form of the timestamp, so seeking and exporting match. The distance fields are the only costly part
(about 20 ms a character): each is computed once ever and kept on disk."""
import math
from functools import lru_cache

import numpy as np
import skia

from marea import diskcache

# shortcut: made for the GPU; on the CPU fallback a huge Chroma word costs seconds a frame, precompute frames if that is ever needed
MOST = 0.27  # how far toward a plain cloud the shape goes; past about 0.4 the word cannot be read
PIXELS = 96  # field resolution per em
REACH = 0.25  # em: distances are stored up to this far from the outline, and the field has this much margin
OUTSET = 0.2  # em around the glyph that the deformed shape may use

_SKSL = """
uniform shader field;
uniform float em, aa, squash, t, age, sung, most, tint, flash, phase;
uniform float4 box;
uniform float3 ink, crown, foot, bolt;

float ball(float2 p, float u, float v, float r) {
    float h = box.w - box.y;
    float d = length(p - float2(mix(box.x, box.z, u), box.y + v * h)) - r * h;
    return exp(-d / (0.028 * em));
}

half4 main(float2 p) {
    float rise = clamp((box.w - p.y) / (box.w - box.y), 0.0, 1.0);
    float u = smoothstep(0.0, 1.0, (age - 0.3 * rise) / (sung + 0.35)) * most;
    float wobble = sin(3.14159 * u);
    float2 q = p + 0.032 * em * wobble * float2(sin(p.y / squash / (0.092 * em) + 3.0 * t + phase),
                                                squash * sin(p.x / (0.116 * em) - 2.0 * t));
    float letter = (field.eval(q).r - 0.5) * 0.5 * em;
    float sum = ball(q, 0.06, 0.72, 0.30) + ball(q, 0.34, 0.74, 0.34) + ball(q, 0.66, 0.74, 0.34) + ball(q, 0.94, 0.72, 0.30)
              + ball(q, 0.22, 0.36, 0.34) + ball(q, 0.55, 0.20, 0.44) + ball(q, 0.84, 0.42, 0.30);
    float cloud = -0.028 * em * log(sum + 1e-9);
    float2 s = float2(q.x, q.y / squash);
    float bumps = (sin(s.x / (0.052 * em) + 1.7 * phase) * sin(s.y / (0.06 * em) + t) + 0.6 * sin((s.x + s.y) / (0.036 * em) - 1.3 * t))
                * 0.022 * em * u;
    // never far past the strokes, or the counters close and the word stops being one
    float d = max(mix(letter, cloud, u) - 0.056 * em * wobble, letter - 0.066 * em * wobble) + bumps;
    float alpha = clamp(0.5 - d / (aa + 0.036 * em * u), 0.0, 1.0);
    float lit = clamp((0.3 + 0.7 * rise) * (0.35 + 0.8 * smoothstep(0.0, 1.0, -d / (0.07 * em))), 0.0, 1.0);
    float amount = most > 0.0 ? tint * smoothstep(0.0, 1.0, u / most) : 0.0;
    float3 color = mix(mix(ink, mix(foot, crown, lit), amount), bolt, flash);
    return half4(half3(color * alpha), half(alpha));
}
"""


@lru_cache(maxsize=1)
def _effect():
    return skia.RuntimeEffect.MakeForShader(_SKSL)


_LINEAR = skia.SamplingOptions(skia.FilterMode.kLinear)
_DISK_REV = 1  # bump when `_distances` changes
_DISK_MAX_BYTES = 16 << 20
_FIELDS = {}  # (face, character) -> `_field`; by name, since every renderer loads its own copy of the face


def glyph_field(font, ch):
    """(distance image, glyph bounds in em, image origin in em) of `ch`, or None when it has no shape."""
    face = font.getTypeface()
    style = face.fontStyle()
    key = face.getFamilyName(), style.weight(), style.width(), int(style.slant()), ch
    if key not in _FIELDS:
        _FIELDS[key] = _field(font.makeWithSize(PIXELS), ch)  # one reference size: one disk entry per glyph
    return _FIELDS[key]


_SHADERS = {}  # (field image, font size) -> its shader, which depends on nothing else


def field_shader(entry, em):
    """The distance field of `glyph_field` laid out for a glyph of size `em` with its origin at (0, 0)."""
    image, _, (left, top) = entry
    key = image.uniqueID(), em
    shader = _SHADERS.get(key)
    if shader is None:
        if len(_SHADERS) >= 512:
            _SHADERS.clear()
        place = skia.Matrix.Translate(left * em, top * em)
        place.preScale(em / PIXELS, em / PIXELS)
        shader = _SHADERS[key] = image.makeShader(skia.TileMode.kClamp, skia.TileMode.kClamp, _LINEAR, place)
    return shader


def warm(font, text):
    """Have every field of `text` ready before it is sung."""
    for ch in set(text):
        if ch.strip():
            glyph_field(font, ch)


def _field(font, ch):
    path = font.getPath(font.textToGlyphs(ch)[0])
    if path is None or path.isEmpty():
        return None
    name = f"{_DISK_REV}-{diskcache.digest(bytes(path.serialize()), PIXELS, REACH)}.npz"
    value, edges = diskcache.remembered("cloud", name, lambda: _distances(path), _read, _write, _DISK_MAX_BYTES)
    image = skia.Image.fromarray(np.ascontiguousarray(value), colorType=skia.kGray_8_ColorType, copy=True)  # one channel is all it holds
    margin = REACH * PIXELS
    return image, skia.Rect.MakeLTRB(*(v / PIXELS for v in edges)), ((edges[0] - margin) / PIXELS, (edges[1] - margin) / PIXELS)


def _read(file):
    with np.load(file) as stored:
        return stored["value"], stored["edges"]


def _write(handle, field):
    np.savez_compressed(handle, value=field[0], edges=field[1])


def _distances(path):
    """(signed distance to the outline around `path` as bytes, its tight bounds in field pixels)."""
    bounds = path.computeTightBounds()
    margin = REACH * PIXELS
    left, top = bounds.left() - margin, bounds.top() - margin
    width, height = int(bounds.width() + 2 * margin) + 1, int(bounds.height() + 2 * margin) + 1
    surface = skia.Surface(width, height)
    canvas = surface.getCanvas()
    canvas.clear(skia.ColorTRANSPARENT)
    canvas.translate(-left, -top)
    canvas.drawPath(path, skia.Paint(AntiAlias=True))
    inside = surface.makeImageSnapshot().toarray()[..., 3] > 127
    points, measure = [], skia.PathMeasure(path, False)
    while True:
        hits = (measure.getPosTan(s) for s in np.arange(0.0, measure.getLength(), 1.5))
        points += [(hit[0].x() - left, hit[0].y() - top) for hit in hits if hit]
        if not measure.nextContour():
            break
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32) + 0.5
    nearest = np.full((height, width), np.inf, np.float32)
    for chunk in np.array_split(np.array(points, np.float32), max(1, len(points) // 32)):
        nearest = np.minimum(nearest, ((xx[..., None] - chunk[:, 0]) ** 2 + (yy[..., None] - chunk[:, 1]) ** 2).min(-1))
    distance = np.sqrt(nearest) * np.where(inside, -1.0, 1.0) / PIXELS
    value = np.round(np.clip(0.5 + distance / (2 * REACH), 0.0, 1.0) * 255).astype(np.uint8)
    return value, np.array((bounds.left(), bounds.top(), bounds.right(), bounds.bottom()), np.float32)


def draw_letter(canvas, font, ch, *, box, ink, crown, foot, bolt, alpha, t, age, sung, most, tint, flash, phase):
    """Letter `ch` with its origin at (0, 0), deformed. `box`: its syllable's ink (left, top, right, foot) in the same frame.
    Returns False when the glyph has no shape (the caller draws it as usual)."""
    entry = glyph_field(font, ch)
    if entry is None:
        return False
    bounds = entry[1]
    em = font.getSize()
    matrix = canvas.getTotalMatrix()
    scale = max(1e-3, math.hypot(matrix.getScaleX(), matrix.getSkewY()))
    squash = max(0.2, min(2.0, scale / max(1e-3, math.hypot(matrix.getSkewX(), matrix.getScaleY()))))  # Chroma stretches its words
    builder = skia.RuntimeShaderBuilder(_effect())
    builder.setChild("field", field_shader(entry, em))
    for name, value in (("em", em), ("aa", 1.0 / scale), ("squash", squash), ("t", t % 600.0), ("age", age), ("sung", sung), ("most", most),
                        ("tint", tint), ("flash", flash), ("phase", phase)):
        builder.setUniform(name, float(value))
    builder.setUniform("box", skia.V4(*box))
    for name, rgb in (("ink", ink), ("crown", crown), ("foot", foot), ("bolt", bolt)):
        builder.setUniform(name, skia.V3(*(c / 255 for c in rgb)))
    rect = skia.Rect.MakeLTRB(bounds.left() * em, bounds.top() * em, bounds.right() * em, bounds.bottom() * em)
    rect.outset(OUTSET * em, OUTSET * em)
    canvas.drawRect(rect, skia.Paint(Shader=builder.makeShader(), Alphaf=max(0.0, min(1.0, alpha))))
    return True
