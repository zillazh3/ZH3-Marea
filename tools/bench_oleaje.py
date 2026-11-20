"""Cost of the Oleaje studio's own preview, per preset:  python tools/bench_oleaje.py [--gpu] [--source line|free] [--frames 240] [--song PATH]

Builds the studio page on the demo song, plays the longest sung line (`line`) or a 12-word Free text (`free`) through the same
PreviewWidget the studio uses (glow and bloom on, simulation included) and prints median / p95 render ms per frame and the fps they imply.
`--song PATH` (a .marea.json project or a .ttml file) uses your own song for the `line` source: the line with the most words is picked, which
is the spec's case ("the longest line in the library"); run it on your longest song.
CPU raster by default (what the studio uses); `--gpu` runs the preview on the GL context like the editor. 60 fps needs about 16 ms.
Needs a desktop session for `--gpu`; set QT_QPA_PLATFORM=offscreen for the CPU run on a machine without one.
"""
import argparse
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp(prefix="marea_bench_"))  # never touch the user's presets or overrides

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from marea.kinetic.presets import BUILTIN  # noqa: E402
from marea.ui import theme  # noqa: E402
from marea.ui.window import MainWindow  # noqa: E402

FREE = "la marea sube sin pedir permiso y se lleva todo lo que queda"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gpu", action="store_true")
    ap.add_argument("--source", choices=("line", "free"), default="line")
    ap.add_argument("--frames", type=int, default=240)
    ap.add_argument("--song", help="a .marea.json project or a .ttml file for the line source (default: the demo)")
    a = ap.parse_args()
    app = QApplication([])
    theme.load_fonts()
    theme.apply(app, "dark")
    s = QSettings(str(Path(os.environ["LOCALAPPDATA"]) / "bench.ini"), QSettings.IniFormat)
    s.setValue("experimental/wordfx", True)
    s.setValue("experimental/kinetic", True)
    win = MainWindow(settings=s, mica=False, gpu=a.gpu)
    win.resize(1500, 900)
    win.show()
    win.load_demo()
    win._goto_page(win.page_oleaje)
    pg = win._oleaje
    if a.song:
        from marea.project import load_project_file, project_from_ttml
        path = Path(a.song)
        project = load_project_file(path)[0] if path.suffix == ".json" else project_from_ttml(path)
        pg.get_project = lambda: project
        pg.refresh_song()
    if a.source == "line":
        lyrics = (pg.get_project() or win.editor.project).lyrics
        best = max(range(pg.cmb_line.count()), key=lambda i: len(lyrics.lines[pg.cmb_line.itemData(i)].syllables))
        pg.cmb_line.setCurrentIndex(best)
        line = lyrics.lines[pg.cmb_line.itemData(best)]
        words = sum(s.word_end for s in line.syllables) + 1
        print(f"song: {a.song or 'demo'} | longest line: {words} words, {len(line.text)} characters: {line.text[:70]!r}")
    else:
        pg.cmb_source.setCurrentIndex(1)
        pg.txt_free.setText(FREE)
    pg.load_source()
    pg.cb_reduce.setChecked(False)
    pv = pg.preview
    pv.set_playing(False)
    print(f"{a.source} | {'GPU' if pv.ctx.gpu else 'CPU'} | surface {pv._surface.width()}x{pv._surface.height()} | {len(pg._plan.kinetic)} kinetic words")
    print(f"{'preset':20s} {'median ms':>10s} {'p95 ms':>8s} {'fps(p95)':>9s}")
    for p in BUILTIN:
        if p.params.behavior == "semantic":
            continue
        pg._select(p.id, animate=False)
        pv.seek(0)
        ms = []
        for _ in range(a.frames):
            pv.scene.engine.advance(1 / 60, running=True)
            t0 = time.perf_counter()
            pv._render()
            ms.append((time.perf_counter() - t0) * 1000)
            if pv.scene.engine.t * 1000 >= pv._range[1]:
                pv.seek(0)
        ms.sort()
        med, p95 = statistics.median(ms), ms[int(len(ms) * 0.95) - 1]
        print(f"{p.id:20s} {med:10.1f} {p95:8.1f} {1000 / p95:9.0f}")
    win.close()


if __name__ == "__main__":
    main()
