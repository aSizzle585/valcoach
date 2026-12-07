# Migration plan: v0.1 → v0.2

> **Status:** Phases 0 and 1 are done. Phase 1's OpenAI live checks ran (results below); the Anthropic live checks are **pending a key**. **Phase 2 is done.** The default recorder is WGC capture shrunk to 1080p inside the capture, at 30 fps, CQ 28. Uncapped it costs −4.3% median FPS; at the 144 cap there's no median loss. It writes 42 MB/min. Of its two carried items, the 1% lows at the cap were settled in Phase 3a; the full-match check hasn't been run yet. **Phase 3 is split into 3a (HUD capture cost, layout detection, readers, events, HUD accuracy) and 3b (minimap).** **Phase 3a is done** (2026-12-06): automatic HUD layout detection, readers on native-resolution crops, events, `valcoach replay` and a HUD accuracy harness. The in-capture HUD crop is the recorder default (−3.2% 1% lows at the 144 cap; target relaxed to 4%). On the first held-out matches round starts were all within 0.21 s, but kills (6/8) and deaths (10/11) missed the 95% exit, with no false events; you accepted that, and the fixes are in the [Backlog](#backlog-accuracy-and-speed). **Phase 3b is done** (2026-12-06): the minimap tracker runs at ~20 ms per frame (was 211) in 4 background workers, recognises the map from the minimap alone, tracks every minimap mode, and pauses when a match starts. Held out: position 0.58–0.67 m median, facing 0.9–1.8°, allies within 5 m 76% overall (Lotus alone 67%). A 44.5-minute recording is post-processed in 106 s (target < 5 min). **Next: Phase 4 (clipper + live wiring).**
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
8. **API budget (replaces the $1 Phase 1 cap).** $5 of OpenAI credit has to last until release. Rules are in CLAUDE.md ("API budget"):
   - live calls need no asking, within budget, and every one goes in the ledger `data/api_spend.csv` (gitignored; `tools/api_ledger.py`)
   - development total **$3.00**, per phase **$0.50**, and **$2.00 reserved** for the Phase 8 release test; over a cap, stop and ask
   - cheapest suitable model for tests; record each live response once as a fixture and replay it; smallest inputs
   - normal pytest never touches the network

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
| `coach/openai_coach.py`, `anthropic_coach.py`, `client.py`, `prompts.py`, `packet.py` | **Both providers stay.** Done in Phase 1: the two coach modules are now `coach/providers/openai.py` and `anthropic.py` behind `client.py` |
| `reference/benchmarks.py` | Moves to `coach/kb/` (Phase 4.5) |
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
- [x] **S1 in-game A/B:** run uncapped; result below. The 144-cap run is still to do (Phase 2 needs it for its target).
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

**In-game A/B result (2026-12-05, Range, uncapped, 2560×1440, recorder 1440p60 `h264_nvenc`):**

| Measure | Recorder off | Recorder on | Change |
|---|---|---|---|
| Client FPS, median | 688 | 520 | **−24%** |
| Client FPS, 5th percentile | 399 | 324 | −19% |
| ffmpeg CPU, median | n/a | 0.7% | |
| NVENC encoder load | 0% | 19% | |
| Disk writes | | 327 MB/min | |
| FPS-counter reads unreadable | | | 18% (84 of 467) |

- The median is the figure to trust. The mean is distorted (1,340 off / 788 on) by misread digits in the counter OCR.
- A 24% loss uncapped is real but is a loss from 688 FPS: at 520 FPS there's still 3.6× headroom over a 144 cap. What it says is that capture/encode isn't free on the GPU, so Phase 2 has to find where it comes from (below).
- Full result: `%LOCALAPPDATA%\ValCoach\spikes\s1\20261205-195132\s1_result.txt`.
- **Not measured yet:** the same A/B at your normal 144 cap.

(Original instructions for the A/B, kept for the 144-cap run.) In the Range, with Valorant's FPS counter on, run:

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
- **Match data (on by default):** after you press Ctrl+C it downloads Riot's match data for the matches you played in that window, using v0.1's dev-only code (your own matches, about 3 requests each), into `riot/` in the session folder. Those become anonymized answer keys for the held-out test set. `--no-match-data` skips this; `--fetch-only <session folder>` does it later if the Riot Client was closed. This is a dev-only answer key for your own matches, not the app: the shipped app never calls Riot (R1).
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

## Phase 1: Both providers behind one interface (done; Anthropic live checks pending a key)

**Built** (nothing in the app's behaviour changed except that coaching now goes through the new client):
- `coach/client.py`: `CoachClient.report()` and `.followup()`, a `get_frames` tool loop (`frames_mode = "tool"`; `"inline"` stays the default and sends keyframes like v0.1), `count_input_tokens()` for the dry run.
- `coach/providers/openai.py` and `anthropic.py`: v0.1's two coach modules moved with `git mv` and rebuilt behind one `Provider` interface. Request building is a pure function per provider, so tests check the exact request shape.
- `coach/keys.py`: `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` from the environment; if both are set, `[coach] provider` picks. Keys are never in a repr, log, row or error message (`core/logs.py` redacts key-shaped strings).
- `coach/pricing.py`: prices and cost math for both providers, normalizing each one's usage (OpenAI's `input_tokens` includes cache reads/writes, Anthropic's excludes them). Models without verified cache prices are billed at the plain input price, so the estimate is an upper bound. gpt-6-luna was added from OpenAI's model page ($0.10 / $0.01 cached / $0.125 write / $0.50).
- `coach/calllog.py` + `storage.py`: every call, failed ones included, writes a row to `api_calls` and a line to `logs/api_calls.jsonl`: input / cache read / cache write (by TTL) / output / reasoning, cost, model, request id, duration, stop reason, raw usage. Refusals and truncations keep their tokens.
- Cache settings: Anthropic gets two breakpoints (system prompt 1 h; match context 5 min, or 1 h with `cache_ttl = "long"`). OpenAI caches automatically; the client sets a stable `prompt_cache_key` and, only for `cache_ttl = "long"`, `prompt_cache_options.ttl = "12h"`.
- `core/gate.py`: every coach call and the dry-run count call `gate.require_post_match()` and refuse while `LIVE`. The orchestrator that sets `LIVE` arrives in Phase 4; a bare process stays in `NO_GAME`.
- **Budget tooling:** `tools/api_ledger.py` (caps), `tools/live_phase1.py` (the live checks: image tokens, strict output + tool, the same at high effort, cache repeat, long TTL, a real v0.1 packet run; records fixtures once into `tests/fixtures/live/`, skips what's recorded), `tools/live_fixtures.py`. `tests/conftest.py` blocks sockets and clears keys in every test.
- Tests moved from the per-provider v0.1 tests to the one interface (same failure cases): `test_coach_errors.py`, `test_coach_client.py`, `test_coach_pricing.py`, `test_live_tooling.py`. The live script itself is tested offline end to end with fake SDK clients.

**Live checks, OpenAI (2026-12-05, new key, `gpt-6-luna` except where noted).** Fixtures are in `tests/fixtures/live/` and replay in pytest.

| Question | Result |
|---|---|
| Strict structured output **together with** a `get_frames` tool in one request | **Works.** One request carried both; the model made one `get_frames` round trip and the next turn returned a schema-valid report. The recorded `function_call` replays through `CoachClient` in a test. |
| Replaying reasoning items with `store=False` in a tool loop | **Works at the real coaching effort (`high`).** The first turn was `[reasoning, function_call]`; we sent the reasoning item back with `include = ["reasoning.encrypted_content"]` and the second turn was accepted. (At effort `low` the first turn had no reasoning item, so it proves nothing there.) |
| Image tokens for a 1280×720 frame (free count endpoint) | **1,105 tokens** on both `gpt-6.2-sol` and `gpt-6-luna` (frame vs text-only request). Matches the ~1,100 estimate for the 1.2× patch model. |
| Repeated identical request shows cache reads | **Yes.** Call 1: 2,217 tokens written, 0 read. Call 2: **2,217 of 2,220 read**. In a tool loop the second turn also read the first turn's 2,354-token prefix and wrote only the new 652. |
| `prompt_cache_options` accepted on `gpt-6-luna` | **Yes**, with `ttl: "12h"`: the 2,217 written tokens were counted as `ttl_12h_tokens`. |

- **Caching has a cost on the first call.** OpenAI writes the cache automatically and bills those tokens at the write price. On luna that's $0.125 vs $0.10 per million, +25% on the input of a one-off request; the saving comes only when the prefix repeats (reads are $0.01). It's not worth fighting for a once-per-match report, but it matters for tool loops and follow-ups, which do repeat the prefix. Not tested whether a follow-up with a different output schema keeps the report's cache (Phase 6).
- **Pricing check:** hand-calculated from the raw usage for three live rows (e.g. cache_repeat call 2: 3 × $0.10 + 2,217 × $0.01 + 1,142 × $0.50 per million = $0.000593); `pricing.py` agrees.

**Exit item, real v0.1 post-game run:** `python -m valcoach analyze <id>` on the cached Swiftplay match `453dcba9`, with `gpt-6-luna`, effort low, no recording so no frames (run on a temporary copy of its cached match data, so your earlier `gpt-6.2-sol` report wasn't overwritten):
- It wrote one `api_calls` row: **4,675 input tokens = 3 uncached + 0 cache-read + 4,672 cache-written (30m), 1,717 output of which 289 reasoning**, `stop_reason = completed`, 13.0 s, **$0.0014**.
- The printed line read "Report done: 4,675 in (0 cached) / 1,717 out tokens, ~$0.001", the JSONL line holds the same numbers plus the raw usage, and the report parsed.

**Spend:** Phase 1 **$0.0081** of its $0.50 cap (11 priced calls; the image-token counts were free). Development total **$0.0871** of $3.00 (that includes $0.079 of pre-ledger v0.1 runs recorded under phase 0).

**Anthropic: pending a key.** No `ANTHROPIC_API_KEY` exists, so these are unverified and fake-tested only. They don't block Phase 2; run `.venv\Scripts\python tools\live_phase1.py --provider anthropic` (`claude-haiku-5-5`, cents) when a key exists:
- strict `output_config.format` together with the `get_frames` tool in one request, and replaying `thinking` blocks and `tool_result` images
- image tokens for 1280×720 on `claude-opus-5-5` (the free `count_tokens`)
- cache reads on a repeated request, and the 1 h breakpoints with `cache_ttl = "long"`
- the real prices and cache-write rates for `claude-haiku-5-5` (unverified, billed at the plain input price as an upper bound)

**Exit:**
- [x] Fake-client tests for both providers check request shape, usage normalization and cost math with each provider's field semantics, that no key appears in logs, and the `LIVE` refusal.
- [x] A real v0.1 post-game run on OpenAI writes an `api_calls` row with sensible cached and uncached numbers (above).

## Phase 2: recorder/ (done 2026-12-06; two open items carried forward, see the end of this section)

**Requirements from the S1 A/B (24% median FPS loss uncapped):**
1. **Find where the uncapped FPS loss comes from and cut it.** Try, and compare:
   - downscaling to 1080p on the GPU before encoding
   - a 30 fps buffer option
   - a higher CQ
   - Desktop Duplication vs Windows Graphics Capture
2. **Check with PresentMon** whether capture changes Valorant's present mode (independent flip vs composed) or adds latency.
3. **Targets:** no measurable FPS loss at a 144 cap; under 10% loss uncapped.
4. **Cut disk writes** well below 327 MB/min.

**Build:**
- Ring (240 s), protecting segments by **move or copy, never hard link**, supervisor, encoder probe, `core/game.py`, `core/priority.py`, `core/paths.py` (`%LOCALAPPDATA%\ValCoach`).
- Tests on `testsrc` + libx264.
- **Exit:** a full match with on-time pruning, and the S1 A/B meeting the targets above (including the 144-cap run).

**Built (2026-12-05):**
- `core/paths.py` (the only place that builds data paths; `VALCOACH_HOME` overrides it in tests), `core/priority.py` (below-normal + no window for every subprocess, single-threaded ffmpeg filter graphs, thread caps), `core/game.py` (process names from a toolhelp snapshot; no handle to the game is ever opened, and a test checks the source for it), `core/ffmpeg.py` (configured/env path → onefile bundle extracted once to `bin\` and re-copied only when its SHA-256 differs → previously extracted → PATH → winget).
- `recorder/`:
  - `settings.py`: the settings, the HUD crop regions, and the named presets the A/B compares. Optional `[recorder]` overrides in the config.
  - `encoders.py`: probe by really encoding 5 frames, then fall back `h264_nvenc` → `h264_amf` → `h264_qsv` → `libx264`. The supervisor also falls back at run time if an encoder dies at start-up. `libx264` is capped at 1080p30 and 2 threads.
  - `command.py`: one ffmpeg process with up to three outputs: the ring (2 s MPEG-TS segments, monotonic names, a CSV list ffmpeg appends to as each segment completes, a keyframe every second), the **HUD tap** (native crops at 4 fps on stdout, packed into one raw frame) and the **HUD archive** (the four native crops, near-lossless, one titled stream each, 60 s MKV segments, kept 3 h, for the post-match readers).
  - `ring.py`: prunes by segment time, never touches the segment being written, protects by `os.replace` (same drive) or copy (other drive, locked file, or `mode="copy"`), never `os.link`. Protections can reach into the future and take segments as they complete. Pruning never deletes a segment a pending protection still wants. A manifest is written per destination.
  - `supervisor.py`: `Recorder`, with restart and back-off, the gap recorded, a graceful `q` stop, a per-run clock offset (below), a segment counter that persists across restarts, orphan sweep, and logs to files only (a test checks the package never prints).
  - `tap.py`: the HUD tap reader. It never blocks ffmpeg: it drops the oldest frame if nobody consumes, and a failing consumer can't stop it.
  - `export.py`: stream-copy concat of protected segments into an mp4, starting on the keyframe at or before t0; refuses while `LIVE`.
- **One clock:** the HUD tap's frame n is the source frame at exactly n/4 s (`fps=4:round=up`; the default rounding gave frame n the image from up to 0.12 s later). Segment times and tap times map onto `time.monotonic()` through one offset per ffmpeg run: the smallest "arrival − run time" seen so far. At start-up the encoder initializes after the first frame is stamped, so early events arrive ~0.2 s late; the estimate settles within a few seconds. A test checks that video segment k starts at the same instant as tap frame 4k.
- **Tests (offline, 163 in all at the end of the phase):** ring logic on plain files (`test_recorder_ring.py`); command builder, encoder order, tap packing (`test_recorder_command.py`); the real recorder on synthetic video with libx264, whose pattern encodes (x, y, frame number) in each pixel, so crop positions and tap timing are checked exactly: pruning on time, protect = move with `st_nlink == 1` surviving a rewrite of the old name, restart gap, run-time encoder fallback, archive streams, export and the `LIVE` refusal (`test_recorder_media.py`); `core/` (`test_core_runtime.py`); the A/B tool's analysis (`test_recorder_ab_tool.py`).

**Findings so far (before the in-game runs):**
- **The S1 A/B had a confound.** Its FPS probe was itself a DDA capture, running in the "off" phase too. The new A/B uses **PresentMon 2.6.1** instead (Intel's signed console exe, downloaded with your OK to `%LOCALAPPDATA%\ValCoach\dev\tools\presentmon\`; dev-only). It traces OS events, needs no screen probe and no admin rights for your game, and reports present mode, display latency and GPU/CPU busy time per frame. Its frames are matched to phases on the QPC clock: its local-time stamps were 5 h off from Python's under the Git Bash `TZ` setting.
- **GPU downscaling:** this ffmpeg (9.1, gyan full) has **no working GPU scaler for DDA frames**. `scale_d3d11` fails to create its output texture (`E_INVALIDARG`) even for uploaded NV12, CUDA can't be derived from D3D11, and NVENC won't take D3D12 frames. **WGC (`gfxcapture`) can scale inside the capture.** So the 1080p presets are WGC, with a second native WGC capture at 4 fps for the HUD (two sessions in one process work). A crop on GPU frames is silently ignored, so HUD crops come after one 4 fps download, as in S1.
- **First numbers, in the menus** (~990 FPS, one round, 7 s windows, so only indicative): DDA 1440p60 −28% to −33% median FPS, display latency 0.9 → 1.5 ms. WGC 1440p60 −19%, 1.2 ms. WGC 1080p30 CQ 28 −0.7%, latency unchanged. **The present mode stayed "Hardware: Independent Flip" in every case**, so capture doesn't force composition, at least in the menus. NVENC load: DDA 1440p60 52%, WGC 1440p60 25%.

**In-game A/B (`tools/recorder_ab.py`):**
- Run in the Range, fullscreen, standing still, once uncapped and once at your 144 cap. Each preset runs 30 s (the first 7 s aren't measured) and is compared with the "off" phases right before and after it. There are 2 rounds; the second runs the presets in reverse order.

  | Preset | Isolates |
  |---|---|
  | `dda-capture-only`, `wgc-capture-only` | the cost of each capture API alone (no encode, no tap) |
  | `dda-1440p60-cq23` | S1's configuration on the new recorder |
  | `dda-1440p60-cq23-nohud` | the HUD tap + archive (vs the line above) |
  | `dda-1440p30-cq28` | frame rate and quality on DDA |
  | `wgc-1440p60-cq23` | DDA vs WGC at the same settings |
  | `wgc-1080p60-cq23` | GPU downscale before encoding |
  | `wgc-1080p30-cq28` | all three savings together |
  | `wgc-1080p30-cq28-nohud` | the HUD tap + archive on the chosen default |
- **AFK kicks.** The Range kicks you after ~180 s idle, which contaminated the first two runs: some phases ran in menus or loading screens. The tool now:
  - runs in blocks of about 2 minutes (off, A, B, off), with one beep between blocks meaning "press jump" (it resets the timer without moving the view);
  - after every phase, checks for a kick three ways:
    1. a screenshot must show the in-game HUD (gradient correlation of the top bar and the health/ammo/credits boxes with a reference taken at the start; in the Range 0.65–1.0, menus/loading ≤ 0.07, pause menu 0.32);
    2. every HUD frame the phase archived must show it too;
    3. PresentMon must show no menu/loading signature (display latency ≈ GPU busy) and no scene change (GPU busy varying by more than 1.35× within the window);
  - on a failed check, discards the whole block, beeps three times, waits for you to come back, and repeats it.
- `--reanalyze <run>` applies the same checks to an old run. It found 6 bad phases in each first run, the same ones a manual check found.
- PresentMon locks its output file while it records, so the tool reads its CSV from stdout and saves a copy for later re-analysis. `--dry-run` exercises the whole path outside the Range.

**Results** (runs `20261205-212038`/`-214014` cleaned, and the reruns `20261206-000345`/`-001227` with 0 phases discarded; `%LOCALAPPDATA%\ValCoach\dev\ab\`). Uncapped: about 800–870 FPS with nothing running. At the cap: 144 FPS, 1% low about 131.

| Preset | Uncapped median FPS | Uncapped 1% low | 144 cap: median / 1% low | Video + HUD MB/min |
|---|---|---|---|---|
| `dda-1440p60-cq23` | −15.5% | −20.5% | 0.0% / −3.3% | 55 + 30 |
| `dda-capture-only` | −12.2% | −14.1% | −0.1% / −0.3% | – |
| `wgc-capture-only` | −9.2% (1 round) | −8.1% | −0.1% / +0.6% | – |
| `dda-1440p30-cq28` | −13.8% (1 round) | −20.7% | +0.1% / −3.6% (1 round) | 29 + 30 |
| `wgc-1440p60-cq23` | −11.6% | −17.4% | +0.2% / −4.3% | 55 + 30 |
| `wgc-1080p60-cq23` | −7.0%; rerun −4.0% | −12.0%; −7.2% | +0.2% / −7.3% | 23 + 30 |
| **`wgc-1080p30-cq28`** | **−5.7%; rerun −4.3%** | −11.3%; −8.9% | **+0.1% / −8.1%** | **12.5 + 30** |
| `wgc-1080p30-cq28-nohud` | −6.9% (rerun) | −7.8% | +0.1% / −0.3% | 14 + 0 |

- **Where the S1 loss came from:** grabbing full 1440p frames at 60 fps. Capture alone costs 9–12% uncapped; encoding adds 3–4%. Shrinking frames to 1080p inside WGC before anything copies them removes most of it.
- **Present mode** was "Hardware: Independent Flip" in every phase of all four runs. Display latency was unchanged by capture. At the cap it fell with encoding (2.3 → 0.9 ms in one run), because the GPU stays clocked up.
- **The HUD archive** writes 30 MB/min, more than the 1080p30 video itself. Total writes: 42 MB/min, against 327 for S1.
- 30 vs 60 fps is within noise for FPS. 30 fps halves the video bytes.

**Decision: the default is `wgc-1080p30-cq28`** (`recorder/settings.py` `DEFAULT`; `config.example.toml` updated).
- Uncapped: −4.3% / −5.7% median FPS (target < 10%).
- 144 cap: no change in median FPS.
- Disk: 42 MB/min (target well below 327).

**Open items carried forward:**
1. **1% lows at the 144 cap: −8% with the HUD tap + archive on** (131 → 121 FPS; the worst 1% of frames take 8.2 ms instead of 7.6). Without the HUD it's −0.3%. On the native-resolution presets, where the HUD comes from the main capture, it's −3 to −4%. The cost is the second full-resolution WGC session at 4 fps plus the full-frame download. Median FPS is unaffected, so the target "no measurable FPS loss at a 144 cap" holds for median FPS but not yet for 1% lows. **Phase 3 starts by fixing this**, measured with the A/B:
   - crop inside the capture (`gfxcapture` `crop_*`, one capture per band or the top/bottom bands only);
   - archive fewer regions, or at 2 fps;
   - a 4 fps DDA source for the HUD.
2. **The full-match check (`--match`) hasn't been run yet.** It is the exit item for on-time pruning over a real match. Run it before Phase 4 wires the recorder into live play: `.venv\Scripts\python tools\recorder_ab.py --match`.

## Phase 3: hud/ + events/, offline

**Split (2026-12-06).** Phase 3 is too big for one session, and its first item needs your in-game A/B before the readers can depend on the crop layout. So it runs as two phases, each with its own exit:
- **3a: HUD capture cost, layout detection, HUD readers, events, HUD accuracy.**
- **3b: minimap** (tracker speed, windows, pausing, ally icons, the other modes, and the minimap accuracy and 40-minute timing exit).

**Requirements added after the Phase 0 results** (3b unless marked):
- **Minimap tracking runs only on windows around protected moments**, not the whole match.
- **Post-match processing for a 40-minute match finishes in under 5 minutes** (S3 took ~35 minutes at 211 ms/frame, so this needs the windowing, parallel rounds and lower tracking rate together).
- **Post-match work pauses immediately when a new match starts** and resumes after it ends.
- **Improve ally icon placement** beyond S3's 71% within 5 m.

**Held-out evaluation (decision 6c), both halves:** templates and thresholds come only from the v0.1 match and from Range sessions (the A/B runs' HUD archives are native 1440p Range footage, which is development data, not a match). The matches recorded with `record_matches.py` (`%LOCALAPPDATA%\ValCoach\testdata\`) are scored once, untouched, as the test set. The first held-out session (2 Swiftplay matches) was recorded and scored on 2026-12-06 (3a.5); it is now spent. Matches recorded after it are fresh held-out data.

## Phase 3a: HUD capture cost, layout detection, HUD readers, events (done 2026-12-06; held-out exit partly missed and accepted, see 3a.5)

**Plan, in order:**
1. **1% lows at the 144 cap** (carried from Phase 2): −8% with the HUD tap and archive on, −0.3% without. **Target: within 2% of the no-recorder baseline** (relaxed to 4% on 2026-12-06, see 3a.1). Build candidates, measure them with `tools/recorder_ab.py`, pick the default from your numbers.
2. **Automatic layout detection** (`hud/layout_detect.py`): game area (black bars), HUD scale, timer/score/portrait/kill-feed positions. Cached in `layout.json`, with a manual fallback only if detection fails. (The minimap's position, radius, mode and scale belong to 3b.)
3. **Readers, all on native-resolution crops** (the tap and the HUD archive, never the video): timer/score/portraits → kill feed (slot logic, plus tint compensation, the open item from S2) → credits and buy panel → combat report → health → abilities.
4. **Events builder** (live subset: kills, deaths, round boundaries; post-match batch: everything else), `valcoach replay <folder>`, and an accuracy harness against `tests/answer_key/` and the held-out answer keys.
5. **Exit (3a):** the 144-cap A/B target above (4%); on the held-out matches, round boundaries within ±1 s and ≥95% recall and precision for your kills and deaths.

### 3a.1: the HUD's 1% low cost (done 2026-12-06: in-capture crops are the default, target relaxed to 4%)

**Where the cost was.** In the Phase 2 default, the HUD came from a second WGC capture of the whole native screen at 4 fps. ffmpeg downloaded each 2560×1440 frame whole to system memory (3.7 Mpx), cropped the four regions on the CPU, converted each to YUV, and uploaded them again to NVENC for the archive. The Phase 2 numbers point at that download-and-convert work, not at capture itself: capture alone at 60 fps cost nothing in 1% lows at the cap (DDA −0.3%, WGC +0.6%), and taking the HUD from the main capture instead of a second one still cost 3–4%. Four HUD grabs a second at 144 FPS is 2.8% of frames, enough to set the 1% low on its own.

**Built: in-capture HUD crops** (`[recorder] hud_capture = "crop"`; Phase 2's design stays as `"full"`):
- **One WGC capture per HUD region, cropped on the GPU inside the capture** (`gfxcapture` `crop_left/top/right/bottom`). No step ever copies the whole native screen for the HUD.
- **The archive never leaves the GPU.** Its crops go from the capture texture straight to NVENC (or AMF): no download, no CPU colour conversion, no upload.
- **Only the live tap's two crops are downloaded** (top bar 1520×146 + kill feed 720×826 = 0.82 Mpx, against 3.7 Mpx before), then converted to BGR for the readers.
- Other encoders (QSV, libx264) download the archive crops too, at crop size.
- Checked on this desktop (WGC + NVENC):
  - the in-capture crop is **pixel-exact** against a CPU crop of a full capture (maximum difference 0);
  - tap crops match the old mode exactly, and every archive stream comes out at native size, 4 fps, no drops;
  - decoded archive colours match the old mode (mean difference 0–0.5 levels, encoder noise);
  - ffmpeg's own CPU went from **6.2% to 3.9% of one core** (3.3% without the archive).
- Tests: the command shape for each encoder path, and the real synthetic recording now runs in both modes with exact crop positions and the shared clock (`test_recorder_media.py`, parametrized).
- `tools/recorder_ab.py` now also prints the per-round 1% low change, so the result shows its own noise.

**New A/B presets** (`recorder/settings.py`):

| Preset | Isolates |
|---|---|
| `wgc-1080p30-cq28` | Phase 2's default (HUD from one full native capture), the reference |
| `wgc-1080p30-cq28-nohud` | no HUD at all: the floor |
| `wgc-1080p30-cq28-hudcrop` | **the candidate**: in-capture crops, archive from GPU textures |
| `wgc-1080p30-cq28-hudcrop-taponly` | the same without the archive: what the archive still costs |
| `wgc-1080p30-cq28-hudcrop-2fps` | the same at 2 HUD frames a second: the fallback if the rest isn't enough |

**Your A/B runs** (Range, fullscreen, FPS counter not needed, stand still, press jump at each single beep). Uncapped, about 13 minutes:

```
.venv\Scripts\python tools\recorder_ab.py --label uncapped --variants wgc-1080p30-cq28,wgc-1080p30-cq28-hudcrop,wgc-1080p30-cq28-nohud,wgc-1080p30-cq28-hudcrop-taponly,wgc-1080p30-cq28-hudcrop-2fps
```

At your 144 cap, 3 rounds because the 2% target is close to the noise, about 19 minutes:

```
.venv\Scripts\python tools\recorder_ab.py --label cap144 --rounds 3 --variants wgc-1080p30-cq28,wgc-1080p30-cq28-hudcrop,wgc-1080p30-cq28-nohud,wgc-1080p30-cq28-hudcrop-taponly,wgc-1080p30-cq28-hudcrop-2fps
```

Each prints the path of one `ab_result.txt` to paste back. The default changes only after these numbers.

**Result (2026-12-06, cap144, 3 rounds; you skipped the uncapped run because Phase 2 already met that target):**

| Preset | Median FPS | 1% low vs off | Per round | ffmpeg CPU |
|---|---|---|---|---|
| `wgc-1080p30-cq28-hudcrop` | +0.1% | **−3.2%** | −3.9, −2.8, −3.0 | 0.3% |
| `wgc-1080p30-cq28-nohud` | 0.0% | +0.3% | +0.3, +0.2, +0.4 | 0.1% |

- The in-capture crop missed the original 2% target, though it clearly beats Phase 2's −8%. All three rounds agree, so it isn't noise.

**Follow-up run (2026-12-06 17:21, taponly and 2fps, stopped with Ctrl+C).** The tool kept repeating blocks (block 1 took 4 attempts) while you stood still, so you stopped it. Reanalyzed with the fixed checks below (`ab_result_clean.txt`; lower quality: measurements from repeated blocks, some with one off phase):

| Preset | 1% low vs off | Per measurement |
|---|---|---|
| `wgc-1080p30-cq28-hudcrop-taponly` | −4.0% | −2.3, −6.8, −2.9 |
| `wgc-1080p30-cq28-hudcrop-2fps` | −3.8% | −3.2, −4.3 |

Neither beats `hudcrop`. So the remaining cost is neither the archive nor the HUD grab rate (my earlier guess that it scaled with grabs per second was wrong). The likely cause is the extra WGC capture sessions themselves (tap-only still runs two). Not pursued further.

**Decision (2026-12-06, yours): `wgc-1080p30-cq28-hudcrop` is the default, and the 144-cap target is relaxed to 4%.**
- −3.2% at the cap is about 0.25 ms more on the worst 1% of frames (the off 1% low is ~131 FPS, 7.63 ms per frame; −3.2% gives 7.89 ms). The 4% limit allows about 0.32 ms.
- `hudcrop-2fps` loses accuracy: on v0.1 at 2 fps one plant lands 1.1 s late (outside the 1 s tolerance) and credits are read in only 3 rounds instead of 6. Rounds, winners, kills and deaths stay 7/7.
- `hudcrop-taponly` drops the HUD archive, which the post-match readers need (credits, combat report, health, abilities, and the 3b minimap).
- `recorder/settings.py` `DEFAULT` is now `wgc-1080p30-cq28-hudcrop`. A config that picks `backend = "dda"` falls back to `hud_capture = "full"` (Desktop Duplication has no in-capture crop).

**Why the A/B tool kept repeating blocks** (`tools/recorder_ab.py`, fixed). The screenshot HUD check and the archive check never failed. Two PresentMon checks did, and both are invalid under an FPS cap:
- **"Scene changed"** (GPU busy varying more than 1.35× inside a window): at 144 FPS the GPU works ~1.4 ms of each 6.9 ms frame and changes clock speed by itself. GPU busy drifted smoothly from 1.33 to 1.95 ms and back over 10–20 s, with display latency moving in step, while nothing on screen changed.
- **"Menu/loading signature"** (display latency within 0.08 ms of GPU busy): under the cap, display latency depends on where frames land against the refresh. It settled at 0.9, 1.4, 1.9 or 2.7 ms from window to window, and in one window it sat on GPU busy for all 30 s in the Range.
- These are also why you heard no three-beep signal: the screenshot said you were in the Range, so the tool silently repeated the block.
- **Fix:** a window is frame-limited when GPU busy is under 60% of the frame time (every Range window at 144 measured 0.18–0.40; uncapped 0.90–1.00). In frame-limited windows the tool checks what a cap does hold steady, the frame rate: 2 s bins within 3% (the Range at 144 stayed within 1.0% in every window of all 8 runs), plus a gross 2.5× change in GPU work. Uncapped windows keep the old checks, and the verdicts that set earlier results are unchanged (the uncapped and cap144 runs behind Phase 2 and 3a.1 pass under both). On the stopped run, all 18 windows now pass; the menu-only dry runs still fail.
- Calibration under a cap can't use PresentMon to tell a menu from the Range, so the HUD reference now also needs the in-game top bar (`hud/layout_detect`).
- **One status line per block attempt** in the terminal, e.g. `17:24:05 block 2 of 6 (round 1), attempt 2/4: FAIL in off: frame rate changed under the cap (120->144 FPS); repeating`, plus a line when it waits for you to return to the Range.

### 3a.2: layout detection (built 2026-12-06)

- **One coordinate system:** every HUD element is a box in reference pixels (the 16:9 game area at 1920×1080) with an anchor. The screen position comes from the game area (black bars) and the **HUD scale**, which grows or shrinks each element around its anchor. Element boxes are in `hud/layout.py` (the planned `layouts/*.toml` weren't needed).
- **Detection** (`hud/layout_detect.py`): find the game area, then correlate the top bar's gradient image with a template from the v0.1 development frames (`hud/templates/topbar.json`, 329 live-round frames), searching scales 0.80–1.25 coarse to fine.
- **Checked:** exact on v0.1 frames; exact with a 16:10 letterbox and a 21:9 pillarbox; scale recovered at 0.85, 0.9, 1.1 and 1.2; a frame without HUD falls back to the default (correlation 0.03); native 1440p Range archive frames verify at 0.62 (threshold 0.35).
- `ensure()` caches the result in `%LOCALAPPDATA%\ValCoach\layout.json` and checks it again on each new match's frames.

### 3a.3: readers, all on native-resolution crops (built 2026-12-06)

| Reader | Reads | Notes |
|---|---|---|
| `timer_score` | round clock, scores, spike, alive counts | top-hat glyphs + correlation; a portrait is alive if textured (≥657 alive vs ≤31 empty on dev data, threshold 200) |
| `killfeed` | your kills, your deaths, killer's team | **tint compensation** (below) |
| `bottom` | credits, health, ammo, ability charges, ult points | a leading zero in credits is a misread ("8" read as "0") and is dropped; ult diamonds counted by column profile |
| `combat` | damage dealt to / taken from each enemy | rows found by their fixed pitch wherever the panel sits |

- **Tint compensation** (the open item from S2): the red damage vignette is strongest at the screen edge, so whole-crop white balance didn't work. Instead an orange hue window catches the shifted yellow portrait and flags the read `tinted`. A tinted read may **continue** a known entry but never **start** one: coral-red enemy bars fall in the same window and caused 3 false events before this rule. The Phase 0 "false death" case now reads the entry through the vignette.
- **Combat report limit:** the HUD capture's kill-feed region ends at y 700 (reference), so up to about 5 rows fit. Enough for every v0.1 report.
- The buy menu's team panel (teammates' credits) isn't built; it moves to Phase 4.
- Templates and thresholds come only from the v0.1 match and the A/B Range archives (decision 6c).

### 3a.4: events, `valcoach replay`, accuracy harness (built 2026-12-06)

- **events/:** `rounds.py` (round state machine), `killfeed.py` (slot tracker), `builder.py` (live subset with `full=False`, everything with `full=True`), `postmatch.py` (buy phase, combat report, util used, ult ready, 1 Hz ticks), `model.py`.
- **Round timing fixes found on v0.1:**
  - The clock shows whole seconds rounded down, so a read of `v` means `v + 0.5` s left on average. Without that, every event was 0.5–0.8 s late.
  - A start needs votes from at least 3 distinct clock values: after a defuse the display can freeze, and a frozen "1:12" made a false round.
  - A round ends at the midpoint between the last running clock read and the first end sign (score change or end countdown); the countdown waits up to 3 s for the score to name the winner.
  - A plant is 2 spike reads within 1.25 s (the icon flickers while it fades in).
- **`valcoach replay <folder>`** runs the whole pipeline on a `record_matches.py` session, a recorder HUD archive or a video and writes `events.json`.
- **`tools/hud_accuracy.py`** (`v01 | heldout | session <folder>`) scores events against Riot's data after fitting one time offset per match from the round starts. Each match in a long recording is scored on its own window. For held-out sessions it builds the anonymized answer keys itself, into `<session>\answer_key\`, never into `tests/`.

**v0.1 development match** (Haven, 7 rounds, 1080p OBS video sampled at 4 fps; development data, not held out). The fitted offset was 1.306 s; Phase 0's independent alignment gave 1.348 s.

| Event | Found | False | Max error |
|---|---|---|---|
| Round starts | 7/7 | 0 | 0.16 s |
| Round ends | 7/7 | 0 | 0.48 s |
| Plants | 5/5 | 0 | 0.20 s |
| Your kills | 7/7 | 0 | 0.29 s |
| Your deaths | 7/7 | 0 | 0.15 s |

- Round won/lost: 7/7.
- Combat report vs Riot: damage dealt exact in 4/4 rounds; taken 3/4. The miss is the Clove revive round: Riot's per-round stats leave out the second life, and the HUD's report includes it.
- Credits after the buy phase: exact in 6/6 rounds read (round 7's wasn't read).
- Single frames: clock within 1 s 68%, score 93%, alive counts 98%. The events above come from voting across frames, not single reads.
- Speed: 2717 frames (11 minutes) in 100 s, decode included.
- On the native 1440p Range archive: health 100, credits 12000 and ult 7/7 read correctly in every tick.

**Tests:** layout and detection, every reader on committed masked crops (1080p v0.1 and native 1440p Range), the kill-feed tint cases, the round machine and builder on synthetic reads, frame sources and `replay` on small synthetic recordings, and the harness's matching and alignment.

### 3a.5: held-out scoring and the 3a exit (2026-12-06: partly missed, accepted)

**Held-out session** `testdata61206-173224`: one 24-minute recording holding 2 Swiftplay matches (13 rounds), native 1440p HUD archive. The match data was downloaded afterwards with `record_matches.py --fetch-missing` (the download at the end of recording had hung; see below). Scored once with `tools/hud_accuracy.py heldout`: 5866 frames in 48 s, each match on its own time window.

| | Match 1 (7 rounds) | Match 2 (6 rounds) | Exit |
|---|---|---|---|
| Round starts | 7/7, max 0.21 s | 6/6, max 0.11 s | ±1 s: **met** |
| Round ends | 5/7 (one 38 s early, one 2.1 s early) | 6/6, max 0.67 s | ±1 s: **not met** |
| Your kills | 5/6, 0 false | 1/2, 0 false | ≥95%: **6/8 = 75%, not met** |
| Your deaths | 5/6, 0 false | 5/5, 0 false | ≥95%: **10/11 = 91%, not met** |
| Plants | 2/3 | 3/3 | — |
| Round won/lost | 5/5 | 6/6 | — |
| Combat report dealt / taken | 4/4, 3/4 | 4/4, 4/4 | — |
| Credits after buy | 5/5 | 5/5 | — |
| Single frames: clock ±1 s, score, alive | 74%, 90%, 99% | 73%, 86%, 100% | — |

Precision was 100% for kills and deaths (no false events); every miss is a missed event. **What the readers saw at each miss** (diagnosis only; nothing is tuned to these frames):
1. **Two entries read as yours on both sides** (your kill at 613.4 s, your death at 907.3 s): the portrait on the other side was taken for your yellow one, and "yellow on both sides" means a Clove revive, so neither was counted. The alive counts show which it was (enemies dropped at the kill, allies at the death).
2. **One kill entry without your portrait recognised** (1229.3 s): the entry appears, but neither side reads as yours.
3. **A one-frame score misread ended a round 38 s early** (`1-0` for one frame at 779 s, `0-0` again on the next); the real end at 816 s then looked like no score change. The end needs the score change to hold for more than one read.
4. **A post-plant elimination ended 2.1 s early:** the HUD score flips at 1321.5 s, 1.2 s before Riot's recorded end, and the clock is hidden after the plant, so the midpoint falls earlier still.
5. **One missed plant** (1190.4 s): the spike icon was never detected, and the clock box read "6" instead.

**Decision (2026-12-06, yours): 3a is accepted as is.** It works end to end, and the misses are recorded rather than fixed now:
- **Exits missed:** round ends (2 of 13 outside ±1 s), your kills (75% recall against ≥95%), your deaths (91% recall against ≥95%). Met: round starts (13/13 within 0.21 s), the 144-cap 1% low target (4%), and precision for kills and deaths (100%).
- The fixes for the misses above are in the [Backlog](#backlog-accuracy-and-speed).
- This session is now spent as a test set: the fixes are shaped by its misses. **Matches recorded from now on are fresh held-out data**, and the backlog fixes are re-scored on those later.

**`record_matches.py` match-data download (fixed).** It now prints every step (connecting, listing your matches, each download), gives each request a 20 s timeout and 3 attempts with 5 s and 15 s waits (Riot's rate-limit wait capped at 60 s), checks again if Riot hasn't listed a just-finished match yet, and says up front how long it can take (usually 10–30 s, at most about 10 minutes). Ctrl+C during the download says how to resume. `--fetch-missing` downloads for every session that has none yet. The v0.1 client it replaces could wait silently: on a 429 it slept up to 120 s, up to 3 times, without a word. The hang couldn't be reproduced: the rerun took seconds.

## Phase 3b: minimap (done 2026-12-06; exit met, ally placement on Lotus alone below 71%, see 3b.5)

**Plan (as built, in order):** reuse the S3 model, then make it fast, windowed, pausable and general.
1. `gamedata/maps.py`: the map list and each map's minimap image from valorant-api.com, cached in `%LOCALAPPDATA%\ValCoach\cache\gamedata\`. The map itself is recognised from the minimap (no Riot data in the app).
2. `hud/minimap/`: `reference` (the floor image at 1/16, 1/8, 1/4), `geometry` (ring, centered?, map moves?), `tracker` (one model for all four modes), `icons` (ring-centre icons with facing arrows), `windows` (which frames), `run` (setup + parallel round jobs).
3. `clipper/moments.py`: one definition of the protected moments and their windows, shared by the minimap now and live protection in Phase 4.
4. `core/pause.py`: a cross-process pause signal that follows the match gate; every post-match loop checks it once per frame.
5. `events/analyze.py`: the whole post-match pass of one recording, with the minimap overlapped with the HUD pass. `valcoach replay` uses it.
6. `tools/minimap_accuracy.py` (v0.1, held-out, and a ~40-minute timing run) and `tools/video_to_hud.py` (turns the v0.1 video into a session folder, so dev and held-out data go through the same code).

### 3b.1: tracker speed (211 → ~20 ms per frame)

Measured on the v0.1 match while developing; every change kept the accuracy (median position error 0.6–0.7 m with every alive frame tracked):

| Change | Why it helps |
|---|---|
| Local search at 1/8 (9 rotations), one position refinement at 1/4 | S3 ran everything at 1/4, about 16 calls of ~1 ms per frame; a 1/8 call costs 0.15 ms |
| Rotation and position predicted from the last frames | a smaller rotation window holds the track |
| Fast unmasked correlation (invalid pixels set to the template mean) | OpenCV's masked mode was 2.5× slower and less reliable at 1/8: small overlaps at the map's edge scored high |
| When lost: the whole map at 1/16, best 4 candidates confirmed at 1/8 | S3 widened the local window instead and fell into wrong places it couldn't leave |
| **Centered modes: the ring centre must be on the floor** (within 3 m of it) | it's where you stand; this removed most wrong locks (scores up to 0.47) |
| The backward pass only over weak stretches, not the whole round | S3 tracked every round twice |
| Icons filtered only in small boxes around coloured blobs | 2 ms → ~0.2 ms per frame |

Per frame: ~13 ms of tracking; ~20 ms including decoding the native crop, the features and the icons. Workers run one thread each at below-normal priority, 4 at a time (`priority.POSTMATCH_WORKERS`).

**Corrections found on the way** (development data only):
- **Your icon is pale yellow** (saturation 60–110 on v0.1), so S3's `s > 110` caught only part of it; geometry needed 4+ rounds to find it. With `s > 55, v > 165` one round is enough (home in 96% of frames).
- **No time lag.** An early run suggested the minimap shows a position 0.5 s after Riot records it. With the tracker fixed and readings interpolated between frames, both position and facing are best at zero shift (position median 0.70 m, facing 1.5°). The lag was an artifact of tracking errors on 34 samples; `run.LAG_S` stays as a constant at 0.
- **The zoom is constant per map-image pixel, not per metre**: 0.37 on Haven (v0.1 and held-out) and on Lotus, whose map image has 4% fewer pixels per metre. The zoom hint for a new map tries both.
- **The minimap floor colour rule stays.** Tighter rules traded floor hits for background hits about equally (85% vs 6% for S3's rule on v0.1); the see-through scenery behind the minimap is the noise, and the floor prior handles it better.
- **Archive seeking:** seeking through the concat demuxer read everything before the seek point (a window at 10 min took 8.6 s). Each file is now opened on its own with the seek inside it (0.7 s), frame-exact across file boundaries (tested).

### 3b.2: windows, the pipeline and pausing

- **Windows** (`clipper/moments.py`): your kills and deaths −20…+4 s, round ends −12 s, round starts +8 s, merged, cut to the live round (clock start to round end) and to the time you're alive (after your death the minimap follows the teammate you spectate; a revive reopens it). `--full` tracks every alive live-round frame instead.
- In practice the windows hold 73–82% of the alive frames (your kills and deaths spread over the round), so they save less than hoped; the budget is met either way (3b.4).
- **Pipeline** (`events/analyze.py`): the HUD pass reads only the top bar, kill feed and bottom bar (it used to decode the minimap stream too). As soon as a round's end is 6 s behind the HUD pass, its windows go to the worker pool. Each match is set up on a background thread when its first round is in: geometry from sampled crops, then the map and zoom against every map image (the first stage spread over the workers), ~17–22 s per match. A gap of more than 2 minutes between rounds starts a new match (the held-out recording holds two, on different maps; both were recognised).
- **Output:** per tracked frame your position (world metres and callout), facing, the score, and ally/enemy icons in map coordinates; merged into the 1 Hz ticks (`my_pos`, `my_callout`, `my_facing`, `allies_seen`, `enemies_seen`) and into your kill and death events.
- **Pausing:** `PauseSignal` follows the gate (`follow_gate`); the HUD loop, the setup thread and every worker frame call `checkpoint()`, and the ffmpeg decoders stall on their full pipes meanwhile. Checked on v0.1: with the gate set LIVE for 10 s mid-run, the events and all 934 minimap frames came out identical, and the reported processing time excludes the pause. The orchestrator (Phase 4) drives the gate.
- **Layout:** `Layout.minimap` holds the geometry (in reference px), the zoom per map and the mode; `analyze` takes it as a cache and updates it. `replay` and the tools don't write `layout.json`; the orchestrator will, for real matches.

### 3b.3: every mode, ally and enemy icons

- **One model for all four modes:** `o = c + k·R(θ)·(g − p)`. Rotating: θ is your facing. Fixed: θ is locked per round after the first confident frames (the layout remembers the mode). Centered: p is your position. Non-centered: your yellow icon is found and mapped through the same transform, and its arrow gives your facing. A fixed, non-centered map is static and only re-checked per frame.
- **Detection:** centered = your icon sits at one spot; map moves = the floor changes between frames 1 s apart; rotating = the recovered rotation spreads within rounds. Non-centered viewports are the bounding circle of where the floor shows up.
- **Checked on synthetic minimaps only** (`tests/minimap_synth.py`: procedural maps rendered in each mode, with see-through scenery and icons): position error < 0.6 m median and facing < 8° in all four modes. No real recordings with those settings exist; see the Backlog.
- **Ally icons by ring centre:** at 1080p S3's colour blob is mostly the solid arrow (the thin ring is pale and blurred), about one icon radius off, and touching icons merged. Now a ring-shaped filter on a looser teal mask finds each icon's centre, separates touching icons, and the arrow gives each ally's facing. Enemy icons use the same detector in red.

### 3b.4: speed and the 40-minute target

| Recording | Rounds | Post-match time (HUD + minimap) |
|---|---|---|
| v0.1, 11 min, 1080p | 7 | **27 s** (HUD pass 16 s; was 100 s reading the full video) |
| Held-out, 24.5 min, native 1440p, 2 matches | 13 | **62 s** |
| 44.5 min built from the held-out files, native 1440p, cold start | 24 | **106 s** (target < 300 s: **met**) |

The HUD pass is now the critical path (96 s of the 106 s, while 4 minimap workers run); the minimap work hides behind it.

### 3b.5: held-out scoring and the 3b exit (2026-12-06)

Held-out session `20261206-173224` (spent for HUD work in 3a, but never used for the minimap): two Swiftplay matches, Haven then Lotus, native 1440p. Scored once, as is. Errors at every kill moment where you were alive and a minimap frame was tracked:

| | Haven (6 rounds) | Lotus (7 rounds) | v0.1 Haven (development) |
|---|---|---|---|
| Map recognised | yes, zoom 0.37 | yes, zoom 0.37 | yes, zoom 0.37 |
| Kill moments inside the windows | 15 of 23 | 20 of 33 | 25 of 37 |
| Position, median / p90 | **0.58 m** / 1.26 m | **0.67 m** / 1.33 m | 0.61 m / 1.29 m |
| Position within 2 m / 5 m | 100% / 100% | 90% / 95% | 92% / 96% |
| Facing, median | **1.8°** | **0.9°** | 1.7° |
| Facing within 20° | 93% | 90% | 92% |
| Allies: an icon within 5 m | **91%** | **67%** (80% of those in view) | 81% |
| Allies: median error | 1.1 m | 1.3 m | 1.2 m |
| Enemy icons within 5 m of an enemy | 5 of 6 | 0 of 2 | 1 of 1 |

With every alive frame tracked (`--full`): Haven 0.65 m median (90% within 2 m), Lotus 0.62 m (92%); allies 84% and 70%.

**Exit:**
- Position and facing errors per held-out match: **reported** (above).
- Ally placement above S3's 71% within 5 m: **met overall** (65 of 86 = 76% in the windows, 92 of 121 = 76% on every frame); Haven 91%, but **Lotus alone 67%** (9 of its 54 allies were outside the minimap's view, on a larger map).
- A 40-minute match post-processed in under 5 minutes: **met** (106 s for 44.5 min, 24 rounds).
- Pausing when a new match starts: built and checked (3b.2); fixed and non-centered minimaps: in code, checked on synthetic minimaps only.

## Phase 4: clipper/ + live wiring

- **Live (minimal, decision 3):** detect kills, deaths and round boundaries, and protect buffer segments around them by moving or copying them out of the ring. Minimap crops are saved; nothing else runs.
- **After the match:** minimap tracking → full timeline → scoring (including the economy/damage rules from credits and the combat report) → clip export (`clip.mp4`, `clip.json`, masked keyframes) → **delete protected segments that didn't make the cut**. The `get_frames` tool is fed from the kept segments.
- Orchestrator and post-match queue (suspends when `LIVE`).
- **[ask]** Delete `watcher.py`, `pipeline.py`, `capture/obs.py`, `sources.py`, `riot/local.py`, `riot/remote.py`, the alignment code in `sessions.py`/`analysis/timeline.py`, their tests, and `obsws-python`.

## Phase 4.5: Coaching quality

- **Test set:** about 15 of your real rounds, each with the actual mistake labeled by you (what went wrong and when).
- **Knowledge base** in `src/valcoach/coach/kb/`: fundamentals, plus the maps and agents you play. It is committed to git and ships inside the exe (package data, included by the PyInstaller spec in Phase 8), so it doesn't go under `data/` (gitignored). *(Decided 2026-12-06.)*
- **Scoring:** for each test round, the coach is scored on three things:
  - it finds the labeled mistake;
  - it cites the right timestamp;
  - it gives an actionable fix.
- **Iteration:** iterate on prompts using the cheap model and recorded fixtures. Use the full coaching model only for final checks, within the API budget.
- **Feedback signal:** a "this advice was wrong" signal that feeds the scoring rules.
- **Exit:** the coach finds the labeled mistake in **at least 10 of the 15 test rounds**. *(Decided 2026-12-06: the earlier wording "2 of 3" means two thirds of the set.)*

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

## Backlog: accuracy and speed

Known misses and optimizations from finished phases. Per CLAUDE.md, "good enough moves on": a phase that works end to end is closed, and these wait until the full pipeline works. Fixes come from how the HUD works and are checked on development data (the v0.1 match, Range footage); they're scored on held-out matches recorded **after** 2026-12-06 (the first session's misses shaped this list).

**From Phase 3a's held-out scoring** (3a.5):
1. **A round ends only when the score change holds.** Require the new score on several consecutive reads (not one) before ending a round on a score change. A one-frame misread (`1-0` for one frame) ended a round 38 s early and hid the real end.
2. **Fix the revive rule.** Today an entry read as yours on both sides counts as a Clove revive, so it's neither a kill nor a death. Two real events were cancelled that way (one kill, one death) when the other side's portrait was taken for your yellow one. Resolve it with the top bar's alive counts (enemies dropping = your kill, allies dropping = your death) and the revive's own sequence, so a real kill or death is never cancelled as a revive.
3. **The unrecognised portrait.** One kill entry where your portrait wasn't recognised on either side; find out why (agent, brightness, size at native 1440p) on development footage.
4. **The missed plant.** One plant where the spike icon was never detected and the clock box read "6"; check the spike test on native 1440p development frames.
5. **Post-plant round ends** come up to 2.1 s early (the clock is hidden after a plant, so the end's midpoint has less to go on); check against more held-out rounds before changing anything, since part of it may be Riot's timing.

**From Phase 3a's A/B** (3a.1):
6. **The last 3% of 1% lows at the 144 cap.** Neither 2 fps nor tap-only helped, which points at the extra WGC capture sessions themselves. A single capture for all HUD regions (cropped on the GPU into several outputs) may recover it.

**From Phase 3b** (3b.5):
7. **Ally icons on Lotus: 67% within 5 m** (Haven 91%). 9 of 54 misses were allies outside the minimap's view on a larger map; the "other" misses (no icon near a visible ally) need a look on development footage: crowded icons, icons under the see-through scenery, or the teal mask on Lotus's colours.
8. **Enemy icon precision.** Haven 5 of 6 within 5 m of a real enemy, Lotus 0 of 2: too few to judge; red map details and damage effects may pass the red mask. Check before Phase 4.5 relies on enemy sightings.
9. **Window coverage.** The windows catch 61–68% of kill moments with a tracked frame, while holding 73–82% of the alive frames anyway. Tracking every alive frame (`--full`) costs little more and catches 84–94%; consider making it the default if the HUD pass stays the critical path.
10. **The HUD pass is the critical path** (96 s of the 106 s for 44.5 min). Ideas: decode the three HUD streams in parallel, read the kill feed only when the top bar changes, a lower read rate between rounds.
11. **~20 s of map recognition per new match.** Remember the last map's zoom grid, or try the previous match's map first.
12. **Fixed and non-centered minimaps are checked only on synthetic minimaps.** The Range has no map image, so a real check needs a custom game on a real map with those settings, if you choose to record one.
13. **A possible ~1 px offset of the player point** (the ring centre vs where Riot's coordinates land); measure on more held-out data before shifting anything.

## Deletion checklist

Nothing below happens until you say yes at that phase.

| Phase | To delete |
|---|---|
| 1 | nothing (the two v0.1 coach modules were moved to `coach/providers/` with `git mv`, not removed) |
| 2 | nothing (`tools/spikes/s1_capture.py` stays as the record of the S1 numbers; the new A/B is `tools/recorder_ab.py`) |
| 4 | `watcher.py`, `pipeline.py`, `capture/obs.py`, `sources.py`, `riot/local.py`, `riot/remote.py`, the alignment code in `sessions.py` and `analysis/timeline.py`, their tests, `obsws-python` |
| 5 | `report/html.py`, the `report` command |
| 7 | leftover config keys and dead tests |
| never without asking | anything in `data/`, `%LOCALAPPDATA%\ValCoach`, or your recordings |
