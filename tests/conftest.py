"""Gemeinsame Test-Isolation: keine echten Websuchen in Unit-Tests."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_real_auto_research(monkeypatch):
    try:
        from jarvis.tools import auto_research
    except Exception:
        return
    monkeypatch.setattr(auto_research, "needs_research", lambda _text: False)
    monkeypatch.setattr(
        auto_research, "research_for_answer",
        lambda _text: (False, "Recherche im Test deaktiviert."),
    )
