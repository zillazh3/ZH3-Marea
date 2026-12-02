"""`ZH3 Marea.exe --selftest`: exporta un clip de 1 s por el mismo camino que la app (proceso aparte, GPU, ffmpeg) y deja el
resultado en data/selftest.txt. Sirve para comprobar el .exe en un equipo limpio sin abrir la ventana."""
import multiprocessing as mp
import queue
import time
from pathlib import Path

from marea.demo_cover import demo_cover
from marea.demo_song import exact_lyrics
from marea.export.job import ExportJob, worker_main
from marea.paths import app_data


def run() -> int:
    out = app_data() / "selftest.mp4"
    out.unlink(missing_ok=True)
    start = exact_lyrics().lines[0].start
    job = ExportJob(exact_lyrics(), bytes(demo_cover(256).encodeToData()), out, start, start + 1000)
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    p = ctx.Process(target=worker_main, args=(job, q, ctx.Event()))
    p.start()
    result, msg = "sin respuesta", ("error", "crashed", "")
    deadline = time.monotonic() + 120.0
    while time.monotonic() < deadline:
        try:
            msg = q.get(timeout=0.5)
        except queue.Empty:
            if not p.is_alive():
                result = f"worker exited unexpectedly (code={p.exitcode})"
                break
            continue
        if msg[0] != "progress":
            result = msg[1] if msg[0] == "done" else f"{msg[0]}: {msg[1:]}"
            break
    else:
        p.terminate()
        result = "timeout"
    p.join(10)
    ok = msg[0] == "done" and out.is_file() and out.stat().st_size > 10_000
    extra = []
    try:  # lo que el .exe necesita aparte del render: credenciales y captura de audio
        import keyring
        from marea.audio.loopback import list_capture_devices
        keyring.get_password("ZH3 Marea", "selftest")
        extra += [f"keyring: {type(keyring.get_keyring()).__name__}", f"dispositivos de captura: {len(list_capture_devices())}"]
        from marea.export.ffmpeg import alpha_encoders
        alpha = alpha_encoders()
        extra.append("alfa: " + ", ".join(f"{k}={'ok' if v else 'FALTA'}" for k, v in alpha.items()))
        ok = ok and all(alpha.values())
        from marea import i18n  # the bundled catalogs must be in the build: each locale loads and resolves a real key
        loaded = {c: i18n.catalog(c).get("settings.language.title") for c in i18n.SUPPORTED}
        extra.append("idiomas: " + ", ".join(f"{c}={'ok' if v else 'FALTA'}" for c, v in loaded.items()))
        ok = ok and all(loaded.values())
        import skia  # Pliegue reads the font's kerning tables through fontTools, which loads them by name
        from marea.model.pliegue import PliegueOptions
        from marea.render.pliegue import PliegueRenderer
        renderer = PliegueRenderer(exact_lyrics(), (270, 480), PliegueOptions())
        renderer.draw(skia.Surface(270, 480).getCanvas(), start / 1000 + 0.5)
        kerned = renderer.kerning.pair(*renderer.fonts.font(100).textToGlyphs("AV")) < 0
        extra.append("pliegue: " + ("ok" if kerned else "FALTA kerning"))
        ok = ok and kerned
    except Exception as e:
        ok = False
        extra.append(f"FALLO {type(e).__name__}: {e}")
    size = out.stat().st_size if out.is_file() else 0
    (app_data() / "selftest.txt").write_text("\n".join(["OK" if ok else "FALLO", result, f"{size} bytes", *extra]) + "\n",
                                             encoding="utf-8")
    return 0 if ok else 1
