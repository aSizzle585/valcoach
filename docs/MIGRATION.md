# Migration plan: v0.1 → v0.2

> **Status:** Phase 0 is done. Phase 1 (approved, live API spend capped at $1) starts in a new session. The in-game FPS A/B runs before Phase 2.
> Target design: [ARCHITECTURE.md](ARCHITECTURE.md). Settings: [SETTINGS.md](SETTINGS.md).
> Nothing gets deleted without asking at that phase. Every deletion is marked **[ask]**.

Each phase leaves a working tool behind and ends with a check that has to pass before the next phase starts.

## Decisions (2026-12-05, after the Phase 0 report)

1. **Minimap: no settings change, for you or anyone.**
   - Support every minimap mode, starting with yours (rotate on, keep player centered on).
   - Detect the mode and scale automatically from the first rounds.
   - Rotating/centered: save only small minimap crops live. After the match:
     1. Register each crop against the map's reference image.
     2. Initialize from spawn at round start.
     3. Track with a small local rotation/translation search per frame.
     4. Smooth forwards and backwards over the round, and mask ability overlays and coloured icons.
     5. Map ally and enemy icons through the same transform.
   - Fixed/non-centered is supported too.
   - Measure accuracy against the answer key's positions at each kill. Docs: ARCHITECTURE.md §5.2.1, SETTINGS.md.
2. **Invisible setup:** automatic HUD layout and scale detection from the first match. Manual calibration only as a fallback. First run: open the app, play.
3. **Live work is minimal.**
   - Live: detect kills, deaths and round boundaries, and protect buffer segments around them.
   - After the match: minimap tracking, round scoring, clip cutting, and deleting protected segments that didn't make the cut.
4. **More test matches:** one command records your next 2–3 real matches with your normal settings: native-resolution HUD crops plus video, outside git (see "Test data" below).
5. **In-game A/B** runs before Phase 2; Phase 1 doesn't depend on it. The script prints how long it will run and writes one result file to paste back.
6. **Accuracy:**
   - (a) HUD reads always come from native-resolution crops, never the downscaled recording.
   - (b) The one false death was investigated and is now a test case.
   - (c) Once the new matches exist, re-score with them as a held-out test set: no templates or thresholds are built from them.
7. **Privacy:** before committing `tests/answer_key/` and `tools/`, add an automatic check (pytest + pre-commit hook). It fails on:
   - images outside a masked-fixtures folder
   - your Riot ID, other players' names, or PUUID/match-ID-shaped strings

   Raw recordings, frames and downloaded match data go in `.gitignore`. Never commit `config.toml`, `guide/`, `.claude/`, `data/` or any PDF.
8. **Phase 1 live API tests are approved, with total spend capped at $1.** Report the actual cost.

## Where each v0.1 module goes

| v0.1 module | Where it goes |
|---|---|
| `watcher.py` | Replaced by `orchestrator.py` (Phase 4) **[ask]** |
| `capture/obs.py` | Replaced by `recorder/` (Phase 4) **[ask]** |
| `riot/local.py`, `riot/remote.py`, `sources.py` | Removed from the app per D1 (Phase 4) **[ask]** |
| `riot/models.py` | Used by `tools/` to read `tests/answer_key/` |
| `riot/assets.py` | Becomes `gamedata/` |
| `sessions.py`, the alignment code in `analysis/timeline.py` | Removed when the shared-clock recorder goes live (Phase 4) **[ask]** |
| `analysis/scoring.py` | Becomes `clipper/scoring.py` (rules re-targeted to HUD events) |
| `media/clips.py` | Becomes `core/ffmpeg.py` + `clipper/export.py` |
| `pipeline.py` | Becomes the orchestrator's post-match queue (Phase 4) **[ask]** |
| `coach/openai_coach.py`, `anthropic_coach.py`, `client.py`, `prompts.py`, `packet.py` | **Both providers stay.** They become `coach/providers/*` behind one interface (Phase 1) |
| `reference/benchmarks.py` | Moves to `coach/knowledge/` |
| `report/html.py` | Replaced by `app/` (Phase 5) **[ask]** |
| `storage.py`, `config.py`, `doctor.py` | Become `core/storage.py` (+ `api_calls`), the new config, and doctor |

## Phase 0: Freeze and prepare (done)

- [x] Commit the alignment fix and tag `v0.1.0` (`d0e04ce`).
- [x] Update the docs and CLAUDE.md with the new rules.
- [x] **Answer key:** `tools/make_answer_key.py` → `tests/answer_key/3bb4bdbb.json` (Haven Swiftplay, has video) and `453dcba9.json` (no video).
  - It keeps only the modelled fields and replaces account ids with pseudonyms (`me`, `allyN`, `enemyN`).
  - It drops names, tags, party ids and the match id, and turns game-asset UUIDs into readable tokens (`agent:Clove`, `weapon:Vandal`, `asset:N`).
- [x] **Privacy guard:**
  - `tools/privacy_check.py` runs from `tests/test_privacy.py` and from the pre-commit hook (`tools/install_hooks.py`).
  - Its denylist is built from local, never-committed sources: `%LOCALAPPDATA%\ValCoach\dev\privacy_denylist.txt` plus v0.1's `data/matches/*` ids.
  - The image, video and recording patterns plus `match.json`/`meta.json` are in `.gitignore`.
  - The check passes on everything to be committed, and a scan of all 45 file versions in git history found nothing.
- [x] **S1 recorder spike** (`tools/spikes/s1_capture.py`) on the desktop. The A/B mode prints its duration and writes one `s1_result.txt`, with Valorant's FPS counter read by Windows' built-in OCR (tested on v0.1 frames: 11/11 read correctly).
- [ ] **S1 in-game A/B:** you run it before Phase 2.
- [x] **S2 HUD spike** (`tools/spikes/s2_hud.py`) against the answer key; the false death was investigated and fixed (below).
- [x] **S3 minimap spike** (`tools/spikes/s3_minimap.py`): mode detection and post-match tracking for your rotating + centered minimap, scored against the answer key (below).
- [x] **Test-data recorder** for your next matches (`tools/record_matches.py`, below).

### Results: S1, recorder cost

The spike runs one ffmpeg process: `ddagrab` at 2560×1440 60 fps → `h264_nvenc` (p4, CQ 23, 1 s GOP) → 2 s MPEG-TS segments plus a full-frame 4 fps HUD tap. It ran at below-normal priority on the RTX 4070 SUPER, 60 s on the desktop:

| Measure | Result |
|---|---|
| ffmpeg CPU (share of the whole CPU) | 0.6% median, 2.3% p95 |
| NVENC encoder load | 21% (a separate chip from rendering) |
| GPU load | 26% vs 21% baseline → about +5 points |
| Segment length | exactly 2.000 s; ring pruning works |
| HUD tap | 4.0008 fps, 12 ms drift over 60 s, so frame index × 0.25 s is a usable clock |

**Evidence already on disk:** your v0.1 match was recorded by OBS (1080p60 NVENC), and Valorant's own counter read **144 FPS in 31 of 32 samples** (one 142). You play capped at 144, so there's headroom.

**Still needed: the in-game A/B (before Phase 2).** In the Range, with Valorant's FPS counter on, run:

```
.venv\Scripts\python tools\spikes\s1_capture.py --ab 4
```

- It prints how long it will run (about 8 minutes), shows nothing while it runs, then prints the path of **one file to paste back**: `%LOCALAPPDATA%\ValCoach\spikes\s1\<time>\s1_result.txt`.
- It alternates 60 s with the recorder on and 60 s off, while a tiny 1 fps grab of the FPS-counter corner runs in both phases, so the difference is the recorder's cost.
- Valorant's counter is read with Windows' built-in OCR. The file holds the FPS median, mean, p5 and min for each phase, the change in %, the CPU/GPU/encoder load, the segment timing and the HUD-tap drift.
- Run it twice: once with your normal 144 cap (does it stay pinned?) and once uncapped (how much headroom does it cost?).
- The plumbing was tested on the desktop: it ran 2 minutes, wrote the file, and reported 116 FPS samples as unreadable, as expected with no game running.

### Test data: recording your next matches (decision 4)

One command; leave it running while you play your 2–3 matches, then press Ctrl+C:

```
.venv\Scripts\python tools\record_matches.py
```

- **Where:** `%LOCALAPPDATA%\ValCoach\testdata\<YYYYMMDD-HHMMSS>\`, outside the repo (and `.gitignore` also blocks the file types).
- **What's saved:**
  - `video_*.mkv`: full screen, native 2560×1440, 30 fps, HEVC
  - `hud_*.mkv`: four native-resolution crops at 4 fps, near-lossless (top bar 1520×146, kill feed + death recap 720×826, minimap + buy panel 640×960, bottom bar 2560×188)
  - `samples/*.png`: lossless PNGs of the top bar and kill feed every 10 s, to check near-lossless reads against raw pixels
  - `session.json`, `recorder.log`
- **Disk:** about 5–9 GB per hour of play (game footage compresses worse than the desktop test, which used about 2.5 GB/h). Three competitive matches ≈ 10–18 GB. You have about 64 GB free, and it stops by itself below 20 GB free, after 4 hours, or when VALORANT closes. If you relaunch, it starts a new recording in the same session.
- **What you see:** it prints at start and at the end only; nothing while you play. It records whenever the VALORANT process is running, menus included, at below-normal priority. One ffmpeg process, GPU encoder.
- **Match data:** after you press Ctrl+C it downloads Riot's match data for the matches you played in that window, using v0.1's dev-only code (your own matches, about 3 requests each), into `riot/` in the session folder. Those become anonymized answer keys for the held-out test set. `--no-match-data` skips this; `--fetch-only <session folder>` does it later if the Riot Client was closed. This is a dev tool, not the app: the app itself never calls Riot (R1).
- **Tested:** a 25 s desktop run produced the 4 named streams at native sizes and exactly 4 fps (100 frames), the 2560×1440 30 fps video, and the PNG samples.

### Results: S2, HUD reading accuracy

One full match (Haven Swiftplay, 7 rounds, 11 min), read at 4 fps (2,716 frames). Scores are against the answer key, aligned with v0.1's measured offset (±0.5 s). "1080p" is OBS's downscale of your 1440p screen; "720p" is a further downscale with the same region fractions and templates.

| Reader | 1080p | 720p |
|---|---|---|
| Round starts (timer votes, clustered) | all 7 within 1.1 s (errors 0.36–1.06 s), 1 false | all 7 within 1.1 s, 0 false |
| Timer, single frame, within ±1 s | 59% | 75% |
| Score, single frame, exact | 93% | 68% |
| Alive counts (top-bar portraits), exact | 97.8% | 97.8% |
| Your kills (kill feed, slot logic) | 7/7, 0 false | — |
| Your deaths (kill feed, slot logic) | 7/7, 0 false | — |
| CPU per frame, all four readers | ≈1.7 ms | ≈1.7 ms |
| Black bars (85 frames × native/21:9/16:10/32:9) | pixel-exact | — |

Findings that shaped the design:
- **Dead players' portraits vanish** rather than greying out, so the alive count is the number of textured slots.
- **Kill-feed entries sit in fixed slots, and your portrait has a solid yellow background.** On the left means your kill, on the right your death, and both sides a Clove revive.
- **Clove revives create a second death in the same round**, at 266 s and 641 s. v0.1's `my_death` only took the first. The reader caught both, and the answer key now counts every death.
- **Single-frame timer reads are noisy** because the translucent box shows the scene behind it. Clustering every read into a round start fixes that at the events level.
- **Credits show bottom-right during rounds too.** In the buy phase the buy menu shows each teammate's credits, and your death shows a "KILLED BY …" recap with the combat report.
- **Team chat (bottom-left) shows player names.** It's added to the masked areas.

**The false death (decision 6b):**
- **What happened:** at 640 s one death entry of yours was already on screen. A red damage tint turned your yellow portrait orange (hue ~11, next to the red bars below 8), so for three frames the reader didn't see that entry. When the next real death arrived, the count jumped 0 → 2 and counted both as new.
- **Two fixes were tried and rejected:**
  - "Count only growth above the highest count in the last 2 s" fixed it, but missed the Clove-revive second death at 266 s, where the old entry faded out just as the new one appeared.
  - Identifying entries by portrait colour was noisy (5–7 false events).
- **Kept: slot logic.** The feed only appends at the bottom and only moves entries up, so each entry is matched one-to-one to a known entry in the same or next slot within 2 s.
- **Result:** kills 7/7 and deaths 7/7, zero false.
- **Test case:** `tests/test_hud_killfeed.py` replays the 12 masked frames (`tests/fixtures/masked/killfeed_clove_double_death/`, names removed by `tools/mask_fixtures.py`, reader output unchanged by masking) plus synthetic unit cases.
- **Still open for Phase 3:** compensating for the tint itself.

**Native resolution (decision 6a):** the 720p column above is kept only as the reason for the rule. From now on, reads come from native-resolution crops (the live tap; `record_matches.py` saves them).

**Caveats:**
- This is one match.
- The digit templates were labeled by eye from the same recording, so the timer and score figures are optimistic. They'll be re-scored on the held-out matches (decision 6c).
- Health, abilities, credits, combat report and plant/defuse aren't measured yet (Phase 3).

### Results: S3, minimap tracking with your settings (rotate on, keep player centered on)

Spike `tools/spikes/s3_minimap.py` on the v0.1 Haven recording. The crops are the 1080p downscale here, because that's all v0.1 recorded; the held-out matches will use native crops.

**Reference image:** v0.1's static-asset source already had it. valorant-api.com's map data, cached by v0.1, includes each map's minimap image URL (`displayIcon`) and the world↔image transform constants; v0.1 just never downloaded the image. The spike fetched Haven's from the same public site into `%LOCALAPPDATA%\ValCoach\cache\gamedata\`. Formula check: 19 of 21 Haven callouts and all 37 of your answer-key positions land on the map floor.

**Automatic detection,** from the crops alone, with no settings:

| Detected | Result |
|---|---|
| Minimap ring | centre (227.6, 248.0), radius 208 px (at 1080p): the static ring is sharp in the average of 300 frames |
| Centered? | yes: your icon keeps landing on the ring centre |
| Map moves? | yes: map-floor correlation between frames 1 s apart is 0.36 (a fixed map would be ≈1) |
| Rotating? | yes: the tracked rotation varies widely across the match |
| Scale | 0.380 minimap px per reference px at 1080p, found by a coarse-to-fine search during spawn initialization (my by-eye estimate was 0.375) |

**Accuracy** against the answer key's positions and `viewRadians` at the 37 kill moments where you were alive:

| | Median | p75 | p90 | Share |
|---|---|---|---|---|
| Position error | **0.86 m** | 1.16 m | 2.31 m | 86% within 2 m, 97% within 5 m |
| Facing error | **4.0°** | 11.8° | 22.2° | 89% within 20° |

- **Facing needed no fitted offset.** The best global offset is 1°, so the rotation of a rotating minimap really is your facing.
- **A bug the measurement caught:** the first facing numbers looked random (median 80°). The minimap-"up" vector had its x-component sign flipped, and correcting the formula brought it to 4.0°.
- **Remaining outliers:** a 6 m miss at a moment where the tracker had lost lock (match score −1), and a few 2–4 m errors during fast movement. Fast flicks during fights are the main facing outliers; the kill moments are exactly when aim moves fastest, and the answer key's own alignment is ±0.25–0.5 s.
- **Speed:** 211 ms per frame on one thread, so this 11-minute match took ~10 minutes. That's acceptable post-match, but a 40-minute competitive match would take ~35 minutes. Phase 3 plans:
  - track only live-round frames (skip buy phase after spawn, and dead/spectating time)
  - run rounds in parallel at below-normal priority between matches
  - try 2 fps tracking with interpolation
- **Ally icons** (first pass): teal-ring blobs are mapped through the same transform. Of 80 ally positions at those kill moments, 71% had a mapped icon within 5 m, with a 3.6 m median error among those. Weaker than your own position; Phase 3 will detect icons by their portrait template and ring centre instead of colour blobs, and add enemy icons, which have no ground truth unless spotted.

**Your settings stay as they are** (decision 1). With your rotate-on, centered-on minimap, position comes out under 1 m and facing about 4° at the median. Fixed and uncentered modes are simpler (a direct icon lookup) and will be validated on short recordings made with those settings in Phase 3.

## Phase 1: Both providers behind one interface (needs your OK)

- `coach/client.py` with `report()` / `followup()`, plus `coach/providers/openai.py` and `coach/providers/anthropic.py`, built from v0.1's two coach modules. **Nothing deleted.**
- `coach/keys.py`: `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` from the environment. If both are set, `[coach] provider` picks (default `openai`). Never written or logged.
- **Fix the cost math for both providers.** OpenAI's `input_tokens` includes cached and written tokens; Anthropic's excludes them. Add `pricing.py` with cached-read and cache-write prices.
- Per-call token logging to `api_calls` and `logs/api_calls.jsonl`: input / cache read / cache write (by TTL) / output / reasoning, cost, model, request id, duration, stop reason, raw usage.
- Cache settings per provider (Anthropic breakpoints; OpenAI automatic caching, `prompt_cache_key`, TTL), and a test that a second identical request shows cache reads.
- **Live API tests (approved; total spend capped at $1; report the actual cost):** whether strict structured output and a `get_frames` function tool work together in one request on each provider; image token counts for a masked 1280×720 keyframe on gpt-6.2-sol and claude-opus-5-5; and that a repeated request shows cache reads. Track spend from the `api_calls` log as you go, and stop before $1.
- `core/gate.py`: coach calls refuse to run while `LIVE`.
- **Exit:** fake-client tests for both providers check request shape, usage normalization and cost math with each provider's field semantics, that no key appears in logs, and the `LIVE` refusal. A real v0.1 post-game run on OpenAI writes an `api_calls` row with sensible cached and uncached numbers.

## Phase 2: recorder/

- Ring (240 s), protecting segments by **move or copy, never hard link**, supervisor, encoder probe, `core/game.py`, `core/priority.py`, `core/paths.py` (`%LOCALAPPDATA%\ValCoach`).
- Tests on `testsrc` + libx264.
- **Exit:** a full match with on-time pruning and no FPS loss in the S1 A/B.

## Phase 3: hud/ + events/, offline

- **Automatic layout detection** (`hud/layout_detect.py`): game area, HUD scale, timer/score/portrait/kill-feed positions, and the minimap's position, radius, mode and scale. Cached in `layout.json`, with a manual fallback only if detection fails.
- **Readers**, all on native-resolution crops: timer/score/portraits → kill feed (slot logic, plus tint compensation) → credits and buy panel → combat report → health → abilities.
- **Minimap tracker for every mode** (from S3):
  - rotating + centered (yours) first
  - then the other three modes, using recordings made with those settings (a short Range session per mode is enough)
- Events builder (live subset + post-match batch), `valcoach replay <video>`, and an accuracy harness against `tests/answer_key/`.
- **Held-out evaluation (decision 6c):** templates and thresholds come only from the v0.1 match. The matches recorded with `record_matches.py` are scored once, untouched, as the test set.
- **Exit:** on the held-out matches, round boundaries within ±1 s, ≥95% recall/precision for your kills and deaths, and minimap position/facing errors reported per match.

## Phase 4: clipper/ + live wiring

- **Live (minimal, decision 3):** detect kills, deaths and round boundaries, and protect buffer segments around them by moving or copying them out of the ring. Minimap crops are saved; nothing else runs.
- **After the match:** minimap tracking → full timeline → scoring (including the economy/damage rules from credits and the combat report) → clip export (`clip.mp4`, `clip.json`, masked keyframes) → **delete protected segments that didn't make the cut**. The `get_frames` tool is fed from the kept segments.
- Orchestrator and post-match queue (suspends when `LIVE`).
- **[ask]** Delete `watcher.py`, `pipeline.py`, `capture/obs.py`, `sources.py`, `riot/local.py`, `riot/remote.py`, the alignment code in `sessions.py`/`analysis/timeline.py`, their tests, and `obsws-python`.

## Phase 5: app/ review UI

- Local web UI with markers, a placeholder while `LIVE`, and escaping.
- **[ask]** Delete `report/html.py` and the `report` command.

## Phase 6: voice

- In-app push-to-talk, speech-to-text, `followup` on the cached context, text-to-speech, and seeking to the moment being discussed.

## Phase 7: Cleanup

- README, config and dependencies (add `opencv-python-headless`, `numpy`; drop `obsws-python`). **[ask]** Remove dead tests and config keys.

## Phase 8: One .exe

- **Build:** PyInstaller `--onefile` spec in `packaging/`. One entry point runs the tray/orchestrator and serves the review UI.
- **Bundled ffmpeg:** a trimmed build (ddagrab, hwdownload, the NVENC/AMF/QSV encoders, h264 decode, segment/mpegts/mp4 muxers, the concat demuxer, mjpeg), extracted once to `%LOCALAPPDATA%\ValCoach\bin` and checked by hash.
- **Missing-API-key screen:** explains how to set `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` as a user environment variable, then restart. Recording still works without a key.
- **First run = open the app, play (decision 2).** The monitor, encoder, HUD layout, scale and minimap mode are all detected automatically, and the disk budget has a sensible default. No setup screens. Manual calibration appears only if detection fails.
- **Voice models** download on first use into `%LOCALAPPDATA%\ValCoach\models`, with a progress display and checksum.
- **Riot disclaimer:** shown on first run and in "About": not endorsed by Riot; screen capture only; feedback only after matches.
- **Release checklist:**
  - Code signing (an Authenticode certificate) to reduce SmartScreen and antivirus flags.
  - VirusTotal check of the signed exe.
  - Register the product on the Riot Developer Portal and follow its third-party policy, before any public release.
  - Clean-machine test (fresh Windows user, no Python, no ffmpeg on PATH).
  - Check the exe size and its startup extraction time.
  - Confirm `%LOCALAPPDATA%\ValCoach` is the only place written.
  - Confirm the uninstall/cleanup notes.
  - Tag `v0.2.0`.

## Deletion checklist

Nothing below happens until you say yes at that phase.

| Phase | To delete |
|---|---|
| 1 | nothing |
| 4 | `watcher.py`, `pipeline.py`, `capture/obs.py`, `sources.py`, `riot/local.py`, `riot/remote.py`, the alignment code in `sessions.py` and `analysis/timeline.py`, their tests, `obsws-python` |
| 5 | `report/html.py`, the `report` command |
| 7 | leftover config keys and dead tests |
| never without asking | anything in `data/`, `%LOCALAPPDATA%\ValCoach`, or your recordings |
