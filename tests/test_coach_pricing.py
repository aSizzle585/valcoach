"""Usage normalization and cost math, with each provider's own field semantics.

OpenAI's input_tokens INCLUDES cached and written tokens; Anthropic's EXCLUDES them. v0.1 billed
cached tokens at the full input price. Real SDK usage types are used so field names are checked.
"""

import pytest
from anthropic.types import Usage as AnthropicUsage
from openai.types.responses import ResponseUsage

from valcoach.coach.pricing import PRICES, Usage, cost_usd, price_for, usage_anthropic, usage_openai


def openai_usage(inp, cached=0, w30=0, w12=0, out=0, reasoning=0):
    return ResponseUsage.model_validate({
        "input_tokens": inp, "output_tokens": out, "total_tokens": inp + out,
        "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": w30 + w12,
                                 "cache_write_tokens_details": {"ttl_30m_tokens": w30, "ttl_12h_tokens": w12}},
        "output_tokens_details": {"reasoning_tokens": reasoning},
    })


def test_openai_input_includes_cache_so_it_is_subtracted():
    u = usage_openai(openai_usage(10_000, cached=6_000, w30=1_000, w12=500, out=300, reasoning=200))
    assert u == Usage(input_tokens=2_500, cache_read_tokens=6_000, cache_write_short_tokens=1_000,
                      cache_write_long_tokens=500, output_tokens=300, reasoning_tokens=200)
    assert u.total_input == 10_000


def test_anthropic_input_excludes_cache_so_nothing_is_subtracted():
    raw = AnthropicUsage.model_validate({
        "input_tokens": 2_500, "output_tokens": 300, "cache_read_input_tokens": 6_000,
        "cache_creation_input_tokens": 1_500,
        "cache_creation": {"ephemeral_5m_input_tokens": 1_000, "ephemeral_1h_input_tokens": 500},
    })
    u = usage_anthropic(raw)
    assert u == Usage(input_tokens=2_500, cache_read_tokens=6_000, cache_write_short_tokens=1_000,
                      cache_write_long_tokens=500, output_tokens=300)
    assert u.total_input == 10_000


def test_same_traffic_costs_the_same_on_equal_prices():
    # sol and sonnet-5-5 share list prices except write-long; use no long writes.
    o = usage_openai(openai_usage(10_000, cached=6_000, w30=1_000, out=300))
    a = usage_anthropic(AnthropicUsage.model_validate({
        "input_tokens": 3_000, "output_tokens": 300, "cache_read_input_tokens": 6_000, "cache_creation_input_tokens": 1_000,
        "cache_creation": {"ephemeral_5m_input_tokens": 1_000, "ephemeral_1h_input_tokens": 0}}))
    assert o == a
    assert cost_usd(o, "gpt-6.2-sol") == pytest.approx(cost_usd(a, "claude-sonnet-5-5"))


def test_cost_math_by_hand():
    # sol: 2.00 in, 0.10 read, 2.50 write-30m, 5.00 write-12h, 10.00 out (per million)
    u = Usage(input_tokens=2_500, cache_read_tokens=6_000, cache_write_short_tokens=1_000,
              cache_write_long_tokens=500, output_tokens=300)
    expect = (2_500 * 2.0 + 6_000 * 0.10 + 1_000 * 2.5 + 500 * 5.0 + 300 * 10.0) / 1e6
    assert cost_usd(u, "gpt-6.2-sol") == pytest.approx(expect)


def test_v0_1_overbilled_cached_tokens():
    u = usage_openai(openai_usage(10_000, cached=9_000, out=0))
    v01 = 10_000 * 2.0 / 1e6
    right = cost_usd(u, "gpt-6.2-sol")
    assert right == pytest.approx((1_000 * 2.0 + 9_000 * 0.10) / 1e6)
    assert right < v01 / 3


def test_reasoning_tokens_are_not_billed_twice():
    base = usage_openai(openai_usage(1_000, out=500, reasoning=0))
    with_reasoning = usage_openai(openai_usage(1_000, out=500, reasoning=400))
    assert cost_usd(base, "gpt-6.2-sol") == cost_usd(with_reasoning, "gpt-6.2-sol")


def test_missing_details_are_tolerated():
    class U:  # a usage object with only the basic fields
        input_tokens, output_tokens = 1234, 567

    assert usage_openai(U()) == Usage(input_tokens=1234, output_tokens=567)
    assert usage_openai(None) == Usage() == usage_anthropic(None)


def test_write_total_without_ttl_split_counts_as_short():
    raw = {"input_tokens": 100, "output_tokens": 1, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 40}}
    assert usage_openai(raw) == Usage(input_tokens=60, cache_write_short_tokens=40, output_tokens=1)


def test_unverified_cache_prices_fall_back_to_the_input_price():
    assert not PRICES["gpt-6.1-terra"].exact and PRICES["gpt-6.2-sol"].exact
    u = Usage(cache_read_tokens=1_000_000)
    assert cost_usd(u, "gpt-6.1-terra") == pytest.approx(1.00)  # an upper bound, never an undercount
    assert cost_usd(u, "gpt-6-luna") == pytest.approx(0.01)


def test_unknown_model_has_no_price_and_snapshots_match_their_family():
    assert cost_usd(Usage(input_tokens=1), "mystery") is None
    assert price_for("gpt-6.2-sol-2026-11-01") is PRICES["gpt-6.2-sol"]
    assert price_for("gpt-6.2-astra") is PRICES["gpt-6.2-astra"]
