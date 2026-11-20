# Cinematic emotional moments

A **moment** is a long, slow swell of the picture around the strongest lines of a song: the camera pushes in, the sung line comes into focus, the
colour grade and the glow follow the emotion, and then everything eases back. Moments are few (about 1–3 peaks per clip), never snap, and are a pure
function of song time, so the preview and the exported video match frame for frame.

It is a layer of the **Cinematic** mode (Editor → Cinematic → *Emotional moments*) and works on any background: cover, own video or memories.
Corrientes (look presets) can carry its settings, and loop clips can have moments too (see below).

All numbers on this page are the defaults of `marea/model/moments.py::MomentTuning` (frozen dataclass, the only place with tunables) and the
user settings `MomentSettings`.

## Reproduce

```bash
python tools/moments_report.py demo --png out/moments.png
python tools/moments_report.py song.ttml --audio song.flac --range 30-90 --frequency frequent --png out/moments.png
python -m pytest tests/test_moments.py
```

The report prints the moments and, for **every line**, its signals, its score and why it did or did not trigger (`trigger`, `covered`, `muted`,
`below_min_score`, `no_room_start`, `too_short_after_limit`, `cooldown`, `coverage`, `below_priority`). `--png` draws the line scores as bars, the three
thresholds, and every envelope in its tier colour (blue soft, orange medium, red peak; a white tick marks the key word of a peak).

## Live loudness

A plan built with audio carries the song's normalised RMS (about 100 KB per 4-minute song, inside the export job and the Album plans), so the glow breathes with
the music in the preview, the export and the Album without needing the experimental word-effects plan. A plan built without audio breathes neutrally.

## Pipeline

| Step | What happens | Code |
|---|---|---|
| 1. Signals | Each line gets six signals in 0..1 (a missing signal is left out, not zero) | `_line_signals` |
| 2. Score | Weighted mean of the signals that exist | `_combine`, `score_lines` |
| 3. Selection | Greedy by score; merge close lines; marks first; cooldown and coverage budget; peaks are rationed | `build_moments` |
| 4. Timing | Start on a downbeat (or a fixed anticipation), release on a downbeat, minimum duration, limits | `build_moments` |
| 5. Plan | `MomentPlan`: small picklable data, sorted moments, time-dilation table | `MomentPlan` |
| 6. Render | `Scene` reads the plan at the current song time into one reused `MomentState` (no per-frame allocation) | `MomentPlan.sample`, `marea/render/moments.py` |

Scores always use the **whole song** (chorus repetition, energy normalisation and the climax position need all of it). Only the selection depends
on the clip range.

### Signals and weights

| Signal | Weight | 1.0 means | Needs |
|---|---|---|---|
| `emotion` | 0.30 | Lines with the highest-priority emotion words of the wordfx library | wordfx library |
| `energy` | 0.20 | Loud and rising voice/music over the line | audio |
| `chorus` | 0.20 | The last line of a block repeated elsewhere (0.7 for the other lines of the block, 0.4 for a repeated single line) | lyrics |
| `held` | 0.15 | A word held 1.8 s or more (0 below 0.6 s); never for lines with approximate timings | exact timings |
| `climax` | 0.10 | Late in the song (ramps between 55 % and 85 %), scaled by the energy | lyrics, audio |
| `break` | 0.05 | An instrumental break of 2 s or more follows the line | lyrics |
| `silence` | 0.06 | The line starts within 1.5 s after a pause (a pause of 2.5 s or more scores 1): a dramatic re-entry | audio with pauses |
| `build` | 0.06 | The music is about to rise (energy of the next 1.6 s above the previous 1.6 s; 0.4 scores 1) | audio contrast curve |

Without audio the `energy`, `silence` and `build` weights drop out (they also drop out when the audio has no pauses or no contrast) and the others are renormalised, so the same song scores a little differently with and without its
audio. The report says which signals were available.

### Tiers

| Tier | Score from | Depth | Rule |
|---|---|---|---|
| soft | 0.28 (`min_score`) | 0.45 | below that a line never triggers |
| medium | 0.42 | 0.70 | |
| peak | 0.50 | 1.00 | at most `clamp(round(clip seconds / 75), 1, 3)` per clip; release 2.5 s instead of 2 s; breath beat, light leaks |

The user's **intensity** (0..1) scales the depth between ×0.5 and ×1.5 (capped at 1.5).

### Envelope

`start_ms` is where the anticipation begins and `end_ms` where the release begins; the **minimum duration** (6 s by default, 3–15 s) counts from
start to end, with the release on top.

| Phase | Default | Shape |
|---|---|---|
| anticipation | 0.75 bar, 500–2600 ms (1200 ms without a beat grid) | 0 → 0.2 |
| attack | 1300 ms | smoothstep 0.2 → 1 |
| sustain | until the phrase ends (+900 ms after the last word, up to 4 s into a following instrumental break for medium and peak) | 1 |
| release | 2000 ms (peak 2500 ms) | smoothstep 1 → 0 |

### Length: phrase or stanza

The Cinematic tab has a **Length** control. **Phrase** is the behaviour described above: the moment grows *forward* from the best line. **Stanza**
(the default for new projects and the four bundled Corrientes; anything saved before it keeps Phrase) makes a moment cover the emotional run of
its stanza, so it is longer and it also starts earlier:

1. `_stanza_bounds` cuts the lines into stanzas, because the lyrics model has no stanza structure: a cut falls between two lines when the gap is at
   least `stanza_gap_ms` (2.5 s), an audio pause crosses the gap, or one line is inside a repeated block (a chorus) and the other is not; a run
   with no cut is split after 8 lines or 40 s. It depends only on the lyrics and the analysis, so preview and export agree.
2. The trigger is still the best-scoring line (usually the last line of a chorus). The moment spans the stanza's first to last line that scores at
   least `stanza_line_score` (0.28), never across a line the user muted, and starts its anticipation before the first of them.
3. **Dissipation:** with audio, the sustain continues after the last strong line while the energy stays above `decay_ratio` (60 %) of the run's
   peak, for at most `decay_max_ms`, never into a pause or the next line's anticipation (this replaces the fixed hold into a break). Without audio
   it holds the usual 0.9 s tail and the break hold.
4. **Intensity arc:** the sustain is not flat any more. From the last strong line the intensity eases from 1 to `settle_level` (0.6) over the
   dissipation tail (`Moment.settle_ms`, at most 4 s), and the release then goes on from that level to 0, so the picture follows the emotion
   fading instead of staying at full strength and then dropping.
5. A stanza moment is long, so the coverage budget grows by `stanza_budget_factor` (1.4); the cooldown and the peak quota do not change. Limits
   (an Album track change or a clip range) shrink a stanza moment to fit instead of dropping it unless less than the minimum is left.

Lines closer than 1.5 s merge into one moment; a line within 2.5 s extends the moment until the minimum is reached. Moments never overlap: the
**cooldown** (silence between a release and the next anticipation) is 18 / 10 / 5 s for *rare / balanced / frequent*, and the coverage budget (share of
the clip under a moment) is 22 / 35 / 50 %.

## What a moment does

| Effect | At depth 1 | Setting |
|---|---|---|
| Camera push-in on the background | +6 % | always |
| Camera push-in on the lyrics | +2.5 %, capped so nothing leaves the lyric stage | always |
| Time dilation of the background | loses 65 % of its speed for the first 8 s of the sustain, then eases back to 35 % of that (never runs backwards) | *Slow motion* |
| Focus pull | non-active lines ×0.45 opacity, +4 blur; active line +4 % | always |
| Glow | ×1.6, breathing with the vocal energy (25 %) | always |
| Colour grade + vignette | saturation and a soft-light tint in the emotion colour (0.35), vignette 0.45 | *Colour grade* |
| Letterbox | bars of 7 % of the height (medium and peak), clear of the header, lyrics and watermark in 9:16, 16:9 and 1:1 | *Letterbox* |
| Held notes | the glow of a word of 0.9 s or more outlives it by 0.3–1.6 s while the voice stays above 60 % (0.8 s without audio) | always |
| Breath beat (peak) | ~0.45 s before the key word the background all but stops and the glow hushes; then the word lands with a bloom spike and a tiny punch | always |
| Letter tracking | the letters of the sung line open ~0.04 em each (a held word opens 1.5× more while it is held); the row spreads about its centre, never past its margins, and words push each other instead of overlapping | medium and peak |
| Light leaks (peak) | faint screen-blended radial lights in the emotion colour | *Colour grade* |
| Particles (peak) | 28 soft embers in the emotion colour rise slowly and sway behind the lyrics (alpha 0.55 at depth 1); fade at the top and bottom so the wrap never pops | *Colour grade* |

With a transparent background (alpha export) there are no bars, grade or leaks: only what lives on the lyrics.

## Reduced motion

With the Style tab's **Reduced motion** (seeded from the system setting) a moment keeps colour, light and bars and drops everything that moves: the
camera push-ins (background and lyrics), the focus line's growth, the letter tracking, the light leaks, the particles and the background slow motion.
The grade, vignette, focus pull (opacity and blur), glow (including the hush and the hit spike) and the letterbox fade stay. It follows the rule of the
engine and the word effects (colour, opacity and steady glow stay; movement goes). The Album has its own Reduced motion option in the video dialog
(seeded from the system setting), shared by the preview and the export.

## Editor shortcuts

- **Why a verse did or did not get a moment:** hover a verse in the list: after the line you read its moment score, what happened to it (starts a
  moment here, inside one, silenced by you, too weak, no room in this clip, too close to another, coverage full, another line was chosen) and its two
  strongest signals. It is the same data as `tools/moments_report.py`, for the clip you are previewing.
- **Previous / next moment** buttons next to the presets seek the preview to the build-up of the neighbouring moment and play.
- **Subtle / Balanced / Dramatic** set intensity and frequency together (0.25 + rare, 0.5 + balanced, 0.85 + frequent; `INTENSITY_PRESETS` in
  `marea/ui/editor/cinematic_tab.py`) and light up only while the controls match one.

## Corrientes (look presets)

A Corriente can carry the moments settings (enabled, intensity, frequency, length, minimum length, letterbox, slow motion, grade) in its own section,
**Cinematic moments**, next to Typography, Color, Background, Effects and Watermark. It follows the usual preset rules: a preset file without the
section changes nothing, *Apply only to…* can leave it out, and the *modified* indicator compares it too. The song's marks are never part of a
preset (they belong to the song). Applying a Corriente stores its values in the project's cinematic settings and updates the controls; an A/B
variant export plans the moments with the Corriente's values on a copy, and the project keeps its own. The moments still render only while the
Cinematic mode itself is on, and the four bundled Corrientes set them (Bajamar is the default look; all four use the Stanza length).

## Loops

A loop clip can show moments. Its plan is built for the loop range, so every envelope lies inside it and is 0 at both ends: the frame after the
last tick is the frame of the first one, and the wrap stays seamless (`tests/test_moments.py`, next to the existing loop seam tests). Everything
works except the background **slow motion**: it accumulates delay, which is not periodic, so a loop keeps the background on its own clock. The
state is sampled at the loop's source song time, so it is a pure function of the loop tick like the rest of a loop frame.

## Marking lines by hand

Right-click a verse in the Editor's verse list: **Force a cinematic moment here** (always triggers there, at least medium, exempt from the coverage budget),
**No cinematic moment here** (the line scores 0: it cannot trigger or merge) or **Automatic**. A dot on the verse shows the mark. Marks are saved with the project
(`moments.marks`, keyed by the line's start in ms) and honoured by the Album.
When the lyrics are replaced (a new TTML, a Lab preview) the marks of lines whose text survived follow them to their new start; the rest are dropped.

The **moments timeline** checkbox draws every moment, tier and envelope under the preview. It is a development aid: it never reaches the export.

## Clip range

The plan is built for the clip that is shown and exported: it is rebuilt when the verse selection or the loop changes, and `build_job(start, end)`
plans that exact range (so Anzuelo suggestions, the A/B variants and the full song each get their own plan, equal to what the preview shows for the
same range). Every envelope, from anticipation to release, lies inside the clip: a clip never starts or ends in the middle of a moment. Consequences:

- The first line of a clip cannot trigger (no room for the anticipation) and a moment needs its minimum duration plus the release before the clip ends:
  a very short clip may get no moment.
- The peak quota and the coverage budget are per clip.
- A moment in the full song may not exist in a sub-clip (and the other way round): the scores are the same, the room is not.

## Album

Each song has its own plan, built **once** in the parent process (`marea/album/moments.py::album_moment_plans`) and shipped inside the job to the
render workers, so a chunk never re-analyses audio and preview and export agree. For each song:

- Its audio is decoded and analysed once (about 1.6 s for a 4-minute track; cached by path, modification time and size, never persisted). A track that
  cannot be decoded falls back to lyrics and emotion only, with a warning in the log: it never fails the album.
- Anticipation starts after the transition into the song has finished and, by default, the release ends before the transition out of it opens, so a
  track change never cuts a moment. The transition length is the one of the video options (the preview uses the remembered value, like the export dialog).
- **Let moments flow through track changes** (video dialog, off by default; `album/bridge_moments`): the end limit of each song moves to the end of
  the transition window, so a strong last line is no longer shortened or dropped. Its grade, vignette, bars, glow and focus pull live in the song's own
  picture, which the crossfade already fades out, so the moment dissolves with the song instead of ending before it. A moment still never *starts*
  before the transition into its song has finished (the next song's clock is held at 0 until its own start), and while one is showing over a
  shared cover the two backgrounds are mixed instead of drawing only the first. Preview, export and the resume stamp all follow the option
  (`AlbumJob.bridge_moments` decides the plans; a different plan set restarts the chunks).
- The shared cover background runs on one clock across the boundary: the slow motion of earlier songs is subtracted, so it never jumps.

## Determinism

- Everything is a pure function of the song time (`engine.t`) and the plan; there is no wall clock, no random number and no state between frames.
- The plan is plain data (picklable) and the export builds the same plan the preview shows (`moments_for_range`).
- Frame parity is covered by `tests/test_moments.py` (scene vs export frame for frame, through the breath beat, the hit and held notes).

## Performance

At 1080×1920 the GPU baseline is ~11.3 ms/frame; a full moment (grade, vignette, bars, leaks, focus pull, bloom) adds about 1.6–2.0 ms.
The colour grade uses one `saveLayer` with a colour matrix (a saturation blend rect cost +2.7 ms), the bars, paints and rects are preallocated, and the
bloom cache key includes the glow quantum so a steady glow reuses its blur.

## Every knob (`MomentTuning`)

Change these in `marea/model/moments.py`; run `tools/moments_report.py` and the preview with the timeline overlay to see the effect.

| Knob | Default | Effect | Change it if… |
|---|---|---|---|
| `pre_bars` / `pre_default_ms` / `pre_min_ms` / `pre_max_ms` | 0.75 / 1200 / 500 / 2600 | anticipation length | the swell starts too early or too abruptly |
| `pre_level` | 0.20 | envelope height at the end of the anticipation | the anticipation is too visible or invisible |
| `attack_ms` | 1300 | rise to full | moments arrive too fast (raise) or too slowly (lower) |
| `release_ms` / `release_peak_ms` | 2000 / 2500 | fall back to normal | the picture snaps back (raise) |
| `merge_gap_ms` | 1500 | lines closer than this merge | moments fragment (raise) or swallow too much (lower) |
| `phrase_gap_ms` | 2500 | a related line this close extends a short moment | short phrases give moments that are too short |
| `stanza_gap_ms` / `stanza_max_lines` / `stanza_max_s` | 2500 / 8 / 40 | where a stanza ends (Stanza length) | stanzas are cut too often (raise the gap) or merge a verse and a chorus |
| `stanza_line_score` | 0.28 | a stanza line scoring at least this joins the moment's run | the run swallows weak lines (raise) or misses the start of the stanza (lower) |
| `decay_ratio` / `decay_max_ms` | 0.6 / 4000 | the sustain holds while the energy stays above this share of the peak, for at most this long | moments let go too early (lower the ratio) or hang on too long (raise it) |
| `settle_level` / `settle_max_ms` | 0.6 / 4000 | how far the intensity eases off while the emotion dissipates, and over how long | the fade-out feels abrupt (lower the level) or the moment never feels at full strength (raise it) |
| `stanza_budget_factor` | 1.4 | coverage budget multiplier for Stanza length | long moments keep being dropped by `coverage` (raise) |
| `tail_hold_ms` / `break_hold_cap_ms` / `break_ms` | 900 / 4000 / 2000 | how long a moment holds after the last word and into a break | moments end too soon after the voice |
| `bar_snap_start` | (0.25, 1.25) | bars before the line where the start may snap | snapped starts feel too early or too late |
| `cooldown_s` | (18, 10, 5) | silence between moments (rare / balanced / frequent) | too many moments in a row |
| `max_coverage` | (0.22, 0.35, 0.50) | share of the clip under a moment | the clip is "always in a moment" |
| `peak_per_s` / `peak_max` | 1/75 / 3 | peak quota per clip | too many or too few peaks |
| `min_score` / `medium_score` / `peak_score` | 0.28 / 0.42 / 0.50 | tier thresholds | tune first with the report: lines near a threshold are the ones that flip |
| `w_emotion`, `w_energy`, `w_chorus`, `w_held`, `w_climax`, `w_break` | .30 .20 .20 .15 .10 .05 | signal weights | the picks do not match what you feel is the emotional line |
| `held_ms` / `climax_from` / `chorus_similarity` | (600, 1800) / (.55, .85) / 0.80 | signal ranges | held notes or repeated lines are not detected |
| `tier_depth` / `intensity_range` / `depth_max` | (.45, .70, 1) / (0.5, 1.5) / 1.5 | overall strength | everything is too dramatic or too subtle |
| `bg_zoom` / `lyric_zoom` | 0.06 / 0.025 | camera push-in | the push is too strong (first thing to lower) |
| `dilation` | 0.65 | background speed lost | slow motion is too noticeable |
| `dilation_hold_s`, `dilation_ease_s`, `dilation_floor` | 8, 4, 0.35 | how long the full slow motion lasts, how long it takes to ease back and how much of it stays | a 30 s stanza moment still crawls (lower `hold_s` / `floor`) or the slow motion fades too soon (raise them) |
| `inactive_opacity` / `focus_blur` / `line_scale` | 0.45 / 4 / 0.04 | focus pull | neighbouring lines are too dim or too blurred |
| `glow` / `breath` | 0.60 / 0.25 | glow gain and its breathing with the voice | the glow is too hot or flat |
| `grade` / `vignette` / `letterbox` | 0.35 / 0.45 / 0.07 | grade strength, vignette, bar height | the look is too heavy |
| `held_word_ms`, `hold_ext_*`, `hold_rms_ratio`, `hold_glow` | 900, 800/300/1600, 0.6, 1.0 | held-note glow | the glow lingers too long or ends with the word |
| `breath_ms`, `breath_dip`, `breath_time_stop`, `hit_*` | 450, .45, .92, … | peak breath beat and its hit | the hush is too long or the hit too hard |
| `spacing`, `spacing_margin`, `hold_spacing` | 0.04, 0.8, 1.5 | letter tracking of the sung line (em per letter), the share of the row's free margin it may use, and the extra opening of a held word | letters shimmer or crowd (lower `spacing`), a held note barely opens (raise `hold_spacing`) |
| `leak`, `leak_radius` | 0.16, 0.55 | light leaks | leaks are too visible |
| `particles`, `particle_alpha` | 28, 0.55 | embers behind the lyrics (peaks) | the embers read too busy (lower both) or are invisible on a bright cover |
| `particle_radius`, `particle_rise`, `particle_sway` | (0.004, 0.011), (0.012, 0.04), 0.02 | ember size, speed and drift | they look like snow (lower `rise`) or dust (lower `radius`) |

**If it is too dramatic**, lower in this order: `bg_zoom`, `glow`, `grade`, `dilation`, `letterbox`, then the *Intensity* slider. **If it is too subtle**,
raise the intensity slider first, then `frequency`, then the same knobs.

## Calibrating on a real song

1. `python tools/moments_report.py song.ttml --audio song.flac --png out/moments.png`
2. Read the `LINES` table: a line you expected to be strong that sits at `below_min_score` shows which signal is low; one that is a `cooldown` or
   `coverage` loser needs `frequency` or the cooldown, not the weights.
3. Use *Force a cinematic moment here* / *No cinematic moment here* for the odd line, change a weight only if the same misjudgement repeats across songs.
4. Check the result in the preview with the moments timeline overlay on.
