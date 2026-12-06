# ValCoach: rules for every session

ValCoach is a local Valorant self-coaching tool (Python 3.11+, Windows). v0.1 (tag `v0.1.0`) lives in `src/valcoach/` and is being redesigned.
Target design: `docs/ARCHITECTURE.md`. Phased plan and results so far: `docs/MIGRATION.md`. Module paths below refer to the target layout.

## Hard rules (never break these)

1. **Screen capture only.** Never read/write game memory, inject, hook, or interact with the VALORANT process beyond detecting that it's running.
   - Detect the game by process name from a process snapshot, and never open a handle to it.
   - No global keyboard or mouse hooks and no input automation. Push-to-talk is a key in the app's own window.
   - No Riot Client API or unofficial Riot endpoints in the app.
   - The one exception is dev-only: `tools/record_matches.py` downloads Riot match data for my own recorded matches as a test answer key (on by default there). The shipped app never does this.
2. **Nothing is shown, spoken, or notified during a live match.** All feedback is post-match.
   - No toasts, sounds, overlays, pop-up windows or console output during a match. Log to files.
3. **Capture/analysis runs at below-normal priority with limited threads; API calls, speech, and clip export wait until the match ends.**
   - Processes and subprocesses get their priority and thread caps from `core/priority.py`.
   - Anything that calls an API, speaks, or exports calls `gate.require_post_match()` first.
4. **API keys come from the environment only:** `OPENAI_API_KEY` and `ANTHROPIC_API_KEY`.
   - Use whichever is set. If both are set, `[coach] provider` picks (default `openai`).
   - Never hardcode, write, or log either key: not in config files, `.env`, fixtures, exception messages or logs.
   - No Credential Manager.
   - Both providers sit behind one coach interface. Every token-saving feature must work on both: text timeline first, a `get_frames` tool, structured JSON output, prompt caching, image masking, and per-call token/cost logging.
   - Use each provider's own current docs for caching rules, image token costs and prices. Never assume they match.
5. **Every API call logs input / cache-read / cache-write / output tokens and estimated cost**, on both providers.
6. **Offline-testable: every vision/event function must run on saved frames without the game open.**
   - Readers take frames as input and never grab the screen.
   - `pytest` must pass with no game, GPU, network, API key or microphone.
7. **The end product is ONE Windows .exe** (PyInstaller `--onefile`). No OBS or any other software the user must install; ffmpeg is bundled.
8. **All app data lives in `%LOCALAPPDATA%\ValCoach`.**

## Working rules

- Good enough moves on. When a phase works end to end and is efficient enough, record remaining misses and optimizations in MIGRATION.md's Backlog and continue; we optimize after the full pipeline works. Stop only for real blockers or decisions only I can make.
- Ask before deleting any file, module, recording or data folder, at every phase. `docs/MIGRATION.md` marks each planned deletion.
- Committed test fixtures must not show other players' names; mask them with `tools/mask_fixtures.py`.
- Images may only be committed under `tests/fixtures/masked/`. `tools/privacy_check.py` (pytest + the pre-commit hook from `tools/install_hooks.py`) must pass before every commit. Never bypass it.
- No game settings may ever be required; detect the layout and minimap mode instead (`docs/SETTINGS.md`).
- HUD reads always use native-resolution crops, never a downscaled or compressed recording.
- Live work stays minimal: kills, deaths and round boundaries, plus protecting segments. Everything else runs after the match.
- Matches recorded after Phase 0 are a held-out test set: never build templates or thresholds from them.
- Keep command output small:
  - `pytest -q --tb=short`
  - `ffmpeg -hide_banner -loglevel error`
  - Never print whole logs or JSON files; use `grep`/`tail`.
- Never add `Co-Authored-By`, "Generated with Claude Code", or `Claude-Session` lines to commit messages or PRs. Commits are authored by the user only.
- Tests: `.venv\Scripts\python -m pytest -q --tb=short`

## API budget (every phase)

I have $5 of OpenAI credit and it has to last until release.

- Live API calls are allowed without asking, within budget.
- Keep a running spend ledger of every live call (date, phase, model, tokens, cost) in `data/api_spend.csv` (gitignored). Check it before any live call: `.venv\Scripts\python tools\api_ledger.py`. `tools/live_phase1.py` and `tools/api_ledger.py` do the check and the bookkeeping.
- Total development spend cap: **$3.00**. The remaining $2.00 is reserved for the final release test in Phase 8. Per-phase cap: **$0.50**. If a phase would go over its cap, or the total would pass $3.00, stop and ask me.
- Use the cheapest suitable model for development tests. Use the full coaching model only when we're judging coaching quality.
- Record each live response once as a fixture (`tests/fixtures/live/`) and replay it in later test runs, so the same test never pays twice. Normal pytest runs use fakes or recorded fixtures and never hit the network (`tests/conftest.py` blocks sockets).
- Use the smallest inputs that still prove the point (short text, one small downscaled image).

## Study guide

Update `guide/` only once, at the end of each phase, and only the sections that changed. Never use it as a design reference; `docs/ARCHITECTURE.md` and `docs/MIGRATION.md` are the source of truth.
