# Album module + 16:9 / 1:1 aspect ratios - task list

Plan: `C:\Users\thezi\.claude\plans\pasted-content-id-b185-i-want-groovy-seal.md` (approved).
Test command: `.venv/Scripts/python -m pytest tests/test_render.py tests/test_engine_golden.py tests/test_watermark.py tests/test_ui.py tests/test_i18n.py tests/test_i18n_ui.py`
Known baseline failures: ffmpeg export tests, `tests/test_vocal_ui.py`.

## Phase 0 - Baseline and spikes
- [x] `tools/bench_render.py` (demo song, normal + cinematic, render only and render + encode)
- [x] Baseline, RTX 5060, NVENC, 10 s of demo song at 60 fps, serial render then encode (before any change):

  | size | mode | render only | render + nvenc |
  |------|------|-------------|----------------|
  | 1080x1920 | normal | 116.4 fps (1.94x) | 68.4 fps (1.14x) |
  | 1080x1920 | cinematic | 25.9 fps (0.43x) | 22.7 fps (0.38x) |
  | 1920x1080 | normal | 120.1 fps (2.00x) | 69.2 fps (1.15x) |
  | 1920x1080 | cinematic | 29.1 fps (0.49x) | 25.8 fps (0.43x) |

  The bench encodes serially; `run_export` overlaps render and encode in threads, so real export is faster than "render + nvenc" here.
  Cinematic is ~4.5x slower than normal: this is why parallel chunk workers matter for albums.
- [x] Spike 1, chunk seam: a chunk started with `warmup(t, dt, 3000)` equals the continuous run bit for bit in 8 of 10 probes
  (frames 60..1800); in the other 2, <= 0.04 % of pixels differ (mean < 0.02). Decision: keep the 3 s preroll and a fixed chunk grid.
- [x] Spike 2, OKLab mix as an SkSL runtime shader: works on CPU raster and GPU with identical output; red->blue midpoint
  (135,80,144) vs sRGB lerp (125,45,130). 2.9 ms per 1080x1920 mix including readback. skia-python quirk: children must be
  `SpanRuntimeEffectChildPtr(VectorRuntimeEffectChildPtr([...]))` and the vector must outlive the span.
- [x] Spike 3, ffmpeg gapless decode of split sine (non frame aligned cut): m4a exact (edit list), opus +-1 sample (48 kHz rounding),
  mp3 +32 samples on the second part (<1 ms). Lossy sources are not always sample exact, so the timing table must come from
  the decoded sample counts, never from metadata durations. Lossy warning stays.

## Phase 1 - Aspect ratios (whole app)
- [x] `render/profile.py` + `Scene` uses it (stage, cover, header row/stack, watermark safe areas, probe size, `Engine.align` override). Portrait frames
  verified bit-identical to before (sha1 of 3 frames); square and wide intentionally differ (watermark, probe, split layout)
- [x] Preview proxy size (`proxy_size`) + paint box from the canvas; `PreviewWidget.set_canvas`. No explicit 30 fps mode: the preview already
  advances up to `MAX_STEPS` sim steps per drawn frame, so it degrades by itself when a frame is slow
- [x] Chips 9:16 / 16:9 / 1:1 under the preview, linked to the format menu's `export/preset` actions (preview and export always agree)
- [x] Preset (Corriente) thumbnails left as is on purpose: they show the look on the demo song, not the export framing
- [x] `tests/test_aspect.py` (17 tests); regression subset 180 passed (render, golden engine, watermark, ui, editor, i18n, cinematic, preview, loop, perf, presets)
- [x] i18n: no new keys (chips reuse `exportBar.preset.*` tooltips); `tools/check_i18n.py` OK
- [x] Benchmark after (same machine): 1080x1920 normal 131 / 77 fps, cinematic 29 / 25 fps; 1920x1080 normal 143 / 81, cinematic 32 / 27 (render only / + nvenc). Not slower than baseline
- [ ] README / LEEME aspect-ratio docs: done together with the Album docs in Phase 6
- [x] Checkpoint report

## Phase 2 - Album model, gapless audio, audio exports (headless)
- [x] `marea/album/timing.py`: `AlbumTiming` (integer samples from the decoded lengths), `local_ms_at_frame` (one integer division per
  frame, no drift), `shift_lyrics` (deep copy, all times incl. backing vocals)
- [x] `marea/album/audio.py`: `probe_track` (parses `ffmpeg -i` + `-f ffmetadata`: the app must not use ffprobe, `test_cinematic` enforces it),
  `extract_cover`, `plan_format` (majority rate/channels, 24-bit if any lossless source needs it), `plan_warnings`
  (lossy / resampled / channels / depth / order), `build_album_audio` (each track decoded natively, streamed through one writer to
  wav or flac; soxr only for mismatched tracks; progress + cancel; `.part` file renamed on success)
- [x] `marea/album/markers.py`: YouTube chapters (+ problems list) and Resolve CMX3600 marker EDL
- [x] `marea/album/model.py`: `AlbumProject` / `AlbumTrack`, `.marea-album.json` save/load (atomic, local paths only, order only changes via `move`)
- [x] i18n: `album.warn.*`, `errors.album.*` (en + es)
- [x] `tests/test_album_audio.py` (20): bit identity against the original arrays for flac/wav/alac sources with `Ñandú [Live] á` paths, 16/24-bit mix,
  flac album, silence kept, soxr + warning, mono -> stereo, lossy warning, tag order warning (never reordered), tags + cover, cancel leaves
  nothing behind, broken track, timing exactness over a ~60 min table, shift, chapters, EDL, project file round-trip + UNC rejection
- [x] Perf: 40 min album (10 x 4 min flac) built in 2.1 s, streamed (1 MiB chunks), memory bounded
- [ ] Not done on purpose: nothing writes chapters.txt / the EDL to disk yet (the album page does, Phase 3)
- [x] Checkpoint

## Phase 3 - Album page UI
- [x] `AlbumTrack` now carries its `ClipProject` (lyrics, cover, cinematic, background, audio offset): `cinematic` / `offset_ms` / `lyrics_status`
  are derived from it, so there is one source of truth. "Edit in the Editor" hands the very same object to the Editor: edits are seen
  by the Album with no copy back. Persisted through `project_to_dict`.
- [x] `build_album_audio(infos, None)` measures without writing (timing for chapters / EDL without a WAV)
- [x] `marea/album/metadata.py`: tags first (title, artist, embedded cover), catalog (Spotify/Deezer via `Services.resolve_metadata`) for the
  rest, pasted link via `search_tracks`, lyrics via `fetch_lyrics_for_track` (Spicy with a Spotify id, else LRCLIB). Re-resolving keeps the
  user's cinematic / background / offset.
- [x] `marea/ui/album/`: `AlbumTableModel` (drag a row to move it, files dropped from the Explorer are added at the drop row, `removeRows`
  is a no-op so the view never deletes the source row after a drag, never re-sorted), `AlbumDelegate` (selection, hover and the cinematic
  check box with theme tokens), `AlbumPage` (add / open / save, album title + artist, Move up/down, Fix lyrics match, Edit in the Editor,
  Search again, Remove, warnings banner as plain text, export menu: WAV, FLAC, YouTube chapters, Resolve EDL, with progress + cancel)
- [x] Sidebar: Album after the Editor (`disc-3`), separator before Library; window pages, palette ("Álbum"); tests that used page indices now use
  `win.page_*`
- [x] Theme: `QTableView#AlbumTable` / `QHeaderView#AlbumHeader` (QSS `::item` rules do not apply to this view; the view's own selection colour had to be made
  transparent)
- [x] i18n: `nav.album`, `album.*` (en + es), `check_i18n` OK (937 keys)
- [x] `tests/test_album_ui.py` (19) + `tests/test_album_audio.py` (20): 39 pass
- [ ] Deferred to where they are consumed: transition seconds, workers, encoder and audio container options (Phases 4-5); aspect uses the shared `export/preset`
- [ ] Known pre-existing failure at HEAD: `tests/test_model_download_ui.py::test_model_settings_navigation_preserves_draft_and_session` (button outside the viewport)
## Phase 4 - AlbumScene compositor + window preview
- [x] `Scene.render` split into `render_background` / `render_foreground(alpha)` / `_watermark(dodge)`; `bg_phase_s` keeps the background on album time.
  Single-song frames bit-identical: the 9 reference hashes (portrait / square / wide) are unchanged
- [x] `marea/album/scene.py`: `AlbumScene` (one `Scene` per song, built lazily and closed when out of the window, one shared `Background` per cover), OKLab
  mix as an SkSL shader, transition window = min(2 s, neighbouring song lengths) centred on the boundary, lyrics hand over with complementary alphas,
  one watermark with blended dodge, same cover and no cinematic = no mix at all (bit-identical to the single song background)
- [x] Cinematic: a memory that starts at a song's first instant (or ends at its last) gets its fade stretched to half the window (on a copy, never the user's
  project); without it the video popped in halfway through the crossfade (step 6.6 vs 2.1 after the fix, mean abs diff per frame)
- [x] Preview: `PreviewWidget.set_project(..., scene_factory=)`; `marea/album/preview.py` (`song_window`, `boundary_window` +-10 s, `window_audio` 48 kHz placed at the
  table offsets); `AlbumPreviewDialog`; Album page buttons "Preview song" / "Preview transition" (measures the timing table first when needed)
- [x] i18n: `album.preview*`, `album.preparing` (en + es), `check_i18n` OK (942 keys)
- [x] Tests: `tests/test_album_scene.py` (16) + preview UI test; album + aspect + audio suites 73 passed
- [ ] Preview uses default Style / Params (one album-wide style is a later option); the preview audio is a 48 kHz stand-in, not the exact gapless audio
## Phase 5 - Offline chunked parallel renderer
- [x] `marea/album/render.py`: `AlbumJob` (plain data: `album_to_dict`, so it crosses into spawn workers), fixed 30 s chunk grid (`chunk_s` in the job), one fresh
  `AlbumScene` per chunk warmed with the 3 s pre-roll, each chunk encoded video-only into `chunk_xxxxx.mkv` (`.part` until ffmpeg finishes: the rename is
  the resume marker), `job_key` names the work folder under `app_data()/album_cache/` (album + file size/mtime + every pixel-affecting setting; not workers /
  container / destination), audio joined once into `audio.wav` (+ `audio.json` timing), concat demuxer `-c copy`, ONE audio mux (mp4 AAC 320k, mkv FLAC,
  mov PCM), exclusive output (never overwrites), success removes the work folder, cancel/failure keeps finished chunks and removes partial ones, folders older
  than 14 days are pruned
- [x] Progress: frames, fps, x real time, ETA, current song (`AlbumProgress`), stages audio / render / mux
- [x] `marea/album/runner.py` `AlbumRunner` (thread orchestrator + spawn workers) with the `ExportRunner` signals; `ExportQueue` routes `AlbumJob` to it
  (`album_runner_factory`), stage text "Song 3/10 · 98 fps · 1.6x real time", unknown ETA stays unknown
- [x] Album page: "Export video..." (menu) -> `AlbumVideoDialog` (container, transition seconds, workers; frame size, codec and encoder come from the Editor's
  export settings) -> save dialog -> queue item
- [x] `ffmpeg.build_command`: `+faststart` only for `.mp4` (the mkv chunks reject a muxer option)
- [x] Tests: `tests/test_album_render.py` (8: grid, work-folder identity, chunk purity, cancel leaves nothing, serial = 2 workers = cancel+resume decoded frames
  identical, frame count = ceil(samples*fps/rate), FLAC audio bit-identical to the sources, mp4 single AAC track + never overwrites, broken track, seam vs
  continuous run), `tests/test_album_queue.py` (5: routing, stage text, page -> queue item, AlbumRunner real run, cancel)
- [x] Real GL + NVENC check, 3 songs x 12 s, 1080x1920 @ 60, 2 workers: 2160 frames / 36.00 s exactly, ~100 fps (1.7x real time, normal mode); boundary
  contact sheet shows the OKLab background mix, cover swap and lyric hand-over
- [ ] Not verified on purpose: raster (no GPU) renders are very slow at 1080p (existing CPU fallback); cinematic songs through the chunk workers are covered in
  Phase 6 with the real album
## Phase 6 - Real album verification, benchmarks, docs
- [x] `tools/verify_album.py` on 4 real MP3 songs (Jamendo test data, 14.8 min, 44.1 kHz stereo, embedded covers, demo lyrics on each, song 2 with a synthetic
  cinematic memory), 1080x1920 @ 60, NVENC, 2 workers, MKV + FLAC: all checks pass
  - album.wav bit-identical to the 4 songs decoded on their own; timing table = decoded samples; sources untouched (SHA-256 + mtime, also after a FLAC build)
  - song clocks never drift from the table (worst 0.000000 ms over 53 339 frames); active line of every song's last frame = a stand-alone song
  - video has exactly 53 339 frames; audio inside the video (FLAC) bit-identical to the joined songs
  - 15 frames at every boundary and the last second: 41.7 - 46.3 dB against the render pipeline (encode loss only)
  - background steps at each boundary: max 1.39 / 1.36 / 0.50 against totals of 54 / 39 / 40 (smooth, no cut); boundary 1 is cover -> cinematic
  - render 53 339 frames in 435 s = 122.6 fps (2.04x real time), including the cinematic song
- [x] Benchmarks (`tools/bench_album.py`, RTX 5060, NVENC h264, 3 songs x 30 s = 5400 frames, compositor + chunked render):

  | size | mode | 1 worker | 2 workers | 3 workers |
  |------|------|----------|-----------|-----------|
  | 1080x1920 | normal | 75.5 fps (1.26x) | 94.2 (1.57x) | 115.8 (1.93x) |
  | 1080x1920 | cinematic | 28.3 fps (0.47x) | 37.1 (0.62x) | 50.3 (0.84x) |
  | 1920x1080 | normal | 79.0 fps (1.32x) | 91.8 (1.53x) | not run |
  | 1920x1080 | cinematic | not run | not run | not run |

  Phase 0 baseline (single song, serial, render + nvenc): 9:16 normal 68 fps, cinematic 23 fps. One album worker is not slower than that: the compositor
  costs nothing visible, and workers scale it (cinematic x1.8 with 3). The 16:9 cinematic rows and the 16:9 3-worker row were skipped (stopped by the user, who tests it himself)
- [x] Docs: README.md and LEEME.md (aspect ratios in Export modes, Album section, features, structure), CHANGELOG `[0.2.3]` (version bumped to 0.2.3)
- [x] Tests added in this phase: cinematic song serial = parallel through the chunk workers
