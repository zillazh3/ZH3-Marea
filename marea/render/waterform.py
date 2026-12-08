"""A letter made of water: one shader pass over the glyph's signed distance field (the same disk-cached fields the clouds use).

It fills from the foot up as its syllable is sung; the surface keeps sloshing (pale glass above it, so the word keeps reading) while
currents and caustics run along the word and the picture behind bends through it, and when the word is over sags, drips and pools at the baseline. With nothing behind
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
uniform float em, aa, t, fill, melt, shift, refraction, seen, amount;
uniform float4 box;
uniform float3 ink, water;

float sd(float2 p) { return (field.eval(p).r - 0.5) * 0.5 * em; }
float rnd(float2 p) {
    float3 q = fract(float3(p.x, p.y, p.x) * 0.1031);
    q += dot(q, q.yzx + 33.33);
    return fract((q.x + q.y) * q.z);
}
float noise(float2 p) {
    float2 i = floor(p);
    float2 f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    return mix(mix(rnd(i), rnd(i + float2(1.0, 0.0)), f.x), mix(rnd(i + float2(0.0, 1.0)), rnd(i + float2(1.0, 1.0)), f.x), f.y);
}
float ridge(float2 p) { return 1.0 - abs(2.0 * noise(p) - 1.0); }

half4 main(float2 p) {
    float h = box.w - box.y;
    float2 uv = float2(p.x + shift, p.y) / em;  // continuous across the word, so one body of water runs through all its letters
    float liquid = max(fill, melt);
    float2 q = p + 0.028 * em * liquid * float2((1.0 + melt) * sin(uv.y * 7.0 - 5.0 * t + uv.x * 2.0), 0.7 * sin(uv.x * 6.0 - 4.2 * t));
    if (melt > 0.0) {
        float drip = noise(float2(uv.x * 9.0, t * 0.9));
        float y = q.y - melt * em * 0.55 * drip * drip * smoothstep(box.y + 0.3 * h, box.w, p.y);
        q.y = y / (1.0 - 0.72 * melt);  // toward the baseline, the floor every letter shares
    }
    float d = sd(q);
    if (melt > 0.0) {
        float2 r = float2((0.5 * (box.z - box.x) + 0.06 * em) * (0.7 + 0.75 * melt), (0.012 + 0.095 * melt) * em);
        float pool = (length((p - float2(0.5 * (box.x + box.z), 0.02 * em)) / r) - 1.0) * r.y + (1.0 - melt) * 0.2 * em;
        pool += melt * em * (0.032 * sin(uv.x * 11.0 - 8.0 * t) + 0.018 * sin(uv.x * 23.0 + 11.0 * t));  // the pool keeps moving
        float k = 0.14 * em;
        float s = clamp(0.5 + 0.5 * (pool - d) / k, 0.0, 1.0);
        d = mix(pool, d, s) - k * s * (1.0 - s);
    }
    float alpha = clamp(0.5 - d / (aa / (1.0 - 0.72 * melt)), 0.0, 1.0);  // the squash steepens the field
    if (alpha <= 0.0) {
        return half4(0.0);
    }
    // the surface sloshes: a long swell, a counter wave and fine chop
    float slosh = 0.085 * sin(uv.x * 3.1 - 4.6 * t) + 0.045 * sin(uv.x * 7.3 + 6.4 * t) + 0.018 * sin(uv.x * 17.0 - 10.0 * t);
    float surface = box.w - fill * h * 0.8 + slosh * em * fill;
    float below = max(clamp((p.y - surface) / aa + 0.5, 0.0, 1.0), melt);
    float e = 0.015 * em;
    float2 grad = float2(sd(q + float2(e, 0.0)) - sd(q - float2(e, 0.0)), sd(q + float2(0.0, e)) - sd(q - float2(0.0, e)));
    float2 normal = grad / max(length(grad), 0.0001);
    float rim = 1.0 - smoothstep(0.0, 0.055 * em, -d);
    float2 f = uv * 5.0;
    float2 warp = float2(noise(f * 0.8 + float2(1.3, 0.4) * t), noise(f * 0.8 + float2(-0.9, 1.1) * t)) - 0.5;
    float caustic = pow(ridge(f + float2(-2.6, 0.7) * t + 1.8 * warp) * ridge(f * 1.7 + float2(1.9, -1.4) * t - 1.4 * warp), 3.0);
    float stream = noise(float2(uv.x * 2.6 - 2.8 * t + 2.0 * warp.x, uv.y * 10.0 + 3.0 * warp.y));  // currents running along the word
    float3 body = mix(water * float3(0.3, 0.52, 0.88), water, smoothstep(0.28, 0.74, stream));
    if (seen > 0.0) {
        float3 under = float3(behind.eval(p + (normal * rim + 1.8 * warp) * refraction).rgb);
        body = mix(body, under * 1.35 + 0.14, 0.32);
    }
    body += float3(0.8 * caustic + 0.55 * rim * rim * (0.75 - 0.25 * normal.y) + 0.14 * melt);
    float3 glass = mix(ink, water, 0.3 * min(1.0, 3.0 * liquid)) + 0.3 * caustic * liquid;  // above the surface: wet but pale
    float3 color = mix(glass, body, below);
    float foam = (1.0 - smoothstep(0.0, 0.032 * em, abs(p.y - surface))) * smoothstep(0.02, 0.15, fill) * (1.0 - melt);
    color = mix(color, float3(1.0), 0.85 * foam);
    color = mix(ink, clamp(color, 0.0, 1.0), amount);
    return half4(half3(color * alpha), half(alpha));
}
"""


@lru_cache(maxsize=1)
def _effect():
    return skia.RuntimeEffect.MakeForShader(_SKSL)


def draw_letter(canvas, font, ch, *, ink, water, alpha, t, fill, melt, shift, behind, refract_em, amount):
    """Letter `ch` with its origin at (0, 0), `shift` px into its word, as water. `behind`: the frame under the lyrics in device px, or None when there is none.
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
    for name, value in (("em", em), ("aa", 1.0 / scale), ("t", t % 600.0), ("fill", fill), ("melt", melt), ("shift", shift),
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
