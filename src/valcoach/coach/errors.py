"""Coach exceptions (kept apart so keys.py, pricing and providers don't import client)."""

from __future__ import annotations


class CoachError(RuntimeError):
    """A coaching call failed. `response` holds the provider response when one arrived but was
    unusable (refusal, truncated), so its tokens and cost are still logged."""

    def __init__(self, message: str, response=None):
        super().__init__(message)
        self.response = response
