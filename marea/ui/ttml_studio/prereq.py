"""What the Studio needs on disk before it can transcribe or sync: the sidecar environment, models and optional separators."""
from pathlib import Path

from marea.i18n import t
from marea.lab import env
from marea.ui import lang
from marea.ui.lab.settings_panel import COMPONENTS


def lab_root(settings) -> Path:
    return env.lab_root(settings)


def layer_problem(root: Path, vocals_given: bool = False) -> str | None:
    """Describe missing optional lead/backing assets without loading models or using the network."""
    missing = []
    if not env.separation_installed(root):
        missing.append(lang.t("lab.layerMissing.package"))
    wanted = (("lab.layerMissing.karaokeModel", env.KARAOKE_MODEL),) if vocals_given else (
        ("lab.layerMissing.vocalModel", env.SEPARATION_MODEL), ("lab.layerMissing.karaokeModel", env.KARAOKE_MODEL))
    for key, filename in wanted:  # an all-vocals file the user brings replaces the vocal-isolation model
        if not env.separator_model_ready(root, filename):
            missing.append(lang.t(key, filename=filename))
    if missing:
        return lang.t("lab.layerMissing.summary", items=", ".join(missing), folder=root / "separator-models")
    return None


def prerequisites(root: Path, *, lang: str, separate: bool, audio: Path | None, asr: bool = False, karaoke: bool = False,
                  stems: str = "") -> str | None:
    """What is missing to sync or transcribe, in words (None = ready). `stems` is "", "split" (lead+backing) or "vocals".
    Reads the disk only. Stems the user already separated replace the separation models they would have needed."""
    if audio is None or not audio.exists():
        return t("lab.prereq.audio")
    if not env.is_installed(root):
        return t("lab.prereq.env")
    if not lang and not asr:
        return t("lab.prereq.lang")
    for _, kind, ident, _cmd, params, _size in COMPONENTS:
        wanted = (kind == "hf" and params.get("lang") == lang and not asr) or (asr and ident.endswith("large-v3-turbo"))
        if wanted and not env.hf_model_ready(root, ident):
            return t("lab.prereq.modelAsr") if asr else t("lab.prereq.modelAlign", language=lang)
    if karaoke and stems != "split" and (problem := layer_problem(root, stems == "vocals")):
        return problem + " " + t("lab.prereq.karaokeHint")
    if separate and not stems and not (env.separation_installed(root) and env.separator_model_ready(root)):
        return t("lab.prereq.separation")
    return None
