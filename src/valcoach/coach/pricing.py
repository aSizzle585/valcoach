"""Prices, usage normalization and cost math for both providers.

The two providers report input differently, and v0.1 got this wrong:
- OpenAI:    `input_tokens` INCLUDES cached and cache-written tokens.
- Anthropic: `input_tokens` EXCLUDES them (cache reads and writes are separate fields).
Both are normalized to `Usage`, where `input_tokens` is the uncached remainder, so
cost = uncached*in + read*cached + write_short*w_short + write_long*w_long + output*out.
Reasoning/thinking tokens are already part of output on both providers and billed as output.

Prices: USD per million tokens, Standard tier, prompts under 272K tokens. OpenAI figures from
developers.openai.com model pages, Anthropic's from its API reference, both read 2026-12-05.
Recheck on each release (provider drift, ARCHITECTURE §10).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float | None = None  # None = not verified; the estimate then uses `input` (an upper bound)
    write_short: float | None = None  # OpenAI 30m / Anthropic 5m
    write_long: float | None = None  # OpenAI 12h / Anthropic 1h

    @property
    def exact(self) -> bool:
        return None not in (self.cache_read, self.write_short, self.write_long)


PRICES: dict[str, Price] = {
    "gpt-6.2-astra": Price(8.00, 40.00, 0.40, 10.00, 20.00),
    "gpt-6.2-sol": Price(2.00, 10.00, 0.10, 2.50, 5.00),
    # luna's page lists one cache-write price ($0.125) and no retention; used for both TTLs.
    "gpt-6-luna": Price(0.10, 0.50, 0.01, 0.125, 0.125),
    "gpt-6.1-terra": Price(1.00, 5.00),
    "claude-opus-5-5": Price(4.00, 20.00, 0.20, 5.00, 8.00),
    "claude-sonnet-5-5": Price(2.00, 10.00, 0.10, 2.50, 4.00),
    "claude-haiku-5-5": Price(0.10, 0.50),
}


def price_for(model: str) -> Price | None:
    """Exact match, else the longest listed name that prefixes a dated snapshot id."""
    if model in PRICES:
        return PRICES[model]
    best = max((k for k in PRICES if model.startswith(k + "-")), key=len, default=None)
    return PRICES[best] if best else None


@dataclass
class Usage:
    """Normalized token counts for one call. `input_tokens` is the uncached remainder."""

    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_short_tokens: int = 0
    cache_write_long_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0  # informational: already inside output_tokens

    @property
    def total_input(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_short_tokens + self.cache_write_long_tokens

    def as_dict(self) -> dict:
        return asdict(self)


def _int(obj, name: str) -> int:
    v = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
    return int(v) if isinstance(v, (int, float)) else 0


def _get(obj, name: str):
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def usage_openai(u) -> Usage:
    """OpenAI Responses usage: input_tokens includes cached + written; subtract them."""
    if u is None:
        return Usage()
    d = _get(u, "input_tokens_details")
    cached, written = _int(d, "cached_tokens"), _int(d, "cache_write_tokens")
    det = _get(d, "cache_write_tokens_details")
    long_ = _int(det, "ttl_12h_tokens")
    short = _int(det, "ttl_30m_tokens") if det is not None else written - long_
    if det is not None and short + long_ != written:  # trust the total; the split is only for pricing
        short = written - long_
    inp = _int(u, "input_tokens")
    return Usage(
        input_tokens=max(inp - cached - written, 0),
        cache_read_tokens=cached,
        cache_write_short_tokens=short,
        cache_write_long_tokens=long_,
        output_tokens=_int(u, "output_tokens"),
        reasoning_tokens=_int(_get(u, "output_tokens_details"), "reasoning_tokens"),
    )


def usage_anthropic(u) -> Usage:
    """Anthropic usage: input_tokens already excludes cache reads and writes."""
    if u is None:
        return Usage()
    written = _int(u, "cache_creation_input_tokens")
    cc = _get(u, "cache_creation")
    long_ = _int(cc, "ephemeral_1h_input_tokens")
    short = _int(cc, "ephemeral_5m_input_tokens") if cc is not None else written - long_
    if cc is not None and short + long_ != written:
        short = written - long_
    return Usage(
        input_tokens=_int(u, "input_tokens"),
        cache_read_tokens=_int(u, "cache_read_input_tokens"),
        cache_write_short_tokens=short,
        cache_write_long_tokens=long_,
        output_tokens=_int(u, "output_tokens"),
        reasoning_tokens=_int(_get(u, "output_tokens_details"), "thinking_tokens"),
    )


def cost_usd(usage: Usage, model: str) -> float | None:
    """Estimated cost, or None for an unpriced model. Unverified cache prices fall back to the
    plain input price, so the figure is an upper bound (see `Price.exact`)."""
    p = price_for(model)
    if p is None:
        return None
    read = p.input if p.cache_read is None else p.cache_read
    w_short = p.input if p.write_short is None else p.write_short
    w_long = p.input if p.write_long is None else p.write_long
    return (
        usage.input_tokens * p.input
        + usage.cache_read_tokens * read
        + usage.cache_write_short_tokens * w_short
        + usage.cache_write_long_tokens * w_long
        + usage.output_tokens * p.output
    ) / 1e6
