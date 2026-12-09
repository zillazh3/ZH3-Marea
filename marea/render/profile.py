"""Layout profile per aspect ratio: where the lyric stage, cover header, watermark and safe areas sit (all in canvas px).

`portrait` keeps the original 9:16 expressions bit for bit. `square` shares them but drops TikTok's safe zone;
`wide` is a split layout (big cover and title on the left, lyrics on the right), like a desktop player.
"""
from dataclasses import dataclass

WM_BASELINE = 0.835  # above the bottom 15 % that TikTok's interface covers
WM_RIGHT_MARGIN = 0.17  # fraction of `ref` kept free on the right (TikTok's button column)


@dataclass(frozen=True)
class Profile:
    name: str  # "portrait" | "square" | "wide"
    ref: float  # reference length: font size and header geometry scale with it
    stage: tuple[float, float, float, float]  # lyric block x, y, w, h
    cover: tuple[float, float, float]  # cover x, y, side
    header: str  # "row": title and artist beside the cover | "stack": below it | "none"
    wm_base: float  # watermark baseline y
    wm_left: float  # x of the watermark when it sits on the left
    wm_right: float  # right edge of the watermark when it sits on the right
    probe: tuple[int, int]  # size of the background thumbnail averaged under effect words
    align: float | None = None  # vertical anchor of the active line (None: the engine's default)


def profile_for(w: int, h: int, band: str | None = None) -> Profile:
    """`band` ("bottom" | "top"): lyrics only, in a strip, to lay over gameplay footage."""
    ref = min(w, 0.8 * h)
    aspect = w / h
    if band is not None:
        tall = aspect <= 0.75  # TikTok's interface covers the top and bottom of a 9:16 frame
        top = (0.10 if tall else 0.04) if band == "top" else (0.57 if tall else 0.70)
        left = 0.05 * w
        if band == "top":
            wm_base = (WM_BASELINE if tall else 0.94) * h
        else:
            wm_base = (0.09 if tall else 0.07) * h
        return Profile("band", ref, (left, top * h, 0.90 * w, 0.26 * h), (left, top * h, 1.0), "none",
                       wm_base=wm_base, wm_left=left,
                       wm_right=w - WM_RIGHT_MARGIN * ref if tall else 0.95 * w,
                       probe=(56, 32) if aspect > 1.3 else (40, 40) if not tall else (32, 56), align=0.4)
    if aspect > 1.3:
        cs = min(0.5 * h, 0.34 * w)
        cx = 0.07 * w
        return Profile("wide", ref, (0.5 * w, 0.10 * h, 0.44 * w, 0.80 * h), (cx, 0.17 * h, cs), "stack",
                       wm_base=0.94 * h, wm_left=cx, wm_right=0.96 * w, probe=(56, 32), align=0.5)
    stage_w = min(0.94 * w, 1.2 * h)  # a centred column when the canvas is wider than tall
    left = (w - stage_w) / 2
    cs = 0.14 * ref
    cover = (left + 0.04 * ref, 0.06 * h, cs)
    stage = (left, 0.16 * h, stage_w, 0.72 * h)
    if aspect > 0.75:
        return Profile("square", ref, stage, cover, "row", wm_base=0.94 * h, wm_left=left + 0.04 * ref,
                       wm_right=0.95 * w, probe=(40, 40))
    return Profile("portrait", ref, stage, cover, "row", wm_base=WM_BASELINE * h, wm_left=left + 0.04 * ref,
                   wm_right=w - WM_RIGHT_MARGIN * ref, probe=(32, 56))
