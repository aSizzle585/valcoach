# ValCoach architecture (v0.2 target)

> **Status:** this is the target design and isn't built yet. v0.1 (tag `v0.1.0`) is the code currently in `src/valcoach/`, described in the README.
> The step-by-step plan, with Phase 0 results, is in [MIGRATION.md](MIGRATION.md).

## 1. What ValCoach does

ValCoach records your own Valorant matches from the screen and reads the HUD to work out what happened. It keeps short clips of the moments most worth reviewing, and after the match it coaches you on them: a review page with mistake markers on each clip, plus a push-to-talk conversation with the coach.

It ships as one Windows `.exe` with ffmpeg inside, so there's nothing else to install. All of its data lives in `%LOCALAPPDATA%\ValCoach`. Everything runs on your PC except the coaching call, which goes to OpenAI or Anthropic using your own API key.

**It should feel invisible:** open the app, then play. No game settings are required ([SETTINGS.md](SETTINGS.md)), and there are no setup chores. The HUD layout, its scale and the minimap mode are detected automatically from the first match. Manual calibration exists only as a fallback if detection fails.

## 2. Hard rules

| # | Rule | How the design enforces it |
|---|---|---|
| R1 | **Screen capture only.** Never read/write game memory, inject, hook, or interact with the VALORANT process beyond detecting that it's running. | Game data comes only from captured pixels (recorder → hud). `core/game.py` detects the game by process name from a process snapshot and never opens a handle to it. No global keyboard/mouse hooks, no input automation, and no Riot Client API or unofficial Riot endpoints. |
| R2 | **Nothing is shown, spoken, or notified during a live match.** | Live components have no UI. `core/gate.py` holds the match state. While a match is live, the app shows a placeholder and voice is off. Logs go to files only. |
| R3 | **Capture/analysis runs at below-normal priority with limited threads; API calls, speech, and clip export wait until the match ends.** | `core/priority.py` sets below-normal priority and thread caps on the live process and on ffmpeg. Coach calls, speech and export call `gate.require_post_match()` and run from a post-match queue that suspends if the next match starts. |
| R4 | **API keys come from `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` only**, and are never hardcoded, written or logged. | `coach/keys.py` reads the environment and returns a provider plus key. If both keys are set, `[coach] provider` decides (default `openai`). The key goes straight into the SDK client. A logging filter redacts anything that looks like a key, and the exe shows a "missing API key" screen when neither is set. |
| R5 | **Every API call logs input / cache-read / cache-write / output tokens and estimated cost.** | Every provider call goes through `coach/client.py`, which normalizes each provider's usage fields into one row in `api_calls` and `logs/api_calls.jsonl`, failed calls included. |
| R6 | **Offline-testable.** | hud readers and the events builder are pure functions of frames and readings. Capture sits behind a `FrameSource` that also has folder and video implementations. Tests need no game, GPU, network, API key or microphone. |
| R7 | **One .exe**, no extra installs. | PyInstaller `--onefile`. A trimmed ffmpeg is bundled and extracted once to `%LOCALAPPDATA%\ValCoach\bin`. Voice models download on first use. See Phase 8 in MIGRATION.md. |
| R8 | **All app data in `%LOCALAPPDATA%\ValCoach`.** | `core/paths.py` is the only place that builds data paths (§6). |

## 3. Overview

```
LIVE  (minimal work: one capture, below-normal priority, nothing on screen)

  screen ──► recorder/  (bundled ffmpeg: ddagrab → NVENC/AMF/QSV)
               │                              │
               │ 2 s segments                 │ native-resolution HUD crops at 4 fps (same clock)
               ▼                              ▼
         buffer/  (~4 min ring)            hud/ (live readers only: kill feed, timer, score, portraits)
               │                              │      + minimap crops saved as-is (no tracking live)
               │ protect = move/copy out      ▼
               │ of the ring folder        events/ ──► kills, deaths, round boundaries
               ▼                              │
         matches/<id>/retained/  ◄──────── protect segments around each kill, death and round

MATCH ENDS ──────────────────────────────────────────────────────────────────

POST-MATCH  (job queue, suspends if the next match starts)

  hud/minimap  ──► position + facing per frame (register crops against the map image)
  events/      ──► full per-second timeline (adds positions, economy, combat report)
  clipper/     ──► score moments → clip.mp4 + clip.json + masked keyframes; unused protected segments deleted
  coach/       ──► report.json   (OpenAI or Anthropic, key from env, every call logged)
  app/         ──► review UI with mistake markers; push-to-talk conversation
```

The HUD readings and the video come from one capture and share one clock, so v0.1's whole video-alignment step disappears.

## 4. Match lifecycle and the gate

| State | Entered when | What runs | What's allowed |
|---|---|---|---|
| `NO_GAME` | VALORANT process not found | a process check every 5 s | post-match jobs, app, voice |
| `MENUS` | process found, no match HUD | recorder + hud, watching for a match start | post-match jobs, app, voice |
| `LIVE` | round timer/score HUD appears (agent select too, if detectable, see D3) | recorder; live HUD readers (kill feed, timer, score, portraits); saving minimap crops; detecting kills, deaths and round boundaries; protecting segments around them | nothing user-facing: no API calls, speech or export; no minimap tracking, scoring or clip cutting |
| `POST_MATCH` | final score reached, or the match HUD has been gone for 20 s | (nothing live) | post-match jobs, app, voice |

`require_post_match()` raises `LiveMatchError` in `LIVE`. The post-match queue saves each step's output, checks the gate before every step, and suspends while `LIVE`. Long steps pause mid-step too: `core/pause.PauseSignal` follows the gate, and every post-match loop (the HUD pass, minimap setup, each minimap worker) calls `checkpoint()` once per frame, so work stops within a frame of a match starting and resumes where it was (built and checked in Phase 3b).

## 5. Components

### 5.1 recorder/

- **Capture:** one bundled-ffmpeg subprocess capturing the monitor that shows VALORANT, with one of two OS screen-capture APIs (never a window, so nothing touches the game process):
  - `dda`: Desktop Duplication (`ddagrab`). Native resolution only: this ffmpeg has no working GPU scaler for its frames.
  - `wgc`: Windows Graphics Capture (`gfxcapture`), which can downscale inside the capture on the GPU. When it does, the HUD comes from native-resolution WGC captures at 4 fps: either one of the whole screen cropped on the CPU (`hud_capture = "full"`, Phase 2) or one per HUD region cropped inside the capture, with the archive encoded straight from GPU textures (`"crop"`, Phase 3a; the default: −3.2% 1% lows at a 144 cap against −8% for `"full"`). DDA always uses `"full"`.
  - **Default: `wgc`, downscaled to 1080p inside the capture, 30 fps, CQ 28**, picked by the in-game A/B (MIGRATION.md, Phase 2 results). Most of the old FPS loss came from grabbing full-resolution frames. Shrinking them inside WGC before anything copies them cuts the uncapped loss from −15.5% (DDA 1440p60) to about −5%. At a 144 cap, median FPS doesn't change. The present mode stays Hardware: Independent Flip.
  - Known cost: the second, native-resolution HUD capture lowers 1% lows at a 144 cap by about 8%. Phase 3 measures alternatives (in-capture crops, fewer archived regions or a lower archive rate, a DDA HUD source).
- **Encode:** chosen by really encoding a few test frames with each, in this order: `h264_nvenc`, `h264_amf`, `h264_qsv`, then `libx264` (CPU, capped at 1080p30 and 2 threads). If ffmpeg dies at start-up with one, the next is tried. There's a keyframe every second.
- **Output:** the `segment` muxer writes 2 s MPEG-TS segments with monotonically increasing names (`buffer/video/seg_<n>.ts`, the counter persists across restarts) and a CSV list that ffmpeg appends to as each segment completes.
- **Ring:** `ring.py` deletes complete segments that ended more than `buffer_seconds` before the newest, default **240 s** (4 min). It never touches the segment being written, or one that a pending protection still wants.
- **Protecting segments:** they are always **moved** (rename, same drive) or **copied** out of the ring folder into `matches/<id>/retained/`, **never hard-linked**. ffmpeg reopens and truncates a segment filename when it reuses it, which would corrupt a hard link. Monotonic names plus move/copy keep a protected file safe whatever ffmpeg does next. A protection can reach into the future (a kill at t wants t−20 … t+4) and takes each segment as it completes. Each destination gets a `segments.jsonl` manifest, which export reads.
- **HUD tap:** a second output of the same ffmpeg process sends the live readers' crops (top bar, kill feed) over a pipe at 4 fps, **at native resolution and before any scaling or encoding**, packed into one raw frame. That's one capture and one clock: frame n is the source frame at exactly n/4 s. Run times map onto the app's monotonic clock through one offset per ffmpeg run. HUD reads never come from the downscaled or compressed recording: in Phase 0, 720p frames cut score accuracy from 93% to 68%. The reader never blocks ffmpeg: if nobody consumes, it drops the oldest frame.
- **HUD archive:** a third output saves all four native crops (top bar, kill feed, minimap, bottom bar) near-lossless at 4 fps in 60 s MKV segments (`buffer/hud/`), one titled stream per region, for the post-match readers.
- **Limits:** `BELOW_NORMAL_PRIORITY_CLASS`, `CREATE_NO_WINDOW`, `-filter_threads 1 -filter_complex_threads 1`. A supervisor restarts ffmpeg on failure (with back-off) and records the gap; stopping sends `q` so the last segment is finalized.
- **When it runs:** whenever the game process is up.
- **Disk:** with the default the recorder writes about 42 MB/min: 12.5 for the video and 30 for the HUD archive (S1 and v0.1 wrote 250–330 MB/min). The 4-minute ring holds about 50 MB of video. The quality is configurable.
- **Spike S1 (Phase 0) measured,** at 2560×1440, 60 fps, desktop:
  - ffmpeg used 0.6% of total CPU (p95 2.3%), including a full-frame 4 fps tap
  - NVENC encoder load was 21%
  - GPU load went up about 5 points over baseline
  - segments were exactly 2.000 s
  - the HUD tap ran at 4.0008 fps with 12 ms drift over 60 s

  The in-game uncapped A/B then measured a 24% median FPS loss. Phase 2's default cuts it to about 5% (MIGRATION.md).

### 5.2 hud/

- **Interface:** `read(view) -> dataclass`. A `View` holds the native-resolution capture crops of one moment, their screen origins and the `Layout`; `view.native(element)` cuts one HUD element at native size and `view.ref(element)` resizes it to reference size. Readers are pure functions.
- **Resolution independence from day one:**
  - `game_area(frame)` finds the 16:9 picture inside any black bars (16:10 letterbox, 21:9/32:9 pillarbox).
  - Every HUD element is a box in **reference pixels** (the 16:9 game area at 1920×1080) with an anchor (top-centre, top-right, bottom-right, …). `Layout` maps it to the screen through the game area and the **HUD scale**, which grows or shrinks each element around its anchor. The boxes live in `hud/layout.py`.
  - Glyph templates are size-normalized and ship as package data (`hud/templates/*.json`).
  - Tests run the same frames natively and downscaled.
  - In S2 the black-bar finder was pixel-exact on 85 frames × 4 layouts, and the readers gave the same results at 1080p and 720p (MIGRATION.md).
- **Automatic layout detection (no calibration step):**
  - `hud/layout_detect.py` finds the game area, then the HUD scale: a coarse-to-fine search (0.80–1.25) correlating the top bar's gradient image with a template built from development frames (`templates/topbar.json`). Built in Phase 3a.
  - The minimap's ring, mode and zoom are detected post-match from the first rounds' minimap crops (§5.2.1) and stored in `Layout.minimap`.
  - `ensure()` caches the result in `%LOCALAPPDATA%\ValCoach\layout.json` and re-checks it against each new match's frames (`verify`).
  - If detection fails, the default layout for the screen is used and recording carries on; the app later asks once for the fallback (click the timer and the minimap on a screenshot).
- **Live vs post-match readers:**
  - Live readers are only those needed to protect segments: kill feed, timer, score, portraits.
  - Everything else (minimap tracking, credits, combat report, health, abilities) runs after the match on the saved native-resolution crops.
- **Readers:**
  - `timer_score`: round timer, spike icon, team scores, and the top-bar portraits. A dead player's portrait **disappears**, leaving a flat slot, so the alive count is the number of textured slots.
  - `killfeed`: fixed entry slots that stack from the top at a fixed pitch. Your portrait has a **solid yellow background**: on the left if you got the kill, on the right if you died, and on both sides for a Clove revive. The killer's bar is teal for allies and red for enemies.
    - New entries are detected by **slot logic**: the feed only appends at the bottom and only moves entries up. Each current entry is matched one-to-one to a known entry in the same or next slot within the last 2 s.
    - So a briefly unreadable entry isn't double-counted (the Phase 0 "false death": a red damage tint turns your yellow portrait orange), and a new entry is counted even when older ones shift or fade at the same moment.
    - **Tint compensation:** the red damage vignette shifts your yellow portrait towards orange, so a second hue window (orange) is also read and flagged `tinted`. A tinted read may continue a known entry but never start one, because coral-red enemy bars fall in the same window.
  - `bottom`: your credits (bottom-right, visible during rounds too), health, ammo, ability charges and ult points. Credits with a leading zero are a misread and are dropped. The buy menu's team panel (teammates' credits) is not built yet.
  - `combat`: on your death, the combat report: damage dealt to and taken from each enemy. Rows are found wherever the panel sits (its height depends on the number of enemies involved) by their fixed pitch, centred in the panel.
  - `minimap`: see §5.2.1.
- **Techniques:** OpenCV top-hat + template matching and colour/texture tests, with no OCR or ML. S2 measured about 1.7 ms per frame for timer, scores, portraits and kill feed combined.
- **Masking:** the layout also lists **name areas** (kill feed, team chat, buy-menu team panel, combat report, death recap). They're blacked out on every image that leaves the PC and on committed fixtures.
- **Frame sources** (`hud/sources.py`): `tap_view` (the recorder's live tap), `archive_views` (the native HUD archive, every region decoded in lockstep), `video_views` (a full-screen video, development only). Test fixtures are native-resolution crops. Other resolutions are tested with real native captures; downscaled frames only stand in until those exist, and are labeled as such.

#### 5.2.1 Minimap: every mode, nothing to configure

Built in Phase 3b (`hud/minimap/`); results in MIGRATION.md 3b.

- **Reference images:** `gamedata/maps.py` downloads valorant-api.com's map list, each map's minimap image (`displayIcon`) and its world↔image transform, cached for 30 days in `cache\gamedata\`. `reference.py` turns the image into a floor image at 1/16, 1/8 and 1/4, plus a "walkable" image (floor dilated by 3 m).
- **One model for every mode:** a minimap pixel `o = c + k·R(θ)·(g − p)` for a map-image point `g`, where `c` is the ring centre, `k` the zoom, `θ` the map's rotation and `p` the map point under the ring centre.
  - Rotating: `θ` follows your facing (facing = −90° − θ). Fixed: `θ` is locked per round.
  - Centered: `p` is your position. Non-centered: your yellow icon is found and mapped through the same transform; its arrow gives facing. A fixed, non-centered map is static.
- **Detection** (`geometry.py`, from minimap crops early in the first rounds): centered = your icon sits at one spot (then the ring is searched around it); otherwise the viewport is the bounding circle of where the floor shows. Map moves = the floor changes between frames 1 s apart. Rotating = the tracked rotation spreads within rounds.
- **Map and zoom from the minimap alone** (no Riot data): every playable map × a zoom grid is searched whole-map at 1/16 on 3 frames (spread over the worker pool), the best 3 are re-scored at 1/8 on a finer grid, and the zoom is polished. The zoom turned out constant per map-image pixel (0.37 on Haven and Lotus), so the cached zoom carries to new maps. ~17–22 s per match.
- **Live:** only the minimap crops are saved, as native-resolution, near-lossless 4 fps video. No tracking work happens live.
- **Tracking** (`tracker.py`, post-match, per round, in parallel workers):
  1. Matching compares the crop's "map floor" mask with the reference's floor image (fast normalized correlation; invalid pixels set to the mean). Coloured pixels (abilities, icons), your icon and everything outside the ring are masked out.
  2. Each frame: a local search at 1/8 (±12° in 3° steps around the predicted rotation, ±5 px), then one position refinement at 1/4.
  3. Centered modes: the ring centre must be within 3 m of floor, since it's where you stand. This removes most wrong locks.
  4. Weak frames trigger a whole-map search at 1/16 confirmed at 1/8; weak stretches are re-tracked backwards from the next confident frame; positions and angles are median-smoothed.
  5. ~13 ms per frame of tracking, ~20 ms with decoding and icons, one thread per worker at below-normal priority.
- **Icons** (`icons.py`): ally (teal) and enemy (red) icons are found by their ring's centre (a ring-shaped filter on a colour mask, only in boxes around coloured blobs), which separates touching icons; the arrow gives each one's facing. They go through the same transform into map coordinates.
- **Which frames** (`windows.py`, `clipper/moments.py`): windows around the protected moments (your kills and deaths −20…+4 s, round ends −12 s, round starts +8 s), cut to the live round and to the time you're alive (after your death the minimap follows the teammate you spectate; a revive reopens it). `replay --full-minimap` tracks every alive frame.
- **Output per tracked frame:** your position (world metres, map pixel, nearest callout), facing, the view radius, ally and enemy icons, and the match score; low-score frames are marked and treated as unknown downstream.
- **Accuracy** (held-out Haven and Lotus, at kill moments): position median 0.58–0.67 m (90–100% within 2 m), facing median 0.9–1.8°, allies within 5 m 76% overall (Haven 91%, Lotus 67%). No time lag between the minimap and Riot's positions. Fixed and non-centered modes are tested on synthetic minimaps only.

### 5.3 events/

- **Live, minimal:** kills, deaths and round boundaries only, which is enough to protect the right segments.
- **After the match:** the full per-second timeline is built from the saved crops: positions and facing from the minimap tracker, economy, combat report, health and abilities.
- `builder.py` runs incrementally for the live subset (`full=False`) and in batch after the match. `rounds.py` is the round state machine, `killfeed.py` the slot tracker, `postmatch.py` the post-match additions (buy phase, combat report, util, ult, 1 Hz ticks). `replay.py` runs the whole pipeline on a saved recording (`valcoach replay <folder>`).
- **Round clock:** every timer read votes for `round start = t − (100 − value − 0.5)`: the clock shows whole seconds rounded down, so a read of `v` means `v + 0.5` s left on average. A round is a tight cluster of votes that includes values ≥ 50 and at least 3 distinct values, which separates it from the buy-phase countdown and from a display frozen after a defuse.
- **Round end:** the midpoint between the last running clock read and the first sign of the end (a score change or the end-of-round countdown). The countdown waits up to 3 s for the score to name the winner. A plant is 2 spike-icon reads within 1.25 s (the icon flickers while fading in).
- **Tick (1 Hz):** `t, round, phase, round_clock, health, my_pos, my_callout, allies_alive, enemies_alive, abilities, ult_points, credits`.
- **Events:**
  - `round_start`, `round_end{won}`
  - `my_kill{victim_agent, headshot}`, `my_death{killer_agent}` (a round can have more than one death: Clove revive), `revive`, `ally_death`, `enemy_death`
  - `plant`, `defuse`, `detonate`, `util_used{slot}`, `ult_ready`, `damage_taken{amount}`
  - `buy_phase{my_credits, team_credits?}`, `combat_report{per_enemy: dealt, taken}`
- **Optional data source later:** events and clipper take an optional `MatchDataSource` (enrichment only) so an *official* Riot API source can be added without touching them. It's not built.

### 5.4 clipper/

- **Live (minimal):** around every kill, death and round boundary, protect the surrounding segments by moving or copying them out of the ring. No scoring happens live. Protected video is capped by a disk budget (default 3 GB); if it's hit, the oldest round-boundary-only protections go first, then kills, keeping your deaths last.
- **After the match:** run the minimap tracker, then score every moment with explainable weighted rules on the full timeline, keep those scoring at least `min_score` (up to `max_clips`), cut the clips, and **delete every protected segment that didn't make the cut**.
- **Rules carried over from v0.1:**
  - From the kill feed, alive counts and timer: first death, untraded death, early death, lost advantage.
  - From the HUD credits and combat report: low-damage death, expensive death (spend = credits before the buy minus after), bought alone / saved while team bought (team credits, when the buy panel was open).
  - New ones: died with utility unused, repeated damage without a trade.
- **Export:** for the top `max_clips` moments:
  - For each one, concatenate and trim the retained segments with stream copy into `clip.mp4` (from 20 s before the focus to 4 s after), extract masked keyframes, and write `clip.json`.
  - Then delete the retained segments and unused moments.

### 5.5 coach/

**One interface, two providers.** `coach/client.py` exposes `report(packet)` and `followup(conversation, text)`. `coach/providers/openai.py` (Responses API) and `coach/providers/anthropic.py` (Messages API) implement them. `keys.py` picks the provider (R4). Default models: `gpt-6.2-sol` and `claude-opus-5-5` (configurable).

**Token-saving design, on both providers:**
1. **Text timeline first.** The first request has the anonymized packet (per-clip events, ticks, callouts, economy, combat report) and no images.
2. **`get_frames` tool.** The model asks for specific frames, `get_frames(clip_id, [t_s...])`, and gets masked JPEGs back only for those moments, with a per-match cap on frames.
3. **Structured JSON output** for the report (OpenAI `text.format` json_schema strict; Anthropic `output_config.format`).
4. **Prompt caching** with stable content first: instructions → knowledge base → map/agent notes → match packet → conversation.
5. **Image masking** of name areas (§5.2).
6. **Per-call token and cost logging** (R5).

**Provider differences.** OpenAI figures come from developers.openai.com, read 2026-12-05. Anthropic figures come from Anthropic's API reference.

| | OpenAI (Responses API) | Anthropic (Messages API) |
|---|---|---|
| Caching | **Automatic** for supported models; optional explicit breakpoints on GPT-5.6+ (`prompt_cache_options`) | **Explicit** `cache_control` breakpoints (max 4) or top-level automatic caching |
| Minimum cacheable prefix | 1,024 tokens (GPT-5.6+) | 512 tokens (Opus 5.5 / Sonnet 5.5) |
| Cache lifetime | `ttl` `30m` (default) or `12h` | `5m` (default) or `1h` |
| Cache write price | 1.25× input (30m), 2.5× (12h) | 1.25× input (5m), 2× (1h) |
| Cache read price | 0.05× input on gpt-6.2-sol/astra | 0.05× on Opus 5.5 / Sonnet 5.5 |
| What breaks the cache | any prefix change, including `tools` and `text.format` | any prefix change; also changes to images, `tool_choice`, effort/thinking |
| Usage fields | `input_tokens` **includes** cached and written: `input_tokens_details.cached_tokens`, `.cache_write_tokens` (`.cache_write_tokens_details.ttl_30m_tokens/ttl_12h_tokens`); `output_tokens`, `output_tokens_details.reasoning_tokens` | `input_tokens` **excludes** cache: `cache_read_input_tokens`, `cache_creation_input_tokens` (`cache_creation.ephemeral_5m/1h_input_tokens`); `output_tokens` |
| Image tokens | **1,105 tokens for a 1280×720 frame** on gpt-6.2-sol and gpt-6-luna (measured 2026-12-05 with the token-count endpoint) | measure with `count_tokens` (pending a key) |
| Structured output + tools together | **Works** (live, 2026-12-05, gpt-6-luna): strict `json_schema` plus a function tool in one request; reasoning items replayed with `include=["reasoning.encrypted_content"]` under `store=False` | **Pending a key**; built and fake-tested |

**Prices**, USD per million tokens, standard tier. `pricing.py` holds these; recheck when updating.

| Model | Input | Cached read | Write (short / long TTL) | Output |
|---|---|---|---|---|
| gpt-6.2-sol | 2.00 | 0.10 | 2.50 / 5.00 | 10.00 |
| gpt-6.2-astra | 8.00 | 0.40 | 10.00 / 20.00 | 40.00 |
| gpt-6-luna (dev tests) | 0.10 | 0.01 | 0.125 (one price, retention not stated) / 0.125 | 0.50 |
| claude-opus-5-5 | 4.00 | 0.20 | 5.00 / 8.00 | 20.00 |
| claude-sonnet-5-5 | 2.00 | 0.10 | 2.50 / 4.00 | 10.00 |

**Cost math**, normalized per call:
- **OpenAI:** `uncached = input_tokens − cached − written`.
- **Anthropic:** `uncached = input_tokens`.
- **Both:** `cost = uncached × in + cached × read + written_short × write_short + written_long × write_long + output × out`.
- Reasoning tokens are billed as output.

This fixes v0.1, which billed cached tokens at the full input price. Each `api_calls` row stores the normalized fields plus the raw usage JSON.

**Knowledge base** (`coach/kb/`, committed and shipped inside the exe): Markdown fundamentals, map and agent notes, and `benchmarks.json`, loaded in a fixed order with a content hash logged per call.

**Output schema (`CoachReport` v2):**
- `match_summary`, `focus_for_next_match`, `positives`
- `top_habits[{habit, evidence_clips, fix, drill}]`
- `clips[{clip_id, what_happened, mistakes[{t_s, category, title, why, do_instead, drill, severity, confidence}]}]`

### 5.6 app/

- **Local web UI** served by the exe on 127.0.0.1 and opened in the default browser after a match (never on its own).
  - It shows a placeholder while `LIVE`.
  - A clip list and a video player with mistake markers at `t_s`.
  - Model text is HTML-escaped.
- **Screens for the .exe:**
  - a "missing API key" screen: how to set `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`, then restart
  - no setup steps: the monitor, encoder, HUD layout and minimap mode are detected automatically. The missing-key screen is informational, and recording works without a key.
  - the Riot disclaimer
- **Voice:**
  - push-to-talk on an in-app key or button
  - speech-to-text → `followup` on the cached match context → text-to-speech
  - voice models download to `%LOCALAPPDATA%\ValCoach\models` on first use
  - replies can seek the player to `{clip_id, t_s}`

### 5.7 Shared modules

- `orchestrator.py`: the live loop and the post-match queue.
- `core/`:
  - `gate.py`
  - `priority.py`
  - `game.py`
  - `paths.py`: everything under `%LOCALAPPDATA%\ValCoach`
  - `storage.py`: SQLite
  - `logs.py`: key redaction
  - `ffmpeg.py`: the bundled binary, extracted once to `bin/` and checked by hash
- `gamedata/`: valorant-api.com static data (agents, maps, weapons, callouts, minimap images and transforms, kill-feed icons), cached.
- `config.py`: pydantic config in `%LOCALAPPDATA%\ValCoach\config.toml`. It never holds keys.

## 6. Data on disk

```
%LOCALAPPDATA%\ValCoach\
  bin\ffmpeg.exe                 extracted from the exe on first run
  models\                        voice models, downloaded on first use
  config.toml
  layout.json                    detected HUD layout, scale, and minimap ring, mode and zoom per map (re-checked each match)
  valcoach.db
  buffer\                        live ring of 2 s segments
  matches\<YYYYMMDD-HHMMSS>\
    timeline.json   readings.jsonl (debug, off by default)
    retained\                    segments moved/copied out of the ring
    clips\<clip_id>\clip.mp4  clip.json  frames\
    packet.json  report.json  conversation.jsonl
  logs\valcoach.log  logs\api_calls.jsonl
  cache\gamedata\                maps.json, minimap images (valorant-api.com, 30-day refresh)
```

`clip.json` (written by the clipper, never modified afterwards):

```json
{
  "clip_id": "r07-death",
  "round": 7,
  "side": "attack",
  "recording_t0_s": 1843.0,
  "duration_s": 24.0,
  "focus_s": 20.0,
  "score": 4.5,
  "codes": ["first_death", "untraded_death", "low_damage_death"],
  "reasons": ["First death of the round (0:18)", "Untraded within 3s", "Dealt 12 damage (combat report)"],
  "events": [
    {"t_s": 12.4, "type": "util_used", "slot": "E"},
    {"t_s": 20.0, "type": "my_death", "killer": "Enemy Jett"}
  ],
  "ticks": [{"t_s": 0, "health": 100, "callout": "A Main", "allies_alive": 5, "enemies_alive": 5, "credits": 850}],
  "combat_report": [{"enemy": "Enemy Jett", "dealt": 12, "taken": 150}],
  "keyframes_available": [8.0, 12.0, 16.0, 18.0, 19.0, 20.0]
}
```

## 7. Code layout

```
src/valcoach/
  __main__.py          entry point (exe and CLI): run, review, replay <video>, doctor, calibrate
  config.py  orchestrator.py  doctor.py
  core/                gate, priority, pause (cross-process pause signal), game, paths, storage, logs, ffmpeg
  gamedata/            valorant-api.com static data (maps.py: maps, transforms, callouts, minimap images)
  recorder/            ffmpeg command, process supervisor, ring (prune / protect by move or copy)
  hud/                 layout (reference boxes, scale, black bars), layout_detect (automatic), sources, readers/,
                       templates/*.json, minimap/ (reference, geometry, tracker, icons, windows, run)
  events/              model, rounds, killfeed, builder, analyze (HUD pass + minimap jobs), postmatch, replay
  clipper/             moments (protected windows, built in 3b), scoring, retain, export
  coach/
    client.py          provider-neutral interface + usage normalization + logging
    keys.py            env-var provider/key selection
    pricing.py
    providers/         openai.py, anthropic.py
    prompts.py  packet.py  frames.py (get_frames tool)  conversation.py  kb/
  app/                 server.py, static/, voice/
packaging/             PyInstaller spec, ffmpeg trim script, release checklist
tests/
  answer_key/          anonymized Riot match data from v0.1 (ground truth only)
  fixtures/hud/        crops + expected JSON (names blacked out)
  fixtures/readings/   recorded readings + golden timelines
  fixtures/masked/     the only place images may be committed (player names masked)
tools/                 dev-only scripts, never imported by src/: answer key, spikes, record_matches (test data),
                       mask_fixtures, privacy_check (+ install_hooks for the pre-commit hook)
docs/
```

## 8. Testing

- **Unit:** readers against PNG crops, event rules against hand-written readings.
- **Replay:** recorded readings against golden timelines.
- **Media:** ring, protect and export on `testsrc` + libx264 video.
- **Coach:** fake OpenAI and Anthropic clients checking:
  - request shape per provider (cache settings, tools, schema)
  - usage normalization and cost math, with both providers' field semantics
  - refusal during `LIVE`
  - that keys never appear in logs
- **Resolution:** every reader test runs native and downscaled, plus black-bar padded frames.
- **Accuracy harness** (`tools/`): readers and events against `tests/answer_key/`. Matches recorded after Phase 0 form a **held-out test set**: templates and thresholds are never built from them.
- **Privacy guard:** `tests/test_privacy.py` and the pre-commit hook run `tools/privacy_check.py`. It fails if any image is committed outside `tests/fixtures/masked/`, any video at all, any UUID-shaped or 78-character PUUID-shaped string, or any name or id from the local denylist (your Riot ID, other players' names, account and match ids), built from never-committed local sources.

## 9. Decisions

| # | Topic | Decision / recommendation |
|---|---|---|
| D1 | Riot APIs | **Decided:** remove the Riot Client and unofficial match-history code from the app. Keep downloaded matches in `tests/answer_key/` (anonymized) as ground truth. The interfaces stay open for an optional official-API source, which isn't built. |
| D2 | Game settings | **Decided:** no settings required. Every minimap mode is supported, starting with yours (rotate on, centered on), detected automatically. Resolution-independent from day one; first target 2560×1440 16:9. |
| D7 | Setup | **Decided:** automatic HUD layout, scale and minimap detection from the first match. Manual calibration only as a fallback. First run is: open the app, play. |
| D8 | Live vs post-match work | **Decided:** live = kills, deaths, round boundaries and protecting segments. Post-match = minimap tracking, scoring, clip cutting, deleting unused protected segments. |
| D3 | When post-match work starts | Recommendation: at the final score; suspend when the next match's HUD appears. |
| D4 | App shell | Local web UI served by the exe. |
| D5 | Voice engines | Local speech-to-text and Windows voices; models downloaded on first use. |
| D6 | Game audio | Video only for v0.2. |

## 10. Risks

| Risk | Mitigation |
|---|---|
| A HUD patch breaks readers | Per-patch fixtures, readers that fail to "unknown", the accuracy harness. |
| Settings vary between players | Fractions of the game area, black-bar detection, automatic layout/minimap detection, all minimap modes supported, manual fallback only if detection fails. |
| The minimap tracker on rotating + centered maps is the hardest reader | It runs post-match only, with a floor prior, whole-map relocation and backward re-tracking of weak stretches. Measured against answer keys on held-out matches (MIGRATION.md 3b.5: 0.58–0.67 m median), and the clipper/coach treat low-score frames as unknown. |
| In-game FPS cost | S1 measured −24% uncapped. Phase 2's A/B (PresentMon) picked WGC 1080p30 CQ 28: about −5% uncapped and no median loss at a 144 cap. 1% lows at the cap still drop about 8% from the native HUD capture, which Phase 3 addresses with the same A/B tool. |
| The unsigned `.exe` triggers SmartScreen / antivirus (PyInstaller onefile is often flagged) | Code signing, release checklist (Phase 8). |
| Anti-cheat / terms of service | Screen capture only, no game-process interaction, all feedback after the match, Riot disclaimer, Riot Developer Portal registration before release. |
| Provider drift (prices, caching rules, image costs) | `pricing.py` and the provider adapters are the only places that know; recheck the docs on each release. |
