# ValCoach

ValCoach records your Valorant matches and finds your worst rounds. It saves a clip and keyframes for each one and, after the match, gets AI coaching on them. Everything runs locally on your PC.

- **During a match:** OBS records using the GPU's hardware encoder (NVENC), and a tiny watcher polls the Riot Client every 2s. Nothing is shown on screen.
- **After a match:** ValCoach:
  1. pulls your match's round-by-round data (kills, timings, economy, positions),
  2. scores each round,
  3. cuts clips and keyframes for the worst ones,
  4. sends an anonymized packet to the AI (OpenAI by default),
  5. writes `data/matches/<id>/report.html`.

## Safety (Vanguard / Riot policy)
- ValCoach never opens, reads, or injects into the VALORANT process. It uses no drivers, no input automation and no keyboard hooks.
- Nothing appears during a match. Riot's third-party policy bans tools that "draw conclusions for you during gameplay", so all analysis happens after the match.
- It fetches only **your own** finished matches, using about 2–3 requests per match.
- Other players are anonymized ("Ally Sova", "Enemy Jett") everywhere, including in what's sent to the AI.
- The match-data endpoints are unofficial (they're the ones the Riot Client itself uses). For low-volume, read-only personal use the risk is low, but it is not zero.

## Setup
1. **Python env.** It's already created in `.venv`. To recreate it:
   ```
   python -m venv .venv
   .venv\Scripts\python -m pip install -e ".[dev]"
   ```
2. **ffmpeg.** Run `winget install Gyan.FFmpeg`. It's already installed on this PC.
3. **OBS** (one-time setup):
   - Turn on **Tools → WebSocket Server Settings → Enable WebSocket server**. Port 4455; set a password.
   - Under **Settings → Output → Recording**, use Output Mode **Advanced** and set:
     - Recording Format: **Hybrid MP4** (or MKV)
     - Encoder: **NVIDIA NVENC H.264**
     - Rate control: **CQP**, level ~23
     - **Keyframe interval: 1s**, so clip cuts land on the right second
   - Under **Settings → Video**, set Output 1920×1080 at 60 FPS (30 FPS halves disk use).
   - Add a **Game Capture** source in "Capture specific window" mode → `[VALORANT-Win64-Shipping.exe]`.
4. **Config.** Copy `config.example.toml` to `config.toml` and put the OBS websocket password in it.
5. **OpenAI API key.** Create one at platform.openai.com, then set it as the `OPENAI_API_KEY` user environment variable (Start → "Edit environment variables for your account"). Open a new terminal afterwards so it's picked up.
   To use Claude instead, set `ANTHROPIC_API_KEY`. Whichever key is set is used; if both are, `[coach] provider` picks (default `openai`).
   Every AI call is logged with its tokens (input / cached / cache-written / output) and estimated cost, in the `api_calls` table and `data/logs/api_calls.jsonl`.
6. **Check.** Open VALORANT and OBS, then run:
   ```
   .venv\Scripts\python -m valcoach doctor
   ```

## Use
```
.venv\Scripts\python -m valcoach run                  # leave running while you play
.venv\Scripts\python -m valcoach analyze latest --open  # analyze manually (e.g. watcher wasn't running)
.venv\Scripts\python -m valcoach analyze latest --dry-run  # build packet + count tokens, no AI call
.venv\Scripts\python -m valcoach analyze <id> --video "D:\rec\2026-11-28 22-41-03.mkv"  # use your own recording
.venv\Scripts\python -m valcoach report latest --open   # re-render a report
.venv\Scripts\python -m valcoach import-benchmarks eco_stats.csv eco_rounds.csv
```

### First match: check the alignment
Play a **Swiftplay** match with `run` going. Then open the clips in the report. Your death should land about 4s before the end of each clip.
- If clips are consistently early or late, set `[media] extra_offset_ms` in `config.toml` (+ means later in the video) and rerun `analyze`. Rerunning reuses the cached match data.
- Once clips line up, set `keep_full_recording = false` to auto-delete full recordings after clipping.

## Pro benchmarks
`import-benchmarks` reads economy CSVs (VCT data from Kaggle or vlr.gg) and writes `data/benchmarks.json`. The coach then cites real win rates by buy type (e.g. "eco vs full-buy wins 20%"). Without that file, the coach is told not to quote any statistics.

It understands two CSV layouts:
- Per-type counts, with columns like `Type, Initiated, Won`.
- One row per team per round, with columns like `Match Name, Round Number, Team, Type, Outcome`. With this layout it also builds buy-vs-buy matchups.

## Cost
Roughly $0.10–0.30 per match with the default `gpt-6.2-sol` (4 flagged rounds × 5 keyframes, plus reasoning tokens). `gpt-6.2-astra` (`[coach] model`) is OpenAI's flagship and costs about 4× more. Run `analyze latest --dry-run` to see the exact input token count first.

Requests are sent with `store=false`, so OpenAI doesn't keep the responses.

## Tests
```
.venv\Scripts\python -m pytest
```
