# Performance baseline

Measured with `tools/bench_render.py` (render + piped encode on the demo song, word FX on). Reproduce:

```
python tools/bench_render.py --size 1080x1920 --seconds 30 --wordfx --normal-only --encoder nvenc --no-render-only --repeat 3
python tools/bench_render.py --size 1080x1920 --seconds 30 --wordfx --normal-only --encoder none --repeat 3     # render only
python tools/bench_render.py --size 1080x1920 --seconds 10 --wordfx --normal-only --encoder nvenc --profile    # cProfile top 25
```

Machine: Ryzen 7 5700 (8 cores / 16 threads), RTX 5060, Windows 11, ffmpeg 9.0.2 (Gyan full). Branch `feat/v0.2.0`.

How to read the numbers:

- **CPU s/s** = CPU-seconds spent per second of video. 1.0 is one full core. The machine has 16 threads, so 1.0 ≈ 6 % of the whole CPU.
- Python CPU is `time.process_time()` of the render process. ffmpeg CPU is the child's user+kernel time (`GetProcessTimes`).
- GPU % and NVENC % are means of `nvidia-smi` samples every 250 ms. The GPU is shared with other apps (Parsec, Discord, the NVIDIA overlay). A first run showed NVENC at 20-38 % in runs that do not use it, so every case is run 3 times and the median is kept. NVENC reads 0.0 % on the x264 and render-only runs in the table below.
- The pipeline matches the app: the render thread feeds a writer thread through a queue of 3 (`export/job.py`).
- Frame time is the median over the run. `draw` = engine-driven skia calls on the render thread. `read` = GPU flush + readback, so it includes the GPU wait.

## Baseline (before any change)

30 s clip, 60 fps, word FX on, medians of 3 runs.

| Case | Export time | fps (x realtime) | Python CPU s/s | ffmpeg CPU s/s | Total CPU s/s (% of 16 threads) | GPU % | NVENC % | draw ms | read ms |
|---|---|---|---|---|---|---|---|---|---|
| 1080x1920, NVENC h264 | 27.8 s | 64.7 (1.08x) | 1.03 | 0.71 | 1.74 (10.9 %) | 20.8 | 21.5 | 9.9 | 4.0 |
| 1080x1920, x264 slow crf16 | 33.2 s | 54.3 (0.90x) | 1.18 | 4.80 | 5.98 (37.4 %) | 14.2 | 0.0 | 12.1 | 4.6 |
| 1920x1080, NVENC h264 | 28.5 s | 63.3 (1.05x) | 1.05 | 0.90 | 1.95 (12.2 %) | 18.9 | 21.9 | 10.4 | 3.8 |
| 1920x1080, x264 slow crf16 | 32.6 s | 55.3 (0.92x) | 1.20 | 4.53 | 5.73 (35.8 %) | 14.3 | 0.0 | 12.4 | 4.3 |
| 1080x1920, render only (no encode) | 21.5 s | 83.8 (1.40x) | 0.79 | n/a | 0.79 (4.9 %) | 20.0 | 0.0 | 7.5 | 3.8 |
| 540x960, render only (preview proxy size) | 12.7 s for 20 s | 94.2 (1.57x) | 0.65 | n/a | 0.65 (4.1 %) | 12.0 | 0.0 | 7.8 | 2.4 |

Sim (engine step) is 0.3-0.4 ms per frame in every case.

Not measured: the preview widget itself under Qt (`--preview` from the plan is not built). The 540x960 row is the same loop at the preview's proxy size, so it leaves out the QImage blit, the audio callback and Qt event overhead. Cinematic (video) background and the Album mode were not benchmarked in this pass.

## What the numbers say

1. **The GPU is not the limit, and shader work is not what costs CPU.** The GPU sits at 12-21 %. `draw` costs about the same at 540x960 (7.8 ms) as at 1080x1920 (7.5 ms), so it does not scale with pixels. It is Python and skia-python call overhead on one thread.
2. **NVENC already removed most of the encode cost.** x264 slow uses 4.5-4.8 CPU-s/s; NVENC uses 0.7-0.9. Total CPU with NVENC is about 11 % of the machine, against 37 % with x264.
3. **The export is bound by one Python thread**, not by the encoder. Render-only tops out at about 84 fps, and with encode it is 63-65 fps, which is only about 5-8 % above realtime on NVENC.

## Measured CPU hotspots

From cProfile (10 s, 1080x1920, word FX, NVENC; 600 frames). cProfile does not see time inside skia methods, so this ranks the Python side only.

| # | Hotspot | Evidence |
|---|---|---|
| 1 | **Word FX letter state in pure Python**: `wordfx/anim.py` `word_letter_states` -> `_letter_state_with_ctx` -> `envelope.sample_envelope` | 2.1 s cumulative of 4.0 s profiled Python, about 3.5 ms per frame. 17,144 `word_letter_states` calls (28 per frame) and 63,526 `_letter_state_with_ctx` calls (106 per frame). `sample_envelope` alone is 1.0 s. |
| 2 | **Engine step**: `engine.advance` / `_frame` / `_render_line` / `_springs` | 0.48 s cumulative (0.8 ms per frame). Smaller, but the golden tests pin its output. |
| 3 | **Per-frame allocations in the draw path**: `scene._wipe` + `skia.MakeLinear`; `render._argb`; particles | `_wipe` 0.13 s (3,821 `MakeLinear` calls); `_argb` 0.22 s over 79,581 calls; `particles` 0.16 s. |
| 4 | **ffmpeg child with NVENC**: RGBA -> YUV conversion (swscale) plus driver work | 0.71-0.90 CPU-s/s with NVENC. This is the only non-Python CPU item left on the NVENC path. |
| 5 | **Synchronous GPU readback**: `GpuContext.read_rgba` | 3.8-4.6 ms per frame (about a third of the single-thread frame time), 8 MB per frame at 1080x1920. |
| 6 | **Pipe write**: 8 MB RGBA per frame, 500 MB/s at 60 fps | Python CPU is 1.03 with encode against 0.79 render-only, so about 0.24 core. |

Items from the code reading that this run did **not** confirm as hot: the backdrop probe (`_backdrop`), per-frame `skia.Paint` allocations outside `_wipe`, and the album's cover-key hashing and preview re-decode. They stay in the plan only if a profile shows them.

## After each step

Filled in as the steps land.

| Step | Case | Export time | Python CPU s/s | ffmpeg CPU s/s | GPU % | NVENC % | frame ms (draw / read) |
|---|---|---|---|---|---|---|---|
| baseline | 1080x1920 NVENC | 27.8 s | 1.03 | 0.71 | 20.8 | 21.5 | 9.9 / 4.0 |
