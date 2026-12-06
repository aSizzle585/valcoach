"""Provider-neutral request/response types shared by client.py and the providers."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .pricing import Usage

# A message part: ("text", str) or ("image", Path).
Part = tuple[str, object]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict  # JSON schema (strict-compatible: all keys required, additionalProperties false)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class ToolResult:
    call_id: str
    text: str
    images: list[Path] = field(default_factory=list)


@dataclass
class Msg:
    role: str  # "user" | "assistant" | "tool"
    parts: list[Part] = field(default_factory=list)  # user
    raw: list = field(default_factory=list)  # assistant: the provider's own output items, replayed as-is
    results: list[ToolResult] = field(default_factory=list)  # tool
    cache_after: bool = False  # Anthropic: put a cache breakpoint on this message's last block


@dataclass
class CacheSettings:
    long_ttl: bool = False  # OpenAI 12h / Anthropic 1h for the match context (default 30m / 5m)
    key: str = ""  # OpenAI prompt_cache_key


@dataclass
class Request:
    system: str
    messages: list[Msg]
    schema: dict
    schema_name: str
    model: str
    effort: str = ""
    max_tokens: int = 32000
    tools: list[ToolSpec] = field(default_factory=list)
    cache: CacheSettings = field(default_factory=CacheSettings)
    use_fallbacks: bool = False  # anthropic only


@dataclass
class Response:
    text: str | None
    tool_calls: list[ToolCall]
    usage: Usage
    raw_usage: dict
    model: str
    request_id: str
    stop_reason: str
    raw: list  # assistant output items to replay on the next turn
