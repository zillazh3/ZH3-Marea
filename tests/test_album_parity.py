"""Standard albums are pixel-identical to the renderer before per-song looks: hashes recorded from that code, never from the new one.

Regenerate only for an intended change of the Standard picture: `.venv/Scripts/python -m tests.test_album_parity`."""
import hashlib
import json
from pathlib import Path

from marea.album.scene import AlbumScene
from marea.demo_cover import demo_cover
from marea.model.cinematic import CinematicConfig
from marea.render.cinematic import probe_video
from marea.sysutil import run_ffmpeg
from tests.test_album_scene import make_album, solid

FIXTURE = Path(__file__).parent / "fixtures" / "album_standard_frames.json"
SIZES = {"portrait": (270, 480), "wide": (480, 270)}
# song 1 alone, the window around the boundary (8 s), and song 2 alone
TIMES = (3000.0, 7250.0, 8000.0, 8600.0, 11000.0)


def hashes(folder: Path) -> dict:
    video = folder / "memory.mp4"
    r = run_ffmpeg(["-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=12", "-c:v", "libx264",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(video)], timeout=120)
    assert r.returncode == 0, r.stderr.decode()
    cinematic = CinematicConfig(enabled=True)
    cinematic.set_primary_video(probe_video(video))
    cinematic.add_interval(0.0, 6000.0, video_start_ms=0.0, video_end_ms=6000.0, fade_in_ms=100.0, fade_out_ms=100.0)
    cover = demo_cover()
    cases = {
        "same_cover": dict(covers={0: cover, 1: cover}),
        "two_covers": dict(covers={0: cover, 1: solid((240, 140, 20))}),
        "cinematic": dict(covers={0: cover, 1: cover}, cinematic={1: cinematic}),
    }
    out = {}
    for case, kw in cases.items():
        for shape, size in SIZES.items():
            scene = AlbumScene(make_album([8000, 8000], **kw), size, transition_ms=2000)
            try:
                for t in TIMES:
                    out[f"{case}/{shape}/{t:.0f}"] = hashlib.sha1(scene.snapshot(t).toarray().tobytes()).hexdigest()
            finally:
                scene.close()
    return out


def test_standard_albums_render_exactly_as_before(tmp_path, qapp):
    want = json.loads(FIXTURE.read_text(encoding="utf-8"))
    got = hashes(tmp_path)
    assert sorted(k for k in want if got.get(k) != want[k]) == [] and got.keys() == want.keys()


if __name__ == "__main__":
    import tempfile

    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication([])
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        FIXTURE.write_text(json.dumps(hashes(Path(tmp)), indent=1) + "\n", encoding="utf-8")
    print(FIXTURE)
