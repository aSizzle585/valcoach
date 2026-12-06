# Changelog

What changed in ValCoach at each milestone, why, and the numbers behind each decision. Newest first.
The detailed plan and measurements are in [docs/MIGRATION.md](docs/MIGRATION.md).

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
