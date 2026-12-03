"""Fixtures for the HTTP layer only.

Agent subclasses implement `primary_action` themselves, so patching
`AIAgent.primary_action` has no effect on them. Patching the single place every
agent reaches the network keeps these tests independent of the developer's
.env, their provider choice, and whether a local Ollama happens to be running.

Scoped to tests/api/ on purpose: the squad tests assert on provider-specific
failures and patch the provider client directly.
"""
from __future__ import annotations

import pytest


class _FakeClient:
    """Stands in for any LLM provider. Returns the marker string tests assert on."""

    def __init__(self, reply: str) -> None:
        self.reply = reply

    def complete(self, prompt: str, system: str | None = None, **kwargs) -> str:
        return self.reply

    def ping(self) -> str:
        return "ok"


@pytest.fixture(autouse=True)
def hermetic_llm(monkeypatch):
    """No HTTP-layer test may touch the network, a real API key, or a local model."""
    monkeypatch.setattr(
        "ghostagency.core.base_agent.get_llm_client",
        lambda model=None: _FakeClient("Mocked agent response"),
    )
    yield
