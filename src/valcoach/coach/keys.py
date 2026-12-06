"""API keys come from the environment only: OPENAI_API_KEY and ANTHROPIC_API_KEY (rule R4).

Use whichever is set. If both are set, `[coach] provider` picks (default "openai"). The key
goes straight into the SDK client; it is never written, logged or put in an exception.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from .errors import CoachError

ENV_VARS = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}


@dataclass(frozen=True)
class Credentials:
    provider: str
    env_var: str
    api_key: str = field(repr=False)  # repr=False: a stray print/log of this object can't leak it


def _set(var: str) -> str | None:
    value = os.environ.get(var, "").strip()
    return value or None


def resolve(preferred: str = "openai") -> Credentials:
    if preferred not in ENV_VARS:
        raise CoachError(f"Unknown [coach] provider {preferred!r}; use 'openai' or 'anthropic'.")
    present = {p: k for p, v in ENV_VARS.items() if (k := _set(v))}
    if not present:
        raise CoachError("No API key found; set OPENAI_API_KEY or ANTHROPIC_API_KEY. Clips and report still saved.")
    provider = preferred if preferred in present else next(iter(present))
    return Credentials(provider, ENV_VARS[provider], present[provider])
