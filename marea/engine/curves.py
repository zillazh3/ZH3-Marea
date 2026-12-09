"""Curvas del prototipo: bezier CSS, spline cúbica natural (como `cubic-spline`) y las curvas de Spicy Lyrics."""


def clamp01(v):
    return 0.0 if v < 0 else 1.0 if v > 1 else v


def bezier(x1, y1, x2, y2):
    cx = 3 * x1
    bx = 3 * (x2 - x1) - cx
    ax = 1 - cx - bx
    cy = 3 * y1
    by = 3 * (y2 - y1) - cy
    ay = 1 - cy - by

    def f(x):
        if x <= 0:
            return 0.0
        if x >= 1:
            return 1.0
        t = x
        for _ in range(8):
            e = ((ax * t + bx) * t + cx) * t - x
            d = (3 * ax * t + 2 * bx) * t + cx
            if abs(e) < 1e-6 or abs(d) < 1e-6:
                break
            t -= e / d
        return ((ay * clamp01(t) + by) * clamp01(t) + cy) * clamp01(t)

    return f


EASE = bezier(0.25, 0.1, 0.25, 1)  # CSS `ease`
EASE_OUT = bezier(0, 0, 0.58, 1)  # CSS `ease-out`


def spline(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    n = len(xs) - 1
    h = [xs[i + 1] - xs[i] for i in range(n)]
    al, l, mu, z, c = [0.0] * (n + 1), [1.0] * (n + 1), [0.0] * (n + 1), [0.0] * (n + 1), [0.0] * (n + 1)
    b, d = [0.0] * n, [0.0] * n
    for i in range(1, n):
        al[i] = (3 / h[i]) * (ys[i + 1] - ys[i]) - (3 / h[i - 1]) * (ys[i] - ys[i - 1])
    for i in range(1, n):
        l[i] = 2 * (xs[i + 1] - xs[i - 1]) - h[i - 1] * mu[i - 1]
        mu[i] = h[i] / l[i]
        z[i] = (al[i] - h[i - 1] * z[i - 1]) / l[i]
    for j in range(n - 1, -1, -1):
        c[j] = z[j] - mu[j] * c[j + 1]
        b[j] = (ys[j + 1] - ys[j]) / h[j] - (h[j] * (c[j + 1] + 2 * c[j])) / 3
        d[j] = (c[j + 1] - c[j]) / (3 * h[j])

    def f(x):
        x = clamp01(x)
        i = n - 1
        for k in range(n):
            if x <= xs[k + 1]:
                i = k
                break
        dx = x - xs[i]
        return ys[i] + b[i] * dx + c[i] * dx * dx + d[i] * dx * dx * dx

    return f


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def smoothstep(x):
    x = clamp01(x)
    return x * x * (3 - 2 * x)


def smoothstep_range(a, b, x):
    if b <= a:
        return 1.0 if x >= b else 0.0
    return smoothstep((x - a) / (b - a))


# Progreso de la sílaba 0→1 (Spicy Lyrics)
SCALE = spline([(0, 0.95), (0.7, 1.0505), (1, 1)])
YOFF = spline([(0, 0.01), (0.9, -1 / 60), (1, 0)])
GLOW = spline([(0, 0), (0.15, 1), (0.6, 1), (1, 0)])  # prototype shape (pinned by engine_refs.json); the engine uses glow_curve() below
# Progreso de la letra activa en palabras con énfasis
L_SCALE = spline([(0, 0.95), (0.7, 1.175), (1, 1)])
L_YOFF = spline([(0, 0.01), (0.9, -1 / 56), (1, 0)])


# Fill styles ("recorridos"): progress of a syllable's own time 0..1 -> how much of it is filled, given its letter count `n`.
WIPE = bezier(0.3, 0.12, 0.7, 0.88)  # starts and ends at ~40 % of the mean speed, past 1.4x in the middle: each syllable "breathes"
STRIKE = bezier(0.1, 0.75, 0.3, 1)  # most of the syllable fills right at its onset and drags to the end


def letter_steps(x, n):
    """The fill advances letter by letter, each with a short ease; continuous and monotonic."""
    n = max(1, n)
    if x >= 1.0:
        return 1.0
    if x <= 0.0:
        return 0.0
    q = x * n
    i = int(q)
    return (i + smoothstep((q - i) / 0.35)) / n


FILLS = {
    "suave": lambda x, n: x,
    "respiro": lambda x, n: WIPE(x),
    "golpe": lambda x, n: STRIKE(x),
    "letra": letter_steps,
    "pincel": lambda x, n: x,  # same sweep as suave; its look is the soft edge that sharpens as the syllable ends (engine `Word.edge`)
}


def glow_curve(peak_at: float, end_level: float):
    """Glow over the syllable: builds smoothly to 1 at `peak_at` and ends at `end_level` (the engine's glow spring then fades it out).
    Unlike GLOW it does not fall to 0 as the syllable finishes, so a held word keeps building instead of dimming mid-note."""
    f = spline([(0, 0), (peak_at * 0.45, 0.5), (peak_at, 1), (1, end_level)])
    return lambda x: min(1.0, f(x))
