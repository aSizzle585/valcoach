# Migration plan: v0.1 → v0.2

> **Status:** Phase 0 is done except for the in-game FPS run. **Phase 1 waits for the user's OK.** Target design: [ARCHITECTURE.md](ARCHITECTURE.md).
> Nothing gets deleted without asking at that phase. Every deletion is marked **[ask]**.

Each phase leaves a working tool behind and ends with a check that has to pass before the next phase starts.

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

## Phase 0: Freeze and prepare (done, except the in-game FPS run)

- [x] Commit the alignment fix and tag `v0.1.0` (`d0e04ce`).
- [x] Update the docs and CLAUDE.md with the new rules.
- [x] Answer key: `tools/make_answer_key.py` → `tests/answer_key/3bb4bdbb.json` (Haven Swiftplay, has video) and `453dcba9.json` (no video). It keeps only the modelled fields, replaces account ids with pseudonyms (`me`, `allyN`, `enemyN`), and drops names, tags, party ids and the match id. Checked: no player id or match id is left.
- [x] **S1 recorder spike** (`tools/spikes/s1_capture.py`), desktop.
- [ ] **S1 in-game A/B.** This needs you to play.
- [x] **S2 HUD spike** (`tools/spikes/s2_hud.py`) against the answer key.
- [x] Minimap settings worked out from the v0.1 recording.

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

**Still needed: the in-game A/B.** In the Range, with Valorant's FPS counter on, run:

```
.venv\Scripts\python tools\spikes\s1_capture.py --ab 4
```

It alternates 60 s with the recorder on and 60 s off, while a tiny 1 fps grab of the FPS-counter corner runs in both phases, so the difference is the recorder's cost. Do it twice:
1. with your normal 144 cap: does it stay pinned?
2. uncapped: how much headroom does it cost?

The run also confirms `ddagrab` sees Valorant in your display mode, and it saves the first **native 1440p** HUD frames (v0.1 recorded at 1080p, so there are none yet).

### Results: S2, HUD reading accuracy

One full match (Haven Swiftplay, 7 rounds, 11 min), read at 4 fps (2,716 frames). Scores are against the answer key, aligned with v0.1's measured offset (±0.5 s). "1080p" is OBS's downscale of your 1440p screen; "720p" is a further downscale with the same region fractions and templates.

| Reader | 1080p | 720p |
|---|---|---|
| Round starts (timer votes, clustered) | all 7 within 1.1 s (errors 0.36–1.06 s), 1 false | all 7 within 1.1 s, 0 false |
| Timer, single frame, within ±1 s | 59% | 75% |
| Score, single frame, exact | 93% | 68% |
| Alive counts (top-bar portraits), exact | 97.8% | 97.8% |
| Your kills (kill feed) | 7/7, 0 false | 7/7, 0 false |
| Your deaths (kill feed) | 7/7, 1 false | 7/7, 1 false |
| CPU per frame, all four readers | ≈1.7 ms | ≈1.7 ms |
| Black bars (85 frames × native/21:9/16:10/32:9) | pixel-exact | — |

Findings that shaped the design:
- **Dead players' portraits vanish** rather than greying out, so the alive count is the number of textured slots.
- **Kill-feed entries sit in fixed slots, and your portrait has a solid yellow background.** On the left means your kill, on the right your death, and both sides a Clove revive.
- **Clove revives create a second death in the same round**, at 266 s and 641 s. v0.1's `my_death` only took the first. The reader caught both, and the answer key now counts every death.
- **Single-frame timer reads are noisy** because the translucent box shows the scene behind it. Clustering every read into a round start fixes that at the events level.
- **Credits show bottom-right during rounds too.** In the buy phase the buy menu shows each teammate's credits, and your death shows a "KILLED BY …" recap with the combat report.
- **Team chat (bottom-left) shows player names.** It's added to the masked areas.

Caveats: this is one match. The digit templates were labeled by eye from the same recording, so the timer and score figures are optimistic. Health, abilities, credits, combat report, plant/defuse and minimap aren't measured yet (Phase 3). Native 1440p is untested until the in-game S1 run.

### Results: your minimap settings

Read from the v0.1 recording (frames at 100, 160, 230 s):
- **Rotate: on.** The map turns as you turn: Haven appears at different angles between frames, and the top of the minimap is your facing direction.
- **Keep player centered: on.** Your icon stays at the same point (≈ 11.7% across, 23% down the game area) while the map moves under it.
- **Size:** the minimap circle is about 38% of the screen height across (≈ 550 px at 1440p), near the large end.
- **Zoom:** low. Most of Haven fits inside the circle.
- Exact slider values can't be read from video. The layout stores measured fractions, so they aren't needed.
- **Vision cones: on. Region name: shown** above the minimap.

**Recommendation: switch to Rotate: Fixed, Fixed orientation: Always the same, Keep player centered: Off.** Keep size, zoom and vision cones as they are.
- **Why:** rotate + centered forces the reader to match each frame against the map image while searching over rotation and position. That's heavier and fails more often: the circle crops the map, abilities draw over it, and icons need un-rotating. With a fixed, uncentered minimap, positions are a direct lookup of where the icons sit, and your facing direction comes from your vision cone.
- **Cost:** the minimap frames in v0.1's recording, the only full match we have (11 min), won't match the new layout, so the minimap reader needs one new recording made after you switch (the S1 in-game run or any match). Nothing else harvested from v0.1 is affected: timer, score, portraits, kill feed, credits, health, abilities and combat report are all independent of the minimap.
- **If you keep your settings:** a rotating reader is still feasible. It's more work and CPU, with a lower accuracy ceiling.

## Phase 1: Both providers behind one interface (needs your OK)

- `coach/client.py` with `report()` / `followup()`, plus `coach/providers/openai.py` and `coach/providers/anthropic.py`, built from v0.1's two coach modules. **Nothing deleted.**
- `coach/keys.py`: `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` from the environment. If both are set, `[coach] provider` picks (default `openai`). Never written or logged.
- **Fix the cost math for both providers.** OpenAI's `input_tokens` includes cached and written tokens; Anthropic's excludes them. Add `pricing.py` with cached-read and cache-write prices.
- Per-call token logging to `api_calls` and `logs/api_calls.jsonl`: input / cache read / cache write (by TTL) / output / reasoning, cost, model, request id, duration, stop reason, raw usage.
- Cache settings per provider (Anthropic breakpoints; OpenAI automatic caching, `prompt_cache_key`, TTL), and a test that a second identical request shows cache reads.
- Test against the live APIs (your key, with your OK for the spend): whether strict structured output and a `get_frames` function tool work together in one request on each provider; and image token counts for a masked 1280×720 keyframe on gpt-6.2-sol and claude-opus-5-5.
- `core/gate.py`: coach calls refuse to run while `LIVE`.
- **Exit:** fake-client tests for both providers check request shape, usage normalization and cost math with each provider's field semantics, that no key appears in logs, and the `LIVE` refusal. A real v0.1 post-game run on OpenAI writes an `api_calls` row with sensible cached and uncached numbers.

## Phase 2: recorder/

- Ring (240 s), protecting segments by **move or copy, never hard link**, supervisor, encoder probe, `core/game.py`, `core/priority.py`, `core/paths.py` (`%LOCALAPPDATA%\ValCoach`).
- Tests on `testsrc` + libx264.
- **Exit:** a full match with on-time pruning and no FPS loss in the S1 A/B.

## Phase 3: hud/ + events/, offline

- The 2560×1440 layout as fractions of the game area, black-bar handling, and the minimap per your settings decision.
- Readers: timer/score/portraits → kill feed → credits and buy panel → combat report → health → abilities → minimap. Every reader is tested on native 1440p frames, frames downscaled to 1080p, and padded frames.
- Events builder, `valcoach replay <video>`, and an accuracy harness against `tests/answer_key/`.
- **Exit:** round boundaries within ±1 s, and ≥95% recall/precision for your kills and deaths, on every recorded match.

## Phase 4: clipper/ + live wiring

- Moments, scoring (including the economy/damage rules from credits and the combat report), protecting and retaining, post-match export, `clip.json`, masked keyframes, and the `get_frames` tool fed from retained segments.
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
- **First-run setup:** pick the monitor, check the encoder, check the HUD layout against a screenshot (resolution, black bars), give minimap settings advice, and pick the data-folder disk budget.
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
