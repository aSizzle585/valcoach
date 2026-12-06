"""Phase 1 live API checks (dev-only, costs real money). Run by hand, never from pytest.

    python tools/live_phase1.py                      # OpenAI, cheapest model, every experiment not yet recorded
    python tools/live_phase1.py --provider anthropic # needs ANTHROPIC_API_KEY
    python tools/live_phase1.py --only image_tokens --force

Rules it enforces (CLAUDE.md "API budget"): checks data/api_spend.csv before each experiment and
after each call (stops at the $0.50 phase cap / $3.00 total), logs every call to the ledger, uses the
cheapest suitable model, tiny inputs (text + two 640x360 frames), and records each response once as a
fixture in tests/fixtures/live/ so the same experiment never runs twice (--force overrides).

Experiments
  image_tokens     image tokens for a 1280x720 frame, from the free token-count endpoints (full coaching models)
  strict_plus_tool strict structured output + the get_frames tool in ONE request, with a tool round trip
  tool_reasoning   the same at effort "high", so reasoning items precede the tool call and must be replayed
  cache_repeat     the same request twice: the second must show cache reads
  cache_long       cache_ttl = "long" (OpenAI prompt_cache_options ttl 12h / Anthropic 1h breakpoint) is accepted
  v01_postgame     a real v0.1 match packet (data/matches) through CoachClient, twice, logged to api_calls
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]

import api_ledger as ledger  # noqa: E402
import live_fixtures as fx  # noqa: E402

from valcoach.coach import keys  # noqa: E402
from valcoach.coach.calllog import ApiCallLog, CallRecord  # noqa: E402
from valcoach.coach.client import CoachClient, CoachError, estimate_cost  # noqa: E402
from valcoach.coach.packet import FrameRef, RoundMedia  # noqa: E402
from valcoach.coach.prompts import REPORT_SCHEMA, build_system  # noqa: E402
from valcoach.coach.providers import make_provider  # noqa: E402
from valcoach.coach.types import Msg, Request  # noqa: E402
from valcoach.config import CoachConfig, load_config  # noqa: E402

PHASE = "1"
DEV_MODEL = {"openai": "gpt-6-luna", "anthropic": "claude-haiku-5-5"}
FULL_MODELS = {"openai": ["gpt-6.2-sol", "gpt-6-luna"], "anthropic": ["claude-opus-5-5"]}
MATCH = next((ROOT / "data" / "matches").glob("3bb4bdbb*"), ROOT / "data" / "matches" / "missing")  # the v0.1 Haven match
DB_PATH = ROOT / "data" / "valcoach.db"
JSONL_PATH = ROOT / "data" / "logs" / "api_calls.jsonl"


class LedgerLog(ApiCallLog):
    """The normal api_calls log, plus one ledger row per call and a hard stop at the caps."""

    experiment = ""

    def record(self, rec: CallRecord) -> None:
        super().record(rec)
        u = rec.usage
        ledger.add(PHASE, rec.provider, rec.model, rec.cost_usd or 0.0, f"{self.experiment}: {rec.purpose} {rec.status}",
                   input_tokens=u.total_input, cached_tokens=u.cache_read_tokens,
                   cache_write_tokens=u.cache_write_short_tokens + u.cache_write_long_tokens, output_tokens=u.output_tokens)
        ledger.check(PHASE, 0.0)  # raises LedgerLimit if this call took us past a cap


class Recorder:
    """Wraps an SDK client to keep every raw response (for the fixture)."""

    def __init__(self, provider):
        self.provider, self.raw = provider, []
        c = provider.client
        if provider.name == "openai":
            inner = c.responses
            outer = self

            class R:
                def __getattr__(s, n):
                    return getattr(inner, n)

                def create(s, **kw):
                    r = inner.create(**kw)
                    outer.raw.append(fx.dump_openai(r))
                    return r

            c.responses = R()
        else:
            inner = c.beta.messages
            outer = self

            class S:
                def __getattr__(s, n):
                    return getattr(inner, n)

                def stream(s, **kw):
                    ctx = inner.stream(**kw)

                    class W:
                        def __enter__(w):
                            w.s = ctx.__enter__()
                            return w

                        def __exit__(w, *a):
                            return ctx.__exit__(*a)

                        def get_final_message(w):
                            m = w.s.get_final_message()
                            outer.raw.append(fx.dump_anthropic(m))
                            return m

                    return W()

            class B:
                messages = S()

            c.beta = B()


def tiny_media(tmp: Path) -> tuple[dict, dict[int, RoundMedia]]:
    """The real v0.1 packet, with each flagged round's two nearest-death keyframes shrunk to 640x360."""
    packet = json.loads((MATCH / "packet.json").read_text(encoding="utf-8"))
    media_json = json.loads((MATCH / "media.json").read_text(encoding="utf-8"))
    media: dict[int, RoundMedia] = {}
    for idx, m in media_json.items():
        frames = []
        for f in m["frames"]:
            if f["offset_s"] in (-2.0, 0.0):
                out = tmp / f"r{idx}_{f['offset_s']:+g}.jpg"
                with Image.open(MATCH / f["path"]) as im:
                    im.convert("RGB").resize((640, 360)).save(out, quality=70)
                frames.append(FrameRef(out, f["offset_s"]))
        media[int(idx)] = RoundMedia(frames=frames)
    # one flagged round is enough to prove the point
    keep = sorted(media)[0]
    packet["flagged_rounds"] = [fr for fr in packet["flagged_rounds"] if fr["round"] - 1 == keep]
    return packet, {keep: media[keep]}


def make_client(provider: str, tmp: Path, effort: str = "low", **cfg_kw):
    cfg = CoachConfig(provider=provider, model=DEV_MODEL[provider], effort=effort, max_tokens=8000, **cfg_kw)
    log = LedgerLog(DB_PATH, JSONL_PATH)
    client = CoachClient(cfg, log)
    rec = Recorder(client.provider())
    return client, log, rec


def budget(est: float, what: str) -> None:
    ledger.check(PHASE, est)
    print(f"  [{what}] est ${est:.4f}; spent so far: phase ${ledger.phase_total(PHASE):.4f}, dev total ${ledger.dev_total():.4f}")


def exp_image_tokens(provider: str) -> None:
    with tempfile.TemporaryDirectory() as t:
        img = Path(t) / "noise.jpg"  # content doesn't matter for patch/tile token math; only the dimensions
        Image.fromarray(np.random.default_rng(0).integers(0, 255, (720, 1280, 3), dtype=np.uint8)).save(img, quality=80)
        creds, out = keys.resolve(provider), {}
        prov = make_provider(creds)
        for model in FULL_MODELS[provider]:
            def count(parts):
                return prov.count_tokens(Request(system="Count.", messages=[Msg("user", parts=parts)], schema=REPORT_SCHEMA,
                                                 schema_name="coach_report", model=model, effort="low"))
            base, with_img = count([("text", "Describe.")]), count([("text", "Describe."), ("image", img)])
            out[model] = {"text_only": base, "with_1280x720_frame": with_img, "image_tokens": with_img - base}
            ledger.add(PHASE, provider, model, 0.0, "image_tokens: free count endpoint x2")
            print(f"  {model}: 1280x720 frame = {with_img - base} tokens")
        fx.save("image_tokens", provider, ",".join(FULL_MODELS[provider]), "free token-count endpoint, noise 1280x720 JPEG", [], {"counts": out})


def exp_strict_plus_tool(provider: str) -> None:
    with tempfile.TemporaryDirectory() as t:
        packet, media = tiny_media(Path(t))
        client, log, rec = make_client(provider, Path(t), frames_mode="tool")
        log.experiment = "strict_plus_tool"
        budget(3 * estimate_cost(5_000, client.model, 6_000), "strict+tool")
        res = client.report(packet, media, None)
        print(f"  accepted in one request; model made {res.calls - 1} get_frames round trip(s); "
              f"{res.usage.total_input} in / {res.usage.output_tokens} out, ${res.cost_usd:.4f}")
        fx.save("strict_plus_tool", provider, client.model, f"get_frames round trips: {res.calls - 1}", rec.raw,
                {"tool_round_trips": res.calls - 1})


def exp_tool_reasoning(provider: str) -> None:
    """Same as strict_plus_tool at the real coaching effort: a reasoning item may precede the tool call,
    and it has to be replayed (OpenAI store=False: encrypted content; Anthropic: thinking blocks)."""
    with tempfile.TemporaryDirectory() as t:
        packet, media = tiny_media(Path(t))
        client, log, rec = make_client(provider, Path(t), effort="high", frames_mode="tool")
        log.experiment = "tool_reasoning"
        budget(3 * estimate_cost(5_000, client.model, 8_000), "tool+high effort")
        res = client.report(packet, media, None)
        first_types = [i.get("type") for i in (rec.raw[0].get("output") or rec.raw[0].get("content") or [])]
        print(f"  {res.calls - 1} round trip(s); first turn items: {first_types}; ${res.cost_usd:.4f}")
        fx.save("tool_reasoning", provider, client.model, f"first turn items: {first_types}", rec.raw,
                {"tool_round_trips": res.calls - 1, "first_turn_items": first_types})


def exp_cache_repeat(provider: str) -> None:
    with tempfile.TemporaryDirectory() as t:
        packet, media = tiny_media(Path(t))
        client, log, rec = make_client(provider, Path(t), send_frames=False)
        log.experiment = "cache_repeat"
        budget(2 * estimate_cost(5_000, client.model, 6_000), "cache x2")
        a = client.report(packet, media, None)
        b = client.report(packet, media, None)
        print(f"  call 1: cache read {a.usage.cache_read_tokens}, written {a.usage.cache_write_short_tokens + a.usage.cache_write_long_tokens}"
              f"; call 2: cache read {b.usage.cache_read_tokens} of {b.usage.total_input}")
        fx.save("cache_repeat", provider, client.model, f"second call cache_read={b.usage.cache_read_tokens}", rec.raw)


def exp_cache_long(provider: str) -> None:
    with tempfile.TemporaryDirectory() as t:
        packet, media = tiny_media(Path(t))
        client, log, rec = make_client(provider, Path(t), send_frames=False, cache_ttl="long")
        log.experiment = "cache_long"
        budget(estimate_cost(5_000, client.model, 6_000), "long TTL")
        r = client.report(packet, media, None)
        u = r.usage
        print(f"  accepted; written short {u.cache_write_short_tokens}, long {u.cache_write_long_tokens}, read {u.cache_read_tokens}")
        fx.save("cache_long", provider, client.model, f"long-TTL writes: {u.cache_write_long_tokens}", rec.raw)


def exp_v01_postgame(provider: str) -> None:
    with tempfile.TemporaryDirectory() as t:
        packet, media = tiny_media(Path(t))
        client, log, rec = make_client(provider, Path(t))
        log.experiment = "v01_postgame"
        budget(2 * estimate_cost(6_000, client.model, 6_000), "v0.1 packet x2")
        for i in (1, 2):
            r = client.report(packet, media, None, match_id="3bb4bdbb")
            print(f"  run {i}: {r.usage.total_input} in ({r.usage.cache_read_tokens} cached) / {r.usage.output_tokens} out, ${r.cost_usd:.4f}")
        fx.save("v01_postgame", provider, client.model, "real v0.1 packet, 1 round, 2 frames at 640x360, run twice", rec.raw)


EXPERIMENTS = {"image_tokens": exp_image_tokens, "strict_plus_tool": exp_strict_plus_tool, "tool_reasoning": exp_tool_reasoning,
               "cache_repeat": exp_cache_repeat, "cache_long": exp_cache_long, "v01_postgame": exp_v01_postgame}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=["openai", "anthropic"], default="openai")
    ap.add_argument("--only", choices=list(EXPERIMENTS))
    ap.add_argument("--force", action="store_true", help="re-run experiments that already have a recorded fixture")
    a = ap.parse_args()
    print(ledger.summary())
    try:
        keys.resolve(a.provider)
        if keys.resolve(a.provider).provider != a.provider:
            raise CoachError(f"No {keys.ENV_VARS[a.provider]} set.")
    except CoachError as e:
        print(f"Can't run live checks: {e}")
        return 2
    for name, fn in EXPERIMENTS.items():
        if a.only and a.only != name:
            continue
        if fx.exists(name, a.provider) and not a.force:
            print(f"{name}: already recorded, skipping (replayed by tests)")
            continue
        print(f"{name}:")
        try:
            fn(a.provider)
        except ledger.LedgerLimit as e:
            print(f"STOP (budget): {e}\nAsk before spending more.")
            return 3
        except CoachError as e:
            print(f"  failed: {e}")
            return 1
        except Exception as e:  # SDK auth/network errors raised outside CoachClient (the free count endpoints)
            from valcoach.core.logs import redact

            ledger.add(PHASE, a.provider, "-", 0.0, f"{name}: {type(e).__name__} (no charge)")
            print(f"  failed before any charge: {type(e).__name__}: {redact(str(e))[:200]}")
            return 1
    print(ledger.summary())
    return 0


if __name__ == "__main__":
    sys.exit(main())
