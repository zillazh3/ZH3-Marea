# Changelog

All notable changes to ZH3 Marea are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).
Version 0.1.3 was an internal milestone that was never released; its work ships as part of 0.2.0.

## [Unreleased]

## [0.2.6-a] - 2026-12-09

### Added

- **Fill styles (Style tab, Motion):** a new **Fill style** selector next to the motion mode, with five ways for the fill to travel through a word: *Soft* (the single sweep of 0.2.6), *Breathe* (each syllable speeds up and slows down), *Strike* (it enters hard and drags), *Letter by letter* and *Brush* (a soft edge that sharpens as the word is sung). The light trails follow whichever one you pick. It is saved in presets and Corrientes.
- **Classic fill (original):** a switch that brings back the fill from before 0.2.6, with every syllable bouncing on its own springs and its own easing, and the **Bounce** slider returns while it is on. The light trails and the haze stay.
- **Micro-vibrato slider:** the very fine tremble is back, as a **Micro-vibrato** slider (50 % is the original amplitude, 0 % turns it off). It only plays where the fill is long, on held notes: a short fill never shakes, and a word shakes as one so its syllables never come apart.

### Changed

- **Reduced motion** also turns the micro-vibrato off.

## [0.2.6] - 2026-12-08

### Added

- **Gameplay overlay (Style tab):** the **Lyrics in a strip** switch (off by default) draws only the lyrics, with no cover or title, in a strip at the bottom or top of the frame, to lay over another video. On 9:16 it stays clear of the areas TikTok's interface covers. It is saved in presets and Corrientes.
- **Green screen background (Background tab):** a new source for MP4 exports, with the lyrics over flat green to key out in your editor. Faint pixels are made solid so unsung words survive the key, and there is no glow or bloom over the green. For Premiere or DaVinci, *Transparent* still looks better.
- **Light trails on the fill (Standard):** two soft, thin trails of light ride the fill of each regular word, with their own switch, brightness and width.
- **Haze around the sung letters (Standard):** a soft glow always surrounds the text being sung, with its own switch and intensity.
- **Letter wave controls:** **Lift on slow words**, **Wave softness** and **Wave on quick words** sliders in the Style tab, so you can tune how much the letters rise and ripple.
- **Shift+F3 shows the fill progress** of every word over the preview (debug, never in the export).
- **Words that behave like what they mean (Standard):** *vida*, *sanar* or *bloom* grow a leafy vine that sprouts as each syllable ends, among drifting leaves and fireflies; *foto* or *focus* fire a soft camera flash and come into focus and color as they are sung; *agua*, *mar* or *rain* fill with water that flows and bends the picture behind, then melt into a pool; *volar* or *wings* turn partly into cloud, float, shed feathers and take off. Spanish and English, inflections and accents included. The flash is capped and softened when it repeats, and all of it is left out with reduced motion.

- **Sky, sun and night words (Standard and Chroma Kinetic):** as each letter is sung, *cielo* and *días* take a sunset gradient with a sun rising behind the word; *sol* is born as white light, turns sun yellow, burns with golden fire and sheds gold glitter; *noche* and *noches* flash white, settle from night blue to moon blue and gather faint blue-white twinkles.
- **Clouds:** in a cloud word, the letters of each syllable deform into cloud shapes from their foot up as it is sung, stay readable, and fly with Oleaje. In a sad verse lightning flashes inside; in a happy one they turn a soft yellow and catch the sun.
- **Word effects with more life (Standard and Chroma Kinetic):** fire, anger and screams throw a shower of flying sparks; love blooms in neon hearts, desire in outlines of hearts burning pink and tenderness in soft golden ones; celestial words get glints and shooting stars. They are born from each letter as it is sung.
- **Fire that reaches the viewer:** the burning hearts are a heart-shaped ring of animated pink flames with bloom, some hearts and embers fly at the lens and lose focus, and each letter of a fire word catches the same fire when its syllable ends. Love words wear a short, gentle pink aura of that fire instead. Tender words burn gold and shed gold glitter, and their hearts are golden plasma wrapped in golden fire. The flames are prepared in the background, so the song opens without waiting for them. Each one is computed only the first time and kept on disk.
- **Chroma Kinetic · purification:** a bloom word with dark ink on a dark background turns white as it is sung, and sheds its ink as ash, wash, light dust or wind, according to its feeling.
- **Less waiting when you come back to a song:** the audio analysis of songs and album tracks, the flames and the cloud letter shapes are computed once and kept in `data/cache` (capped per kind; deleting the folder is safe).
- **Atmosphere:** a new **Hearts** effect, a fire with thick embers and warm haze, a meteor shower and lasting four-point stars.
- **Scroll returns to the main voice** switch (Style tab, on by default): turn it off and the column jumps to the newest line even while the main voice is still singing.

### Changed

- **Cinematic · whole video:** it now follows the song's own time (counting from the opening trim), so a clip from the middle of the song shows the video at that same moment instead of starting it over.
- **Smoother syllable fill (Standard):** the fill of a word is now one continuous sweep, with one gradient and one scale origin per word, so it no longer wobbles between syllables. A word bounces once, only if it is medium-slow, short syllables borrow time inside their word, and the letters you emphasize settle without overshooting. The *Micro-vibrato* switch and the *Bounce* slider are gone.
- **Livelier slow words:** their letters move one by one with a softer wave, and a gentle share of it reaches quick words too.
- **Lyrics with syllable timing win:** when the first provider only has line timing and a later one has syllable timing, the syllable version is used. Otherwise the order of the providers decides.
- **Faster preview and exports:** the light trails are drawn as meshes instead of blur filters, the letter shaders and hashes are cached, and old font caches are no longer kept alive by the width cache.
- **Word effects:** *cambiar*, *raíz* and *cadena* now use the *vida* style.

### Fixed

- **Loop and seek:** the picture now restarts together with the audio when a clip, a verse range or the whole song loops or you drag the timeline back; before, the audio started over but the picture stayed on its final state.
- **Chroma Kinetic:** the glow was cut into a visible box, and accented capitals such as **Í** lost their top, in the halo and off the frame.
- **Chroma Kinetic:** on light backgrounds the glow turned into a muddy shadow; it is now a vivid aura.

## [0.2.5] - 2026-12-07

### Added

- **TTML Studio:** a new page that replaces the experimental *Sync with audio* window: prepare the audio sources and tagged lyrics, sync them with the local models, then edit on a timeline. A lyric sheet sits beside the timeline with verse numbers and backing voices under their line; every alert has a reason and a severity (to review, or blocks the export); backing voices link to their line and can be attached to another one; lines can be inserted, copied, pasted, duplicated and selected together, and **Match repeats** gives a repeated chorus the same timing and backing voices. Your original lyrics file is never modified.
- **Album · every lyric style:** each song renders in Standard, Chroma Kinetic or Pliegue, inherited from the album or set per song. The **Look** menu copies a look to other songs or makes it the album default, **Edit in the Editor** keeps it on the way back, and one album watermark covers the whole video. Preview matches export, and Standard albums stay pixel-identical. A transparent background falls back to the cover.
- **Sidebar:** **Create** and **Your clips** groups, a badge with the number of exports in progress, **Ctrl+1–9** to jump between pages, and buttons to find a song or open a project on the empty Editor and TTML Studio.
- **Mica transparency switch** in Settings (on by default, applies on restart). Turning it off lets the preview use less CPU.
- **Pliegue lyric mode (experimental):** an origami mode next to Standard and Chroma Kinetic. Each line starts as a folded paper strip and opens in 2 to 4 panels with real 3D rotation, one light source, handmade paper texture, film grain and a faceted background tinted from the cover. Each line waits in faint pencil and is written over it by a fountain pen, letter by letter along its own strokes, in step with the syllables; held notes stretch their fold open, past lines fold away and the next one waits closed.
- **Pliegue · WordFX and Oleaje:** word categories speak in paper (water ripples, fire chars the creases, flight takes off like a paper bird, sadness droops, joy pops, fear crumples, love closes the neighbouring panels), at most one strong word per line, and the Oleaje presets assigned to categories move the letters. Each layer has its own switch.
- **Pliegue · torn paper:** the words that crack in Chroma (broken, pain, fear, strained notes…) tear little by little while they are sung, with a jerk and falling fibres on every syllable; when they end, the paper tears off and flies away, leaving a hole. At most one per line.
- **Pliegue · effect colors and particles:** words with a meaning are written in the colors of their WordFX effect, whatever the lyric ink is, and throw that effect's own particles, in front of the paper but never over the letters; a line's strong word also gets motion trails, a gentle camera push and, for flight, an origami bird.
- **Pliegue · ink:** fresh ink dries into its final color and feathers into the paper, pools and drips on held notes and splatters where a strong word begins; one slider sets how much.
- **Pliegue · font:** any installed font can be written, handwriting (Segoe Print) by default; the pen can be hidden.
- **Pliegue · chorus wave:** a paper wave crosses the frame into each chorus, detected from repeated lines or marked by hand.
- **Pliegue · controls:** its own Editor tab (font, intensity, folds, fold speed, paper texture, light direction, ink, pen, chorus), saved in presets.
- **Pliegue · colors:** paper, background, lyrics and fresh ink can each be picked by hand in the Pliegue tab; **Album colors** goes back to the ones taken from the cover.
- **Pliegue · backing vocals:** on slips of tracing paper, without parentheses, placed above or below the lead and never over it.
- **TTML Studio setup:** a progress bar (estimated from the disk space each step uses), several model downloads can be queued, a failed step keeps its message on screen with **Retry**, and **Repair** reinstalls the environment without downloading the models again. Settings shows a badge in the sidebar while it works.

### Changed

- **The lead voice owns the scroll (Standard):** backing lines that start early light up, but the column stays on the line the main voice is still singing.
- **Bigger interlude dots:** the three dots start close to their Apple Music size.
- **Editor reorganized:** the tabs are now **Style**, **Atmosphere** or **Pliegue** (by lyric mode), **Background**, **Moments**, **Song** and **Output**, grouped into titled sections. Chroma colors moved to Atmosphere, Pliegue colors to Pliegue, and the watermark of transparent exports to Output. Some labels are plainer: *Glow* (was Bloom), *Lyric blur*, *Reading scrim*.
- **Switches instead of checkboxes** for on/off options.
- **Moments are opt-in** and no longer need cinematic mode: they are off for new projects and in the bundled Corrientes. Projects saved with cinematic mode off open with Moments off.
- **Sidebar labels:** *Search* is now **Find a song**, the command button is **Go to…**, and the Spotify connection dot sits on the mini player.

### Performance

Figures were measured on one machine (Ryzen 7 5700, RTX 5060).

- Smoother preview and scrubbing, and less stutter when moving around the app: audio analysis and WordFX planning are cached, and hidden pages no longer reload.
- Cinematic export from 25 to 30 fps (1080×1920) and album chunks from 108 to 116 fps.
- Chroma aurora and Pliegue with Oleaje presets render faster.
- Finished exports release their audio from memory, and downloaded covers use a bounded cache.

### Fixed

- Home and the mini player show the album cover, and the empty disc is centred and larger.
- The Chroma aurora is drawn at the height it was designed for.
- The loop preview honours **Preview Eco**.
- Lead and backing vocal separation works with the karaoke model offered in Settings; it stopped with *“does not declare an unambiguous lead/backing stem pair”*.
- Transcription no longer writes video credits such as *"¡Suscríbete al canal!"* where there is no singing.
- An environment with files deleted by hand is offered for installation again, and the Studio notices what was installed since the last visit.
- A broken environment no longer leaves a download waiting forever, and closing the app stops installs and downloads.

### Security

- The optional TTML Studio environment now uses `filelock` 4.3.3 and `setuptools` 78.1.1, which closes the high-severity advisories for those packages. An environment installed earlier asks to be installed again once; only those two packages change.

## [0.2.4] - 2026-12-01

### Added

- **Audio offset you can type:** next to the slider in Editor → Audio there is now a box to type the offset in milliseconds (same range as the slider, applied on Enter or when it loses focus).
- **Version in Settings:** a new **About** card at the end of Settings shows the installed version (for example *ZH3 Marea v0.2.4*), selectable so it can be copied into a bug report.

### Fixed

- **Chroma Kinetic no longer shows a scan-like shine on dark letters:** the white flash of each syllable's kick, which swept letter by letter over the word (visible mostly on black ink), is no longer drawn in Chroma. Oleaje keeps its flash.
- **Chroma Kinetic no longer stalls when a word with effects appears:** the glow of a huge word was blurred and drawn at full size for every letter, every frame, freezing the preview for about 0.3 s (and breaking the audio with it). Glows of letters over 128 px are now made small and scaled up, and Chroma leaves out the word-level blur and ghost trail (Oleaje's own trails and echoes stay). A frame of a featured word goes from ~250 ms to ~55 ms in our measurements; the editor and the Oleaje studio are unchanged.

- **Spotify warnings no longer flood:** a flaky answer from Spotify (an error, an answer, an error...) raised a toast every few seconds. The "now playing" check now warns only after 3 failures in a row and at most once a minute, and the HTTP status of every rejected request is written to `data/marea.log` to find out what Spotify is answering.

### Changed

- **Chroma Kinetic uses Oleaje's letter effects:** words with a WordFX effect are now drawn with the same letter renderer as the editor and the Oleaje studio, so glow, chromatic split, grain, motifs, particles and sparkles show on top of the moving letters, in the mode's two inks (the glow keeps the word's own hue). Each letter still appears at its syllable's onset. Cracking words and the exit fall keep the mode's own drawing.
- **Chroma · Oleaje assignments are no longer clipped:** an assigned word plays its preset's parameters exactly as authored (no intensity cap, no forced settle/release/trails/blur), its letters may travel over the whole stage lane instead of their own slot, and a fast word is no longer toned down. Words without an assignment keep their semantic behavior.

## [0.2.3] - 2026-11-29

### Added

- **Chroma · the sky grows with the song:** the constellation is no longer random: one star is born with every sung line (with a flare), joined to the one before it, and a chorus that comes back sits beside its first star and makes it brighter, so the sky is complete when the song ends. Ambient stars, embers, rain, shooting stars, soft lights and aurora follow the song's **intensity** (audio energy, or the lyrics' density without local audio), and when the song jumps up a shockwave leaves the centre and every star flares as it passes. Reduced motion shows the finished constellation, still.
- **Chroma · letter effects rebuilt:** the featured word now gets light and matter instead of stamped symbols: glints that travel along the letters' outlines (celestial), water beads that slide, leave a wet trail and ripple (sadness, water), viscous blood drips that swell and let go (*sangre*, *blood*, *wound*…), warm motes (love), hot embers (fire, anger) and wisps of air (loneliness, freedom, time).
- **Chroma · Oleaje assignments play as authored:** the preset's own trails, blur, hold and release are kept (only readability is protected), intensity goes up to 1.2 and **fragment** letters really break into two halves.
- **Chroma · glitch editor:** the Atmósfera tab shows the song's intensity on a timeline with glitch spans you can add (double-click), move, resize, delete, zoom and tune one by one; **Auto** detects where the intensity rises and falls, and *Edit detected spans* turns them into your own. Projects saved with the old modes ("from a given moment", "whole song") are migrated to one span.
- **Chroma · backing vocals as an echo:** instead of a small line below, backing vocals become a giant, faint, blurred echo behind the lead, fused into the background and styled by the song's mood (love blooms, fire rises, rain drips, memory leaves fading copies, freedom stretches in the wind…). On by default, with a strength slider; switch it off to hide backing vocals.
- **Chroma · Atmósfera tab (Editor, only in Chroma mode, after Anzuelo):** a seeded **semantic sky** (twinkling stars with glints that connect into a constellation, a different one for every song) plus effects driven by the mood the lyrics carry, detected automatically (stellar, love, fire, rain, void, memory, freedom, euphoria) or chosen by hand: sparkles, shooting stars, embers, rain, soft lights, aurora, orbits, wind, dust and a heartbeat ring. Seed (0 = automatic per song, randomize button), density, intensity, constellation lines, star and effects colors and the effect list are customizable; the background color is never replaced. **Glitch** on the lyrics (red/cyan split, torn bands) from the first energy peak, a chosen second or the whole song, and a **VHS** look over the background (scanlines, tracking bar, noise, vignette). Everything is off by default, saved with the project, identical in preview and export, frozen under reduced motion, and skipped in alpha exports (the glitch is not).
- **Chroma · cracking words:** words with a fragile meaning (broken, anguish, death, scream, fear, anger, sadness, loss, shadow) or sung with a strained voice open jagged cracks through their letters, letter by letter, that heal after the word; it follows the Semantic slider.
- **Chroma · fast words stay readable:** the last word of a phrase now stays on screen at least 0.55 s (never into the next phrase), reveals faster and pops less the faster it is sung. Words that finished no longer float on: they settle after their exit ripple.
- **Chroma Kinetic moves letter by letter:** the mode now runs Oleaje's own engine per letter. Every sung syllable pops its letters at its onset (elastic by default, the word's semantic behavior or its Oleaje assignment when it has one) and ripples them again when it ends; a syllable held 0.8 s or more gets an accent wave travelling across its letters; the featured word keeps Oleaje's trails, echo ghosts and motion blur in the mode's palette and its glow breathes with the kick. Syllable-exact reveal, the Spotify-style rest pose, seek safety and preview/export parity are unchanged; reduced motion and Animation 0 stay rigid.
- **Chroma colors in Editor → Background:** background, lyrics and accent colors, artwork colors, automatic accent, inversion and reset, shown only while the lyrics mode is Chroma (the export-bar menu keeps working).
- **Kinetic motion only when the word starts (Editor → Style, experimental):** an option that leaves each word's letters still until its own turn (its `wordEnter`) and fades the motion in (0.2 s), so what is coming keeps the surprise. The simulation is unchanged (`LineSim(gate=True)`, `KineticWord.on_start`), preview and export share it; off by default.
- **Oleaje, kinetic typography (experimental):** words can move letter by letter (scatter and rebuild, fall, stretch, float, pulse) with a deterministic,
  seekable engine (`marea/kinetic/`) driven by the real lyric timing, so the preview and the export match frame for frame and a sung word is always back
  on its anchors a moment after it starts. WordFX categories pick a preset (8 built-ins); `songs/<track>.json` can assign one to a line, a word or a lemma
  (`"kinetic": "<preset id>"`, `"none"` to switch off). Off by default, in **Settings → Experimental features**; off means pixel-identical frames. The new
  **Oleaje** studio (sidebar, only while the switch is on) previews a song line with its real timing or a live Free text playground (drag letters, cursor
  repels or attracts, anchors, reduced motion), edits a preset with only the sliders that matter for its behavior, saves, renames, duplicates, deletes,
  imports and exports presets (`app_data()/kinetic/presets.json`, schema `marea.kinetic` v1 with migrations) and assigns presets to categories and to
  the song's lines and words, with a Loop switch on the transport. Not applied to background vocals, Albums or loop mode. Docs: README, LEEME and `docs/wordfx.md`; benchmarks
  `tools/bench_kinetic_line.py` and `tools/bench_oleaje.py`.

- **Cinematic · Emotional moments:** a new lyric-driven layer that works on any background (cover, own video or memories). It scores every line
  (emotion, audio energy, chorus and the last line of a repeated block, held notes, climax position, instrumental break after it) and picks few,
  long moments in three tiers (soft / medium / peak, with 1–3 peaks per clip). Each one follows an **anticipation → attack → sustain → release**
  envelope (≈1.2 s, 1.3 s, until the phrase ends, 2–2.5 s; always at least 6 s before the release starts, close lines merge, a cooldown separates
  moments, and start/end snap to bars when the audio has a beat grid). During a moment: a slow camera push-in on the background and the lyrics,
  focus pull on the sung line, the emotion colour grade with vignette, slow-motion background, letterbox bars (kept clear of the header, lyrics and
  watermark in 9:16, 16:9 and 1:1) and a glow that breathes with the vocal energy. Settings in the Cinematic tab (intensity, frequency, minimum
  length, letterbox / slow motion / grade). Everything is a pure function of song time, so preview and export match frame for frame. In an Album, a
  moment is always released before a track change and the shared background never jumps. Tunables live in `marea/model/moments.py::MomentTuning`.
- **Emotional moments, second pass:** peak moments get a **breath beat** (the background all but stops and the glow hushes for ~0.45 s, then the key
  word lands with a bloom spike), **held notes** keep their glow alive after the word ends (as long as the voice stays strong when there is audio),
  the sung line's letters open a little (tracking; a held word opens a bit more while it is held, and neighbours are pushed, never overlapped), the background slow motion eases back on long moments, and peaks add faint **light leaks** in the emotion colour. **Manual marking:** right-click a verse to force a
  moment there, silence it, or go back to automatic (a dot on the verse shows it; marks are saved with the project and honoured by the Album).
  A **moments timeline** overlay (Cinematic tab, preview only) draws every moment, tier and envelope under the preview for tuning.
- **Emotional moments, third pass:** the plan is made **per exported clip**: it is rebuilt when the verse selection or the loop changes and every
  envelope (anticipation to release) lies inside the clip, so a clip never starts or ends in the middle of a moment (and the 1–3 peak quota is per
  clip). In an **Album**, every song's audio is analysed once before the preview or export, so moments snap to bars and held notes follow the voice
  there too; a track that cannot be decoded falls back to lyrics only. The album preview now uses the export's transition length. New calibration tool
  `tools/moments_report.py` (moments table, per-line signals and why a line did or did not trigger, PNG timeline) and the guide
  [`docs/cinematic-moments.md`](docs/cinematic-moments.md) with every tunable and what to change first.
- **Emotional moments, fourth pass:** **Corrientes** can carry the moments settings (a new *Cinematic moments* section; marks stay with the song, old
  files and the bundled looks change nothing), **loop clips** can have moments (seamless: every envelope is 0 at both ends; no background slow motion in
  a loop) and **peak** moments add soft **particles** (slow embers in the emotion colour behind the lyrics, a pure function of song time).
- **Emotional moments, fifth pass:** moments honour **Reduced motion** (no push-ins, slow motion, spacing, leaks or particles; colour, light and bars stay).
  Editor shortcuts: hover a verse to see **why** it did or did not get a moment, **previous / next moment** buttons, and **Subtle / Balanced / Dramatic**
  presets for intensity and frequency. New tests cover moments over a video background, the no-allocation rule of the moment layer and reduced motion.
- **Emotional moments, sixth pass:** projects and albums saved **before** the moments existed open with them **off** (turn them on in the Cinematic tab), simultaneous
  duet lines can be marked apart, the Album has its own **Reduced motion** option in the video dialog, the four bundled Corrientes carry moments settings
  (Pleamar bolder, Niebla calmer, Abisal deeper) and a GPU parity test runs when the machine has OpenGL 3.3. **More musical:** two new scoring signals (a line that
  breaks a silence, a line before a build-up) and the glow now breathes with the song's loudness without the word-effects plan, also in Albums.

- **Album · moments through track changes (option):** the video dialog has a new **Let moments flow through track changes** checkbox, off by default.
  When on, a song's last emotional moment is no longer released before the transition: it keeps going through the crossfade and dissolves with the
  song, so a strong last line is not shortened or dropped. Moments still never start before the transition into their song has finished. Preview and
  export follow the same setting. While a moment shows over a shared cover the backgrounds are mixed instead of drawing only the outgoing song's.

- **Moments by stanza:** a new **Length** control (Phrase / Stanza) in the Cinematic tab. With **Stanza** (the default for new projects and the four
  bundled Corrientes; saved projects keep Phrase) a moment covers the emotional run of its stanza instead of growing forward from one line: it starts
  before the stanza's first emotional line, keeps going while the music stays strong, and the intensity **eases off as the emotion dissipates**
  before the release. Stanzas are found from line gaps, audio pauses and repeated blocks. New Corriente field `mom_length`; the Album plans honour
  it; `tools/moments_report.py --length`. Tunables in `MomentTuning` (`stanza_*`, `decay_*`, `settle_*`).
- **Cinematic · whole video as the background:** a new **Use the whole video as the background** checkbox in the Cinematic tab plays the loaded video behind
  the whole clip, from the opening trim and in sync with the clip start, at normal speed (never stretched). **Video end** cuts it where you say, to leave out
  the credits (Auto = the video's usable end); after the cut the cover background takes over with a fade. Your separate moments are kept and ignored while
  it is on; the automatic opening trim is not applied then. Works in the preview, the export and the Album. Projects saved before open with it off.

- **Album:** a new page that turns a list of songs into one album. Songs keep the order you give them (drag to reorder; tag order mismatches only warn).
  The joined audio is **gapless and sample-exact** (WAV or FLAC; lossless sources bit-identical, soxr resampling plus a warning for mismatched rates or
  channels, a warning for lossy sources), measured into one integer **timing table** that also drives the lyrics, **YouTube chapters** and a **DaVinci
  Resolve marker EDL**. Metadata comes from tags, then the catalog; lyrics from Spicy Lyrics with LRCLIB as the fallback, with a per-song match fix,
  a per-song cinematic toggle and "Edit in the Editor". Albums save as `.marea-album.json`.
- **Album video:** one offline render of the whole album with OKLab background crossfades, continuous background motion, a smooth normal↔cinematic
  blend and a lyric hand-over at every boundary (same cover = no visible change). It is cut into fixed 30 s chunks rendered by parallel worker
  processes, concatenated with stream copy and muxed once with the album audio (MP4 AAC 320k, MKV FLAC or MOV PCM); cancelling keeps the finished
  chunks so the next export resumes. It runs in the export queue with per-song progress, fps, speed and ETA.
- **Album preview:** play a song, or ±10 s around a boundary, through the same scene the export renders.
- **9:16, 16:9 and 1:1 across the app:** a live aspect switcher under the Editor preview (the same choice as the export format), a per-ratio layout
  (a split cover-and-title / lyrics layout for 16:9, a top header for 1:1) and a reduced-resolution preview proxy of the same proportion. 9:16 frames are
  unchanged bit for bit.
- `tools/bench_render.py`, `tools/bench_album.py` and `tools/verify_album.py`: render benchmarks and an end-to-end album verification.

### Changed

- **Preview from the GPU texture:** on a machine with OpenGL the preview shows the render context's texture directly (a GL view that blits it, with the
  rounded corners, F3 overlay and moments timeline drawn over it) instead of copying every frame to the CPU and painting a `QImage`. Measured UI-thread
  time per frame while playing: 5.3 ms -> 4.3-4.5 ms (see `docs/perf-baseline.md`). If the GL view cannot start the preview falls back to the old path
  by itself; `MAREA_PREVIEW_GL=0` forces that path. Exports are untouched.

- `ffmpeg.build_command` adds `+faststart` only for `.mp4` outputs.

### Fixed

- **Chroma · huge words cut off:** letters, trails and blur copies of a big word now stay inside the room they have, so the safe area no longer slices them (up to 7,600 px of ink lost on a landscape frame before, a few hundred now).

## [0.2.2] - 2026-11-18

### Added

- **Seamless loop (experimental):** enable it in **Settings → Experimental features**, then turn it on for a verse range in the Editor. The
  last verse scrolls back into the opening, cover and video backgrounds repeat over the exact clip duration, and exports with the song blend
  the audio at the join. Includes **Preview seam**, **Copy ms** for trimming the TikTok sound, **Snap to bar** from the local audio's beat
  grid, and adjustable audio and background crossfades.
- **Real-time audio preview:** streaming WASAPI player (`marea/audio/player.py`) synchronized with the Editor preview clock, Stop/rewind, volume and mute controls, `ClickSeekSlider`, millisecond readout (`M:SS.mmm`), live audio-offset shifting, and interactive `WaveformWidget` click/drag scrubbing.
- **Deezer catalog fallback & music link analyzer:** search and track lookup via Deezer without requiring Spotify login (`marea/providers/deezer.py`), URL/URI resolver (`marea/providers/links.py`) for Spotify, Apple Music, Deezer, YouTube, Tidal and SoundCloud links, fuzzy relevance ranking with version penalties (`marea/providers/matching.py`), and `CandidateDialog` disambiguation.
- **Native lyrics source tags:** canonical `Spicy Lyrics`, `LRCLIB`, `Manual` and `Unknown` pills (`marea/ui/source_tag.py`) across Search, Home, Library and Editor, with a retry/pick-match menu and manual-edit overwrite protection.
- **Project schema v2:** provider-agnostic `Track` identity (`marea/providers/track.py`), automatic v1-to-v2 migration (`_migrate_v1_to_v2`), album metadata editing, and persisted `lyrics_source` in `library.json`.

### Changed

- `SearchPage` is available without a Spotify connection using Deezer search, and accepts pasted music links directly in the search box.
- `ChainProvider` validates finite, ordered synchronization timing (`validate_lyrics`) before accepting primary lyrics and falling back to LRCLIB, while `LrclibProvider` scores candidate matches by normalized title, artist and duration.
- Navigating away from the Editor pauses active preview playback automatically.

### Fixed

- **Editor freezes with a video background or loop** that could stall the whole desktop, taskbar included. Preview video decoding no
  longer decodes every chunk twice, runs ffmpeg with two threads at below-normal priority, and never decodes on the interface thread; loop
  wraps and backward scrubs restore saved engine states instead of re-simulating from the start (from up to 0.9 s to under 0.07 s).
  Dragging the time bar or the waveform stays fluid and settles precisely on release.
- **The taskbar showed Windows' generic icon** instead of the ZH3 Marea logo for the whole session.

### Security

- Lyric credits shown in the source-tag tooltip, the editor subtitle and notifications are rendered as plain text. A crafted project or
  provider credit could otherwise embed an image from a network path and make Windows send the user's NTLM credentials to that host.
- The portable build no longer ships the Lab sidecar's local bytecode cache, whose files embedded the builder's absolute paths.

## [0.2.1] - 2026-11-17

### Changed

- The window title bar shows the song playing on Spotify ("Title — Artist") when no project is open; an open project still takes priority,
  and the app name is shown when nothing is playing. The title is always rendered as plain text.

## [0.2.0] - 2026-11-17

### Added

- **English interface.** The whole UI is available in English and Spanish through JSON catalogs (`assets/i18n/en.json` and `assets/i18n/es.json`).
- **Automatic system-language detection.** On first launch, and on every launch while the setting is "System (auto)", the app reads the
  Windows preferred UI languages, matches by base language (es-MX, es-ES and es-AR to Spanish; en-US and en-GB to English) and falls back
  to English for unsupported languages.
- **Language selector** in Settings (System (auto) / Español / English). Switching re-translates the interface live, without a restart, and
  the choice is stored as `language` in `settings.ini`.
- `MAREA_LANG=es|en` environment variable to force a language for development and QA.
- Localization helper `marea/i18n.py` (`t(key, **params)`, `{param}` interpolation, plural forms with `count`, fallback order selected
  language, then English, then the key itself) and Qt glue `marea/ui/lang.py`.
- `tools/check_i18n.py` and `tests/test_i18n.py`: fail on missing or extra keys, placeholder mismatches, undefined or unused keys and
  dynamic keys. Adding a language only needs a new catalog and an entry in `SUPPORTED`.
- **Bilingual documentation:** `README.md` in English, `LEEME.md` in Spanish, with a language switcher and a Localization section, plus this changelog.
- **Own-video and transparent backgrounds.** Own-video backgrounds have a deterministic clip-time to frame mapping (trim, offset, repeat,
  ping-pong and hold loops), fit, zoom and pan, dim, blur, saturation, a readability scrim and a cover tint. The transparent background
  shows a checkerboard in the preview.
- **Alpha export:** WebM VP9, ProRes 4444 and PNG sequence with straight alpha, a JSON sidecar, thumbnails and history support; the
  self-test probes the alpha encoders.
- **Corrientes**, saveable and shareable style presets (`marea.preset` v1 JSON) with the built-in Bajamar, Pleamar, Niebla and Abisal looks,
  user presets with hot reload, import and export, partial apply, a "modified" indicator and thumbnails rendered by the real engine. The
  project remembers the applied preset.
- **Anzuelo**, a verse-range suggester for 15, 30, 60 s or custom-length clips (repeated line blocks, title mentions, vocal energy, onsets,
  section entries, word-effect density, intro, outro and mid-phrase penalties), with weights in an editable, hot-reloaded JSON, and
  queueing of selected ranges or one A/B variant per Corriente.
- **Encoder detection and codec choice:** every NVIDIA NVENC, AMD AMF, Intel Quick Sync and CPU backend and codec pair is probed with a real
  encode; an "Automatic" encoder (first working GPU, otherwise CPU) and a codec menu (H.264 by default, HEVC, AV1) are offered, with a
  one-time notice when the chosen GPU cannot encode the codec.
- **Library** page backed by a project registry (`library.json`) with an All / Projects / Clips filter, and a **Ctrl+K** command palette.
- **Semantic Word FX v2** (unreleased 0.1.3 work): FX configuration, per-category variants, staging, new animation primitives and an
  effects gallery.
- Preview pacing and lag **debug overlay (F3)**, and engine tuning constants (unreleased 0.1.3 work).
- The portable folder now ships `README.md`, `LEEME.md` and `CHANGELOG.md`; `assets/i18n` is bundled in the executable.

### Changed

- The portable build is versioned: `ZH3-Marea-v0.2.0-portable.zip` (built by `tools/build_exe.py --zip`), published with `SHA256SUMS.txt`.
- Sidebar reordered like the web app, with the Spotify connection status above the Settings button; Home rebuilt with a hero card, now playing and recent projects, and Settings laid out as cards.
- The Editor export bar shows export-mode chips and the format picker; encoder and output folder live only in Settings.
- Corrientes cards are compact (4:5 cropped thumbnails with hover and selected states, elided names), section checkboxes moved into the
  options menu, and the editor panel is wider so all six tabs fit.
- Unnamed push buttons (dialogs, Anzuelo chips) get the Ghost look; the default dialog button uses the accent gradient.
- Wider local audio offset range, vocal-stem aware offset detection, the audio offset resets when new lyrics are loaded, and the glow
  curve keeps building on held notes (unreleased 0.1.3 work).
- The Spanish README moved to `LEEME.md`; the new `README.md` is the English one.
- Documentation covers the video background, alpha export formats, Corrientes and Anzuelo, and credits the libvpx, libopus, prores_ks,
  libx265 and SVT-AV1 codecs in `THIRD_PARTY.md`.

### Fixed

- Corrientes thumbnails never rendered: Skia's PNG encoding without a quality argument raised a `TypeError` that the async error callback swallowed.
- Word FX: the audio offset is now applied to energy and strain, anticipation shares the line lookahead constant, carrier letters align
  with the base scale, carrier x shift is never clipped, FX glow uses the tuning gain, and the sung-only bloom is cached.
- Audio alignment and engine timing hardening (unreleased 0.1.3 work).
- Documentation: the Word FX category count (55: 23 emotions, 16 elements, 4 seasons, 12 months), the test count, and the portable ZIP name.

### Security

- Corriente import is validated against a whitelisted, clamped schema: files larger than 256 KB are rejected before they are read, unknown
  keys are ignored, and a missing font is replaced with Inter Tight.
- Own-video backgrounds are referenced by path only and never stored inside a Corriente; if the video is missing when a project opens, the
  app falls back to the cover art instead of failing.
- Network (UNC) and device paths found in an opened project (audio, background video, cinematic videos) or in a Lab alignment file are
  ignored, so opening a shared file can no longer make Windows contact a remote share and leak the user's NTLM credentials.
- Credentials are unchanged: keys and tokens stay in the Windows Credential Manager, never in files.

## [0.1.2] - 2026-11-14

See the [GitHub release notes](https://github.com/zillazh3/ZH3-Marea/releases/tag/v0.1.2).

[Unreleased]: https://github.com/zillazh3/ZH3-Marea/compare/v0.2.4...HEAD
[0.2.4]: https://github.com/zillazh3/ZH3-Marea/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/zillazh3/ZH3-Marea/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/zillazh3/ZH3-Marea/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/zillazh3/ZH3-Marea/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/zillazh3/ZH3-Marea/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/zillazh3/ZH3-Marea/releases/tag/v0.1.2
