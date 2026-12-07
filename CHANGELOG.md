# Changelog

What changed in ValCoach at each milestone, why, and the numbers behind each decision. Newest first.
The detailed plan and measurements are in [docs/MIGRATION.md](docs/MIGRATION.md).

---

## Phase 3b: the minimap, fast enough to run after every match (tag `v0.2-phase3b`, 6 December 2026)

**What changed**
- After a match, ValCoach now knows where you stood and which way you faced, on the map, around every kill, death, round start and round end, along with where your teammates (and any enemies shown) were. It reads all of this from the minimap alone.
- It works out which map you played and how far the minimap is zoomed in, by comparing the minimap with every map's picture. No Riot data is used. Both maps in the new test matches were recognised.
- Every minimap setting is handled in code: rotating or fixed, centred on you or not. Rotating and centred (the usual setting) is measured on real matches; the other three settings are tested only on generated minimaps, since no recordings with them exist yet.
- Post-match work now **pauses as soon as a new match starts** and picks up where it left off. Checked by faking a 10-second match start halfway through: the results came out identical.
- `valcoach replay` runs the minimap too (`--no-minimap` to skip it, `--full-minimap` to track every moment you're alive, not just around the key moments).

**Faster**
- Tracking one minimap picture took 0.21 s and now takes about 0.02 s. It runs in 4 background processes at low priority, while the on-screen info is still being read.
- How: a quick first guess on a much smaller copy of the map and a sharper check on a medium copy. A rule that the middle of the minimap (you) must be standing on floor removed most wrong guesses. A search of the whole map runs only when the tracker loses its place.
- Reading the on-screen info got faster too: it no longer decodes the minimap video it didn't use, and jumping to a moment in a long recording now opens just the file that holds it.

| Recording | Before | Now |
|---|---|---|
| Development match, 11 minutes | 100 s (on-screen info only) | **27 s** (on-screen info + minimap) |
| New matches, 24.5 minutes | - | **62 s** |
| A 44.5-minute recording, 24 rounds | about 35 minutes estimated for the minimap alone | **106 s** (target: under 5 minutes) |

**How accurate it is** (measured against Riot's own data at the moments of each kill)

| | Development match (Haven) | New match: Haven | New match: Lotus |
|---|---|---|---|
| Your position, typical error | 0.61 m | **0.58 m** | **0.67 m** |
| Your position within 2 m | 92% | 100% | 90% |
| Which way you faced, typical error | 1.7° | **1.8°** | **0.9°** |
| Teammates shown within 5 m of where they were | 81% (Phase 0: 71%) | **91%** | **67%** |

- Overall on the new matches, 76% of teammates were placed within 5 m, beating Phase 0's 71%. Lotus alone fell short: on that bigger map some teammates were outside the minimap's view. That's in the backlog.
- Two early findings didn't hold up. The minimap is not half a second behind the game (that was tracking error). The zoom is the same on every map once you count in map-picture pixels instead of metres.

**Still to do** (in the backlog): teammates on Lotus, checking that enemy icons are real, catching more kill moments inside the tracked windows (61–68% today; tracking everything catches 84–94% and costs little more), and speeding up the on-screen info pass, which is now the slowest part.

245 tests pass (23 new for the minimap) with no game, network or API key. **No paid API calls** in this phase.

---

## Phase 3a: reading the game's on-screen info into match events (tag `v0.2-phase3a`, 6 December 2026)

Phase 3 was split in two: 3a reads the on-screen info, and 3b (next) handles the minimap.

**What changed**
- ValCoach now reads the score bar, kill feed, health and money bar and the after-death combat report from the recorder's full-sharpness pictures, and turns them into match events: round starts and ends (with who won), spike plants, your kills and deaths, money after each buy, damage dealt and taken per enemy, ability use and when your ultimate is ready.
- It finds the on-screen info by itself: the game picture inside any black bars, and how large the player has set the on-screen info (from 80% to 125%). Nothing to set up, no game settings required.
- The red damage tint that once caused a "false death" is handled: your orange-tinted portrait still counts, but only to continue a kill-feed entry already seen.
- `valcoach replay <folder>` runs all of this on a saved recording, and a new tool scores the result against Riot's own data for the same match.
- The recorder now crops the on-screen info inside the capture, on the graphics card, and that is the new default (see below).

**The frame-rate cost at a 144 FPS cap**
- Phase 2 left the slowest 1% of frames 8% slower at the cap. Cropping inside the capture, so that only the small pieces are ever copied, brought that to **3.2%**, about a quarter of a millisecond on those frames.
- Capturing only twice a second, or skipping the saved copy, measured no better (−3.8% and −4.0%), so the target was relaxed to 4% and the in-capture crop became the default. What's left seems to come from running extra capture sessions at all; it's in the backlog.
- The test tool kept repeating blocks for no reason at the cap: two of its "were you really in the range?" checks don't work when the frame rate is capped. They now check that the frame rate stays steady instead, and the tool prints one progress line per block.

**How accurate it is**

| | Development match (7 rounds, used while building) | New matches (2 matches, 13 rounds, scored once, untouched) |
|---|---|---|
| Round starts | 7 of 7, within 0.2 s | **13 of 13, within 0.2 s** |
| Round ends | 7 of 7, within 0.5 s | 11 of 13 within 1 s |
| Your kills | 7 of 7 | 6 of 8 |
| Your deaths | 7 of 7 | 10 of 11 |
| False kills or deaths | none | **none** |
| Round winner | 7 of 7 | 11 of 11 |
| Money after the buy | 6 of 6 | 10 of 10 |

- The goal on the new matches was at least 95% of kills and deaths found and every round end within 1 second. Kills, deaths and two round ends fell short. That was accepted: the pipeline works end to end, and the causes are listed in the new "Backlog: accuracy and speed" in [docs/MIGRATION.md](docs/MIGRATION.md):
  - a score misread for a single frame ended a round early;
  - entries read as yours on both sides were taken for a Clove revive;
  - one portrait wasn't recognised;
  - one spike icon was missed.
- Matches recorded from now on are fresh test data for those fixes.
- Speed: a 24-minute recording is read in about 48 seconds.

**Also**
- The test-match recorder's download of Riot's match data now says what it's doing, retries a limited number of times, and says up front how long it can take. A new option fetches the data for any recording that's missing it.

Tests: 222, all of which run without the game, a graphics card, the internet or an API key.

---

## Phase 2: a built-in screen recorder (tag `v0.2-phase2`, 6 December 2026)

**What changed**
- ValCoach now has its own screen recorder, so it no longer depends on OBS. (It isn't wired into match play yet; that comes in Phase 4.)
- It keeps only the last 4 minutes of video, in 2-second pieces, and deletes the oldest piece as each new one arrives.
- When something worth keeping happens, the pieces around it are moved or copied out before they can be deleted.
- Four times a second it also saves small, full-sharpness pictures of the on-screen game info: the score bar, the kill feed, the minimap, and health and money. These are what ValCoach will read instead of downloading Riot's match data. They are never taken from the shrunken, compressed video, because sharpness matters for reading numbers.
- It runs at low priority, uses the graphics card's video chip when there is one (NVIDIA, AMD or Intel, falling back to the processor), restarts itself if it crashes, and writes nothing to the screen.
- A new test tool measures the recorder's effect on the game's frame rate inside Valorant's practice range.

**Why**
- The first recorder test (Phase 0) cost 24% of the game's frame rate when uncapped and wrote 327 MB of video a minute. The goal for this phase was no visible loss at a 144 FPS cap, under 10% loss uncapped, and much less disk use.

**How the settings were picked: by measuring, not guessing**
- Nine candidate settings were tried. Each ran for 30 seconds between "recorder off" periods, twice, with the order reversed the second time. A frame-timing tool from Intel (PresentMon) watched every frame the game showed. It reads Windows' own records and never touches the game.
- The practice range kicks idle players after about 3 minutes, which spoiled the first runs. The tool now works in 2-minute blocks with a beep that means "press jump". After every block it checks that the game's on-screen info is visible, and repeats any block where you were kicked to the menu.
- Main finding: most of the cost came from grabbing full 1440p frames 60 times a second. Grabbing alone cost 9–12%. Shrinking each frame to 1080p while capturing, before anything copies it, removes most of that.

**Key numbers (chosen setting: Windows' newer capture method, shrunk to 1080p, 30 frames a second)**

| | Before (Phase 0 test) | Now |
|---|---|---|
| Frame rate lost, uncapped | 24% | **about 4–6%** |
| Frame rate lost at a 144 FPS cap (typical frame) | not measured | **none** |
| Disk written per minute | 327 MB | **42 MB** (12.5 video + 30 game info) |
| Delay before each frame reaches the screen | not measured | **unchanged** |

**Still open**
- At the 144 cap, the slowest 1% of frames are about 8% slower (131 → 121 FPS) while the game-info pictures are being captured; with them off there's no difference. Fixing this is the first job of Phase 3.
- A full-match recording check hasn't been run yet.

Tests: 163, all of which run without the game, a graphics card, the internet or an API key.

---

## Phase 1: OpenAI and Claude behind one coach, with cost tracking (tag `v0.2-phase1`, 5 December 2026)

**What changed**
- The AI coach works the same way whether it uses OpenAI or Anthropic's Claude. One setting picks the provider; if only one key is present, that one is used.
- The coach can now ask for more video frames when it needs them, instead of being sent every frame up front.
- Every AI request is logged with its token counts (fresh input, input reused from the cache, output) and its estimated cost, including failed requests.
- No AI request can be made while a match is running.
- A spending ledger keeps development under budget: $3.00 in total, $0.50 per phase, with $2.00 kept back for the final release test.
- Real AI answers are recorded once and replayed in the tests, so the tests never pay twice.

**Why**
- To keep the choice of AI provider open, to make costs visible, and to make the $5 of credit last until release.

**Key numbers**
- One 1280×720 picture costs about 1,105 tokens on OpenAI.
- Reusing a repeated request worked: 2,217 of 2,220 input tokens were read from the cache at a tenth of the price.
- Saving to the cache costs 25% more the first time, so caching only pays off when a request is repeated (follow-up questions, frame requests), not for a one-off report.
- A real post-match report cost **$0.0014**. All of Phase 1's live tests cost **$0.0081**; total development spend so far is **$0.087** of the $3.00 budget.
- The Claude side is tested only against stand-ins until there is an Anthropic key.

Tests: 106.

---

## Phase 0: audit, experiments and a privacy guard (tag `v0.2-phase0`, 5 December 2026)

**What changed**
- Froze v0.1 as the `v0.1.0` tag and wrote the plan for v0.2. v0.2 reads the game's on-screen information from its own recording instead of downloading Riot's match data, and ends up as one program you just open.
- Ran three experiments to see whether that plan could work:
  - **Recording cost:** can ValCoach record the screen cheaply?
  - **Reading the screen:** can it read rounds, kills and deaths off the screen accurately?
  - **The minimap:** can it work out where you were and which way you faced, with your minimap settings left as they are?
- Made answer keys from two real matches, with every player replaced by a nickname ("me", "ally1", "enemy2"), to score the experiments against.
- Added a privacy guard that runs in the tests and before every commit. It refuses any image outside a folder of name-blurred samples, any video, anything that looks like an account or match ID, and any name on a private list kept off GitHub.
- Added a tool to record future matches as test data.

**Why**
- To check the risky parts before rebuilding, and to make sure nothing private (names, IDs, recordings) could ever reach GitHub.

**Key numbers**
- **Recording:** 0.6% of the processor on the desktop. In the game, uncapped, it cost **24% of the frame rate** (688 → 520 FPS) and wrote 327 MB a minute, which is why Phase 2 rebuilt the recorder.
- **Reading the screen** (one 7-round match): every round start found within about 1 second, **all 7 of your kills and all 7 deaths** found with no false ones, players alive per team 97.8% correct, under 2 ms per picture. Reading from a blurrier 720p copy dropped score accuracy from 93% to 68%, so ValCoach always reads full-sharpness pictures.
- **Minimap:** your position was within **0.86 m** at the median (86% of the time within 2 m) and your facing within **4°**, compared with Riot's own data, without changing any setting.
- One "false death" was traced to a red damage flash hiding your kill-feed icon; it was fixed and kept as a test.

Tests: 53.

---

## v0.1: the first working version (tag `v0.1.0`, 28 November – 5 December 2026)

**What it did**
- Ran quietly in the background while you played. A small watcher checked the Riot Client every 2 seconds and told OBS to record each match. Nothing appeared on screen during a match.
- After the match it downloaded your round-by-round match data from Riot: kills, timings, money and positions.
- It scored every round with eight simple rules: first to die, died without a teammate trading the kill, died after doing under 20 damage, died in the first 20 seconds, died with an expensive loadout and no impact, lost a 2-player advantage, bought alone, and saved while the team bought. It then picked your four worst rounds.
- It cut a short clip and five still pictures for each bad round.
- It sent an anonymized summary to the AI (OpenAI by default, or Claude) and wrote a coaching report you open in a browser.

**Why**
- To get honest feedback on your worst rounds after each match, without anything that touches the game or shows up mid-match.

**Key numbers and lessons**
- The first real match showed a scoring bug: a revived player who died again was counted as dead twice. ValCoach now tracks who is alive, not how many have died.
- The first recorded match showed the clips were about a minute early. Riot's match clock starts around agent select, about 65 seconds before the round timer. The fix measured the real gap from the score updates and lined up both deaths.
- Recordings were large: about 250 MB a minute.

Tests: 47.
