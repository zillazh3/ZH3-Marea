"""How loud the song is over time (0..1), plus the spans where it is loud and the moments where it jumps up.

One curve feeds the sky, the glitch and the echo, so they all rise and fall together. Pure numpy and deterministic: the same
plan and lyrics always give the same curve. Without local audio the curve is estimated from how dense the lyrics are.
"""
import numpy as np

RATE = 20.0  # curve samples per second
ENTER, LEAVE = 0.62, 0.45  # hysteresis thresholds of a loud span
MIN_SPAN_S, MERGE_GAP_S, HOLD_S = 1.5, 1.5, 1.0
RISE_DELTA, RISE_WITHIN_S, RISE_LEVEL, RISE_MERGE_S = 0.25, 1.5, 0.6, 6.0


def _smooth(values, seconds):
    n = max(1, int(round(seconds * RATE)))
    if n == 1 or len(values) == 0:
        return values
    pad = np.pad(values, (n // 2, n - 1 - n // 2), mode="edge")
    return np.convolve(pad, np.ones(n) / n, mode="valid")


def _normalize(values):
    if len(values) == 0:
        return values
    lo, hi = np.percentile(values, 10), np.percentile(values, 95)
    return np.clip((values - lo) / max(hi - lo, 0.5), 0.0, 1.0)  # min range: a sparse blip must not stretch to full scale


class Intensity:
    """`curve` is sampled at RATE Hz from song second 0; `source` is "audio" or "lyrics" (an estimate)."""

    def __init__(self, curve, source):
        self.curve = np.asarray(curve, dtype=np.float32)
        self.source = source
        self._spans = self._rises = None

    @classmethod
    def build(cls, plan, lyrics):
        end = max((line.end for line in lyrics.lines), default=0) / 1000.0 + 2.0
        n = max(2, int(end * RATE) + 1)
        rms = getattr(plan, "rms", None)
        if rms is not None and len(rms):
            rate = float(plan.rms_rate)
            offset = getattr(plan, "audio_offset_ms", 0.0) / 1000.0
            idx = np.clip(((np.arange(n) / RATE + offset) * rate).astype(int), 0, len(rms) - 1)
            span = max(1, int(rate / RATE))
            # block mean around each sample: a plain index would alias the 100 Hz detail into the 20 Hz curve
            cum = np.concatenate(([0.0], np.cumsum(np.asarray(rms, dtype=np.float64))))
            lo, hi = np.clip(idx - span // 2, 0, len(rms)), np.clip(idx + (span + 1) // 2, 0, len(rms))
            raw = (cum[hi] - cum[lo]) / np.maximum(hi - lo, 1)
            return cls(_normalize(_smooth(raw, 1.2)), "audio")
        density = np.zeros(n)
        for line in lyrics.lines:
            for syl in line.syllables:
                density[min(n - 1, max(0, int(syl.begin / 1000.0 * RATE)))] += RATE
        return cls(_normalize(_smooth(density, 3.0)), "lyrics")

    @property
    def duration(self):
        return len(self.curve) / RATE

    def at(self, t):
        if len(self.curve) == 0:
            return 0.5
        x = min(max(t * RATE, 0.0), len(self.curve) - 1.0)
        i = int(x)
        j = min(i + 1, len(self.curve) - 1)
        return float(self.curve[i] + (self.curve[j] - self.curve[i]) * (x - i))

    def spans(self):
        """Loud stretches as (start_s, end_s, amount): entered above ENTER, left below LEAVE, each for at least HOLD_S."""
        if self._spans is None:
            self._spans = self._find_spans()
        return self._spans

    def _find_spans(self):
        hold = int(HOLD_S * RATE)
        raw, start, quiet, on = [], 0, 0, False
        for i, v in enumerate(self.curve):
            if not on:
                quiet = quiet + 1 if v >= ENTER else 0
                if quiet >= hold:
                    on, start, quiet = True, i - hold + 1, 0
            else:
                quiet = quiet + 1 if v < LEAVE else 0
                if quiet >= hold:
                    raw.append((start, i - hold + 1))
                    on, quiet = False, 0
        if on:
            raw.append((start, len(self.curve)))
        merged = []
        for a, b in raw:
            if merged and (a - merged[-1][1]) / RATE < MERGE_GAP_S:
                merged[-1] = (merged[-1][0], b)
            else:
                merged.append((a, b))
        out = []
        for a, b in merged:
            if (b - a) / RATE >= MIN_SPAN_S:
                mean = float(self.curve[a:b].mean())
                out.append((a / RATE, b / RATE, round(0.35 + 0.65 * min(1.0, max(0.0, (mean - ENTER) / (1 - ENTER) + 0.2)), 3)))
        return tuple(out)

    def rises(self):
        """Seconds where the song jumps up: the curve climbs RISE_DELTA within RISE_WITHIN_S and ends above RISE_LEVEL."""
        if self._rises is None:
            win = int(RISE_WITHIN_S * RATE)
            found = []
            for i in range(len(self.curve) - 1):
                j = min(len(self.curve) - 1, i + win)
                peak = i + int(np.argmax(self.curve[i:j + 1]))
                if self.curve[peak] >= RISE_LEVEL and self.curve[peak] - self.curve[i] >= RISE_DELTA:
                    t = i / RATE
                    if not found or t - found[-1] >= RISE_MERGE_S:
                        found.append(t)
            self._rises = tuple(found)
        return self._rises
