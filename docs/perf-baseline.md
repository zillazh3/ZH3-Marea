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

### Step 2: RGB -> yuv420p on the GPU (`GpuContext.read_yuv420`)

One skia `RuntimeEffect` pass renders BT.709 limited-range planar yuv420p into an A8 surface of W x 1.5H, read back with a single `readPixels`. ffmpeg gets `-pix_fmt yuv420p` raw frames and does no conversion (`setparams` only labels them BT.709/tv). The readback is 1.5 B/px instead of 4. MP4 only; WebM, ProRes and PNG keep the RGBA path.

**Timing.** The machine was busy with VRChat (about 2.7 cores and the GPU) during these runs, so absolute fps is far below the clean baseline above. The comparison is therefore an interleaved A/B: RGBA and YUV alternate, 4 rounds, 20 s clips, 1080x1920, word FX, NVENC h264. Same load for both.

| Path | fps (4 rounds) | Python CPU s/s | ffmpeg CPU s/s | Total CPU s/s |
|---|---|---|---|---|
| RGBA + swscale (before) | 39.9 (38.9-40.2) | 1.70 | 0.90 | 2.60 |
| yuv420p from the GPU (after) | 44.1 (43.2-47.5) | 1.40 | 0.19 | **1.59 (-39 %)** |

Every one of the 4 rounds moved the same way (ffmpeg 0.87-1.01 before, 0.17-0.20 after). Under no load the baseline table above is the reference; a clean-machine rerun of the after case is still pending, so do not read the 1080x1920 rows above against these.

**Visual parity.** Frames 30, 300, 600, 900, 1200 and 1500 decoded from the exported MP4s, before vs after, in all four cases (1080x1920 and 1920x1080, NVENC and x264):

| Case | PSNR (min of 6 frames) | Mean abs diff | Max diff |
|---|---|---|---|
| 1080x1920 NVENC | 48.4 dB | 0.41 | 15 |
| 1920x1080 NVENC | 48.7 dB | 0.39 | 13 |
| 1080x1920 x264 | 48.6 dB | 0.40 | 55 |
| 1920x1080 x264 | 48.6 dB | 0.37 | 39 |

There is no global colour shift (mean signed difference per channel within +-0.25). The differences are at hard coloured edges, because ffmpeg's swscale filters chroma with a bicubic kernel and the shader uses a 2x2 box. Luma matches swscale to within 1 level. This is under the 50 dB target set in the plan; the max-diff pixels are isolated edge pixels (0.06 % of pixels differ by more than 8 levels).

Two things this step found and fixed on the way:

- Feeding unlabelled yuv420p to ffmpeg with `-colorspace bt709 -color_range tv` made ffmpeg convert it from an assumed BT.601. That showed up as a 32 dB mismatch and a green/blue shift, and it also cost ffmpeg 0.85 CPU-s/s of pointless conversion. `setparams` fixes both.
- skia-python's `Image.toarray` on an A8 surface takes 35 ms per frame; `Surface.readPixels` into a preallocated array takes about 2 ms.

| Step | Case | Export time | Python CPU s/s | ffmpeg CPU s/s | GPU % | NVENC % | frame ms (draw / read) |
|---|---|---|---|---|---|---|---|
| baseline | 1080x1920 NVENC | 27.8 s | 1.03 | 0.71 | 20.8 | 21.5 | 9.9 / 4.0 |
| step 2 (A/B, loaded machine) | 1080x1920 NVENC | n/a (see A/B above) | 1.40 vs 1.70 | 0.19 vs 0.90 | n/a | n/a | n/a |

### Step 3: trimming the Python hot path (no change)

The profile points at `word_letter_states` (106 letter states per frame, each from a different envelope sample). The one exact cut I found was to skip evaluating ghost-trail letters that are never drawn. Counted over 600 frames of the demo, it removed **0** of the 63,509 `_letter_state_with_ctx` calls (every letter of a word with a trail is already sung when its ghosts are drawn), so I reverted it instead of keeping dead code. The rest is inherent per-letter work and the golden tests pin its output, so nothing else was changed here. The measured per-frame `draw` time (7.5 ms, the same at 540x960) is skia-python call overhead on one thread and cannot be moved to the GPU.

### Steps 4 and 5: preview and settings

- **Hardware acceleration** (Settings, Export card): Automatic (default), GPU or CPU only. Automatic is the previous behaviour (GPU with a CPU raster fallback, best detected encoder). GPU makes a missing OpenGL 3.3 an error for exports instead of a silent 50x slower CPU raster (the preview still opens, on the CPU). CPU only forces the CPU raster and the software encoder. It applies to the preview, the Editor export and the Album export. The choice is logged to `marea.log` (`marea.accel` logger): the mode and the encoders found at startup, the render context of each preview, and the encoder of each export.
- **Transparent exports** (WebM VP9, ProRes 4444, PNG sequence) always use the CPU encoders because NVENC cannot encode alpha; the Settings note and the tooltip of those targets in the Editor say so, in English and Spanish.
- **Preview Eco** (Settings): while playing, the preview draws every other 60 Hz simulation step (30 fps on screen). The simulation and the audio sync still run at 60 Hz, so lyrics stay frame-accurate; paused and scrubbing still draw every step. From the measured stage times at 540x960 (sim 0.3 ms, draw 7.8 ms, read 2.4 ms) this should roughly halve the preview's CPU, from about 10.5 ms of every 16.7 ms to about 5.4 ms. That is an estimate from the benchmark's stage times, not a measurement of the widget.
- The 700 ms presets "modified" poll now only runs while the Editor is visible. The 8 ms preview timer stays: a 16 ms timer makes the scroll stutter (see the comment on `TICK_MS`), and each idle wake-up costs microseconds. Minimizing the window already stops playback through `hideEvent`.
- A preview-resolution toggle was not added: `draw` costs the same at 540x960 as at 1080x1920, so lowering the resolution would save little CPU. Eco saves more.

### Preview from the GL texture

Measured on the same machine (Ryzen 7 5700, RTX 5060) with the real window (1400x1000, preview 644x710, 540x960 proxy, demo project, 8 s of playback after 1.5 s of warm-up, two runs each):

| Display path | render + readback | paint | UI thread per frame |
|---|---|---|---|
| CPU copy (`read_rgba` + `QImage` + `QPainter.drawImage`; `MAREA_PREVIEW_GL=0`) | 4.6 ms | 0.75 ms | 5.3-5.4 ms |
| GL texture (`GpuContext.texture_of` + `QOpenGLTextureBlitter`) | 3.9-4.2 ms | 0.41-0.43 ms | 4.3-4.5 ms |

About 0.9 ms (17-20 %) less UI-thread time per frame: the 2.4 ms readback is replaced by a `glFinish`-style sync of the shared texture, and the scaling happens on the GPU. The render itself (about 4 ms, Python-side drawing) is unchanged, so this is a smaller win than the readback alone suggested. Measured with `tools/bench_preview.py` (timing around `PreviewWidget._render` and the paint functions), not with the F3 overlay.

## Second pass: every lyric style (feat/kinetic-oleaje)

Same machine. New bench flags: `bench_render.py --style standard|chroma|pliegue` (chroma has atmosphere, aurora, VHS and a glitch span on; `--dump` with `--encoder none` saves lossless frames) and `bench_preview.py --mica --style ...`.

### Baseline, export 1080x1920 NVENC, word FX, 10 s

| Case | fps | draw / read ms | Python CPU s/s |
|---|---|---|---|
| standard | 59.2 | 10.5 / 4.8 | 1.00 |
| chroma | 76.2 | 7.3 / 3.7 | 0.76 |
| pliegue | 61.7 | 8.5 / 5.7 | 1.05 |
| standard + cinematic video | 21.2 | 17.7 / 5.8 | 2.44 |

### Baseline, playing preview (UI thread ms per frame)

| Style | Mica off (GL texture) | Mica on (CPU copy, the shipped default) |
|---|---|---|
| standard | 5.0 | 6.2 |
| chroma | 4.1 | 5.9 |
| pliegue | 10.8 | 11.7 |

The earlier "preview from the GL texture" numbers were taken with `mica=False`; with Mica on (default on Windows 11) the preview copies every frame through the CPU. Settings now has a **Mica transparency** switch (default on, applies on restart).

### Ledger

| Idea | Result (540x960 render only) | Verdict | Why |
|---|---|---|---|
| Pliegue: one Oleaje sample per group per frame instead of per word | 72.9 -> 84.1 fps (kinetic `falling-apart`) | kept | pixel-identical |
| Aurora strip on a GPU surface instead of CPU raster + upload | 129 -> 143 fps (chroma), draw 3.9 -> 3.1 ms | kept | PSNR 55-58 dB, max diff 4 |
| Aurora strip drawn back at the height it was rasterised for (`top` was overwritten inside the loop) | visual fix | kept | the aurora moves up to where it was designed |
| Loop preview honours Eco | halves loop preview renders in Eco | kept | |
| Bounded `saveLayer` for fractured WordFX letters | 0.59 -> 0.39 ms per 12-letter word | not done | only while the effect runs; not worth a visual-parity risk |
| Int packing instead of `skia.ColorSetARGB` in atmosphere | 595 -> 270 ns, about 0.05 ms per frame | not done | inside noise |
| Skip the line engine in Chroma / Pliegue | up to about 0.3 ms per frame | not done | engine clock is shared when switching modes |

Pliegue's remaining cost is the paper itself: about 100 `drawPath` calls per frame on the folding panels. Making it cheaper means caching panels as textures, which changes how ink and folds are composited.

### Export and Lab ledger (second pass, 1080x1920 NVENC, word FX, 10 s)

Baseline of this session: standard 72.5 fps, standard + cinematic video 25.0 fps.

| Idea | Result | Verdict | Why |
|---|---|---|---|
| Video decode reads each frame into its own buffer instead of `communicate()` + slicing | cinematic 25.0 -> 30.1 fps, Python 2.11 -> 1.62 CPU s/s | kept | frames byte-identical; also lighter in preview |
| Export prefetches the next chunk on a worker | 30.1 -> 30.5 fps | reverted | a chunk takes 0.4 s alone but 1.35 s while rendering, so the wait stays about the same, at +200 MB RAM |
| Larger pipe, `-avioflags direct`, shorter GIL switch interval, local TCP socket (one `recv` per chunk) | 30.3-31.5 fps | not done | no real change: the cost is moving 8 MB per frame between processes while rendering |
| UCRT `fread` of a whole chunk | 12.5 fps | reverted | far slower |
| `readPixels` instead of `toarray` for RGBA readback | 2.12 -> 2.00 ms | not done | inside noise |
| Album chunks: writer thread with a queue of 3 | 108 -> 116 fps (3 x 10 s, 1 or 2 workers) | kept | |
| Album default workers | 2 workers = 1 worker on this machine | unchanged | short bench only |
| Lab: vectorised pitch peak picking | 1.20 -> 0.90 s per 4 min stem | kept | bit-identical |

**Not done (user's call, 2026-12-07), the big export win:** with video frames served for free the cinematic export reaches 47.8 fps. A yuv420p chunk transfers in about 0.25 s while rendering (RGBA: 1.35 s), so decoding yuv420p ahead and converting in SkSL should get close to that. It adds a colour path, so it needs the PSNR >= 48 dB parity gate; `contain` fit and CPU rendering would stay on RGBA.

