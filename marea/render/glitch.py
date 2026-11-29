"""Glitch distortion for the Chroma lyrics: short bursts of sliced, shifted and colour-split copies of the lyric picture.

Pure functions of (seed, timestamp): a burst schedule on a fixed 0.25 s grid and a band layout re-rolled at 24 Hz inside a burst.
"""
import skia

from marea.wordfx.anim import hash01

WINDOW_S = 0.25
RATE = 24
GHOSTS = ((255, 50, 90), (40, 220, 255))  # the classic red/cyan channel split


def burst_frame(seed, t, amount, energy):
    """The 24 Hz frame index while a burst runs at `t`, else None. More energy and a higher amount mean more bursts."""
    window = int(t // WINDOW_S)
    if hash01(seed, 301, window) >= min(0.95, (0.12 + 0.5 * amount) * (0.6 + 0.8 * min(1.0, energy))):
        return None
    start = hash01(seed, 302, window) * 0.5 * WINDOW_S
    length = (0.4 + 0.6 * hash01(seed, 303, window)) * WINDOW_S
    local = t - window * WINDOW_S
    return int(t * RATE) if start <= local < start + length else None


def layout(size, band_area, seed, frame, amount):
    """(bands, ghost offset px, dim) of one glitch frame. A band is (top, bottom, sideways shift px); `dim` < 1 now and then drops a frame."""
    w = size[0]
    y0, y1 = band_area
    bands = []
    for k in range(3 + int(4 * amount * hash01(seed, 310, frame))):
        height = (0.03 + 0.10 * hash01(seed, 312, frame, k)) * (y1 - y0)
        top = y0 + hash01(seed, 311, frame, k) * (y1 - y0 - height)
        shift = (hash01(seed, 313, frame, k) - 0.5) * 2 * (0.02 + 0.08 * amount) * w
        bands.append((top, top + height, shift))
    offset = (0.004 + 0.016 * amount) * w * (0.5 + hash01(seed, 320, frame))
    return bands, offset, 0.55 if hash01(seed, 330, frame) < 0.25 * amount else 1.0


def compose(canvas, picture, width, bands):
    """The lyric `picture` with a few horizontal bands cut out and torn sideways. No layers: only clipped picture replays."""
    canvas.save()
    for top, bottom, _ in bands:
        canvas.clipRect(skia.Rect.MakeLTRB(0, top, width, bottom), skia.ClipOp.kDifference)
    canvas.drawPicture(picture)
    canvas.restore()
    for top, bottom, shift in bands:
        canvas.save()
        canvas.clipRect(skia.Rect.MakeLTRB(0, top, width, bottom))
        canvas.translate(shift, 0)
        canvas.drawPicture(picture)
        canvas.restore()
