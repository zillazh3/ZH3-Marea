"""A letter made of water: one shader pass over the glyph's signed distance field (the same disk-cached fields the clouds use).

It fills from the foot up as its syllable is sung (a wavy surface, plain ink above it, so the word keeps reading), refracts the picture
behind it with a bright rim and moving caustics, and when the word is over sags, drips and pools at the baseline. With nothing behind
(an alpha export) the same shape is tinted and lit instead. Everything is a closed form of the timestamp.
"""
import math
from functools import lru_cache

import skia

from marea.render import cloudform

SIDE = 0.25  # em around the glyph that the water may use ...
SAG = 0.55  # ... and below it once it melts

_SKSL = """
uniform shader field;
uniform shader behind;
uniform float em, aa, t, fill, melt, phase, refraction, seen, amount;
uniform float4 box;
uniform float3 ink, water;

float sd(float2 p) { return (field.eval(p).r - 0.5) * 0.5 * em; }
float rnd(float n) { return fract(sin(n) * 43758.5453); }
float noise(float x) { float f = fract(x); return mix(rnd(floor(x)), rnd(floor(x) + 1.0), f * f * (3.0 - 2.0 * f)); }

half4 main(float2 p) {
    float h = box.w - box.y;
    float2 q = p + float2((0.006 + 0.03 * melt) * em * sin(p.y / (0.08 * em) + 4.0 * t + phase), 0.0);
    if (melt > 0.0) {
        float drip = noise(p.x / (0.11 * em) + 17.0 * phase);
        float y = p.y - melt * em * 0.55 * drip * drip * smoothstep(box.y + 0.3 * h, box.w, p.y);
        q.y = y / (1.0 - 0.72 * melt);  // toward the baseline, the floor every letter shares
    }
    float d = sd(q);
    if (melt > 0.0) {
        float2 r = float2((0.5 * (box.z - box.x) + 0.06 * em) * (0.7 + 0.75 * melt), (0.012 + 0.095 * melt) * em);
        float pool = (length((p - float2(0.5 * (box.x + box.z), 0.02 * em)) / r) - 1.0) * r.y + (1.0 - melt) * 0.2 * em;
        float k = 0.14 * em;
        float s = clamp(0.5 + 0.5 * (pool - d) / k, 0.0, 1.0);
        d = mix(pool, d, s) - k * s * (1.0 - s);
        d += melt * melt * 0.025 * em * (noise(p.x / (0.09 * em) + p.y / (0.11 * em) + phase) - 0.45);
    }
    float alpha = clamp(0.5 - d / (aa / (1.0 - 0.72 * melt)), 0.0, 1.0);  // the squash steepens the field
    if (alpha <= 0.0) {
        return half4(0.0);
    }
    float surface = box.w - fill * (h + 0.08 * em) + 0.024 * em * sin(p.x / (0.11 * em) + 5.0 * t + phase)
                  + 0.011 * em * sin(p.x / (0.047 * em) - 7.0 * t);
    float wet = max(melt, clamp((p.y - surface) / aa + 0.5, 0.0, 1.0)) * amount;
    float e = 0.015 * em;
    float2 grad = float2(sd(q + float2(e, 0.0)) - sd(q - float2(e, 0.0)), sd(q + float2(0.0, e)) - sd(q - float2(0.0, e)));
    float2 normal = grad / max(length(grad), 0.0001);
    float rim = 1.0 - smoothstep(0.0, 0.055 * em, -d);
    float2 flow = float2(sin(p.y / (0.07 * em) + 2.3 * t + phase), cos(p.x / (0.09 * em) - 1.7 * t));
    float v = sin(p.x / (0.045 * em) + 2.2 * t + 2.0 * flow.x) + sin((p.x + p.y) / (0.062 * em) - 1.7 * t)
            + sin((p.x - 1.4 * p.y) / (0.05 * em) + 1.3 * t + 1.5 * flow.y);
    float caustic = pow(1.0 - abs(v) / 3.0, 6.0);
    float3 body = mix(water, water * float3(0.42, 0.6, 0.85), clamp((p.y - surface) / h, 0.0, 1.0));
    if (seen > 0.0) {
        float3 under = float3(behind.eval(p + (normal * rim + 0.45 * flow) * refraction).rgb);
        body = mix(body, under * 1.35 + 0.14, 0.42);
    }
    body += float3(0.42 * caustic + 0.55 * rim * rim * (0.75 - 0.25 * normal.y));
    body += float3(0.55 * (1.0 - smoothstep(0.0, 0.02 * em, abs(p.y - surface))) * (1.0 - step(0.98, fill)));
    float3 color = mix(ink, clamp(body + 0.14 * melt, 0.0, 1.0), wet);
    return half4(half3(color * alpha), half(alpha));
}
"""


@lru_cache(maxsize=1)
def _effect():
    return skia.RuntimeEffect.MakeForShader(_SKSL)


def draw_letter(canvas, font, ch, *, ink, water, alpha, t, fill, melt, phase, behind, refract_em, amount):
    """Letter `ch` with its origin at (0, 0) as water. `behind`: the frame under the lyrics in device px, or None when there is none.
    Returns False when the glyph has no shape (the caller draws it as usual)."""
    entry = cloudform.glyph_field(font, ch)
    if entry is None:
        return False
    image, bounds, (left, top) = entry
    em = font.getSize()
    # The engine's springs settle within ~1e-6 of the same pose depending on what was played before, and this shader is sharp enough to
    # turn that into a changed level: draw from a pose snapped far below anything visible, so seeking and exporting match.
    pose = canvas.getTotalMatrix()
    fine = (2048, 2048, 64, 2048, 2048, 64)  # scale and skew, then translation in px
    matrix = skia.Matrix.MakeAll(*(round(pose[i] * n) / n for i, n in enumerate(fine)), 0.0, 0.0, 1.0)
    canvas.save()
    canvas.setMatrix(matrix)
    scale = max(1e-3, math.hypot(matrix.getScaleX(), matrix.getSkewY()))
    linear = skia.SamplingOptions(skia.FilterMode.kLinear)
    place = skia.Matrix.Translate(left * em, top * em)
    place.preScale(em / cloudform.PIXELS, em / cloudform.PIXELS)
    field = image.makeShader(skia.TileMode.kClamp, skia.TileMode.kClamp, linear, place)
    device = skia.Matrix()
    seen = behind is not None and matrix.invert(device)
    builder = skia.RuntimeShaderBuilder(_effect())
    builder.setChild("field", field)
    builder.setChild("behind", behind.makeShader(skia.TileMode.kClamp, skia.TileMode.kClamp, linear, device) if seen else field)
    for name, value in (("em", em), ("aa", 1.0 / scale), ("t", t % 600.0), ("fill", fill), ("melt", melt), ("phase", phase),
                        ("refraction", refract_em * em), ("seen", 1.0 if seen else 0.0), ("amount", amount)):
        builder.setUniform(name, float(value))
    edges = bounds.left() * em, bounds.top() * em, bounds.right() * em, bounds.bottom() * em
    builder.setUniform("box", skia.V4(*edges))
    builder.setUniform("ink", skia.V3(*(c / 255 for c in ink)))
    builder.setUniform("water", skia.V3(*(c / 255 for c in water)))
    rect = skia.Rect.MakeLTRB(edges[0] - SIDE * em, edges[1] - SIDE * em, edges[2] + SIDE * em,
                              edges[3] + (SAG if melt > 0.0 else SIDE) * em)
    canvas.drawRect(rect, skia.Paint(Shader=builder.makeShader(), Alphaf=max(0.0, min(1.0, alpha))))
    canvas.restore()
    return True
