"""«Hardware acceleration» (Auto / GPU / CPU) and the preview's Eco mode: where rendering and encoding run."""
import logging

log = logging.getLogger("marea.accel")  # INFO reaches data/marea.log (see app.main)
MODES = ("auto", "gpu", "cpu")
# Live state for the previews (they outlive any one settings object): Settings sets it on change and app.main at startup.
current = "auto"  # the mode the previews render with
eco = False  # the preview draws every other simulation step (30 fps) while playing; the simulation itself stays at 60 Hz


def set_eco(on: bool):
    global eco
    eco = on


def set_mode(m: str):
    global current
    current = m if m in MODES else "auto"


def mode(settings) -> str:
    m = settings.value("render/accel", "auto")
    return m if m in MODES else "auto"


def prefer_gpu(m: str) -> bool:
    """Everything but «CPU» tries the GPU for the frames."""
    return m != "cpu"


def require_gpu(m: str) -> bool:
    """«GPU» fails loudly when there is no OpenGL 3.3 instead of silently rasterizing on the CPU (about 50x slower)."""
    return m == "gpu"


def backend(m: str, wanted: str) -> str:
    """Encoder backend for a mode: «CPU» forces the software encoders; otherwise the Settings choice ("auto" = best detected GPU)."""
    return "cpu" if m == "cpu" else wanted


def log_startup(settings) -> None:
    """One line in the log with the mode and what this machine can encode on hardware (probes ffmpeg: call it off the UI thread)."""
    from marea.export import ffmpeg
    found = ffmpeg.detect_encoders()
    log.info("hardware acceleration: mode=%s; encoders: %s", mode(settings), "; ".join(f"{b}={','.join(c) or 'none'}" for b, c in found.items()))
