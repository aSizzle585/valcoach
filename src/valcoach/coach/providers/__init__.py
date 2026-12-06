"""Provider adapters. Only these two files know a provider's wire format (ARCHITECTURE §10)."""

from __future__ import annotations

from typing import Protocol

from ..keys import Credentials
from ..types import Request, Response


class Provider(Protocol):
    name: str

    def complete(self, req: Request) -> Response: ...

    def count_tokens(self, req: Request) -> int: ...


def make_provider(creds: Credentials, timeout: float = 900) -> Provider:
    if creds.provider == "openai":
        from .openai import OpenAIProvider

        return OpenAIProvider(creds.api_key, timeout)
    from .anthropic import AnthropicProvider

    return AnthropicProvider(creds.api_key, timeout)
