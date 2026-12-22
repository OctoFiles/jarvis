"""Fokussierte Tests fuer Antwortstil und Prompt-Regeln.

Prueft die drei Prompt-Varianten (Small Talk, kompakt, voll) auf:
- natuerliche, direkte Anrede ohne erzwungenes 'Chef' oder 'Als KI...'
- keine Moralpredigt, kein Parrot-Modus, keine erfundenen Aktionen
- erhaltene Denk-/Tool-/Sicherheitsregeln.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")


def _prompts():
    from jarvis.ai.system_prompt import build_system_prompt

    specs = '[{"name": "open_app"}, {"name": "open_path"}, {"name": "write_file"}]'
    small = build_system_prompt("", user_query="Wie geht es dir?", tools_enabled=False)
    compact = build_system_prompt(specs, user_query="Oeffne Chrome", tools_enabled=True,
                                  compact=True)
    full = build_system_prompt(specs, user_query="Oeffne die Datei test.txt")
    return small, compact, full


def test_no_forced_chef_butler_or_ai_filler():
    small, compact, full = _prompts()
    for prompt in (small, compact, full):
        assert "Nenne den Nutzer 'Chef'" not in prompt
        assert "nennst ihn IMMER" not in prompt
        assert "Butler" not in prompt
        assert "Du bist eine KI und sagst das" not in prompt
        # 'Chef' darf nur als ausdruecklicher Wunsch des Nutzers vorkommen.
        assert "Chef" in prompt
        assert "nur, wenn der Nutzer" in prompt
        assert "Nie 'Sir'" in prompt or "Niemals 'Sir'" in prompt
        # KI-Hinweis nur auf Nachfrage.
        assert "wenn danach gefragt wird" in prompt


def test_direct_voice_style_and_no_moralizing():
    small, compact, full = _prompts()
    for prompt in (small, compact, full):
        assert "Moralpredigt" in prompt
        assert "Kraftausdrueckern" in prompt
    assert "erste Saetze = direkte Antwort" in small
    assert "erste Saetze = direkte Antwort" in compact
    assert "Die erste Aussage beantwortet die Frage direkt" in full
    assert 'keine Floskeln ("Als KI...", "Gerne!")' in small
    assert "keine Floskeln" in compact
    assert 'keine Floskeln' in full


def test_anti_parrot_and_name_rule():
    small, compact, full = _prompts()
    for prompt in (small, compact, full):
        assert "Wiederhole keine Phrasen" in prompt
        assert "erfinde keine Namen" in prompt
    assert "nur in dieser Antwort" in small
    assert "nur fuer diese Antwort" in compact
    assert "genau in dieser Antwort" in full
    assert "Papageien-Modus" in full


def test_tool_honesty_and_open_not_write():
    small, compact, full = _prompts()
    # Small Talk braucht kein Werkzeug.
    assert "KEIN Werkzeug" in small
    # Keine Erfolgsbehauptung ohne Tool-Ergebnis.
    assert "Ohne [TOOL RESULT] nie behaupten" in compact
    assert "ohne dass ein [TOOL RESULT] vorliegt" in full
    for prompt in (compact, full):
        assert "open_path" in prompt
        assert "write_file" in prompt
        assert "NIEMALS" in prompt
        assert "open_app nur fuer Programme" in prompt
        assert '"diese Datei"' in prompt
    # Kleiner Prompt bleibt klein und enthaelt keine Tool-Specs.
    assert len(small) < 1500
    assert '"parameters"' not in small


def test_thinking_rules_kept():
    from jarvis.ai.system_prompt import build_system_prompt

    without = build_system_prompt("", user_query="", tools_enabled=False)
    allowed = build_system_prompt("", user_query="", tools_enabled=False,
                                  allow_thinking=True)
    assert "ohne <thinking>" in without
    assert "ohne <thinking>" not in allowed

    compact_without = build_system_prompt("[]", user_query="", tools_enabled=True,
                                          compact=True)
    compact_allowed = build_system_prompt("[]", user_query="", tools_enabled=True,
                                          compact=True, allow_thinking=True)
    assert "Kein <thinking>" in compact_without
    assert "Kein <thinking>" not in compact_allowed


def test_structural_blocks_kept():
    from jarvis.ai.system_prompt import build_system_prompt

    specs = '[{"name": "open_app"}]'
    full = build_system_prompt(specs, user_query="", tools_enabled=True,
                               auto_approve=True)
    assert '"open_app"' in full
    assert "Rueckfragen sind abgeschaltet" in full
    assert "# Jetzt" in full
    assert "Passwoerter" in full
    # Standard-Regeln bleiben erhalten.
    assert "google_kalender" in full
    assert "ask_user" in full
    # Build-Modus nutzt weiterhin den eigenen Prompt-Pfad.
    built = build_system_prompt(specs, user_query="Baue eine Seite", tools_enabled=True,
                                build_mode=True)
    assert built and "open_app" in built


def test_prompt_formatting_works_with_runtime_and_memory():
    from jarvis.ai.system_prompt import build_system_prompt, runtime_block
    from jarvis.config.settings import Settings

    rt = runtime_block(Settings())
    for kwargs in (
        dict(tools_enabled=False),
        dict(tools_enabled=True, compact=True),
        dict(tools_enabled=True, compact=False),
    ):
        prompt = build_system_prompt('[{"name": "open_app"}]',
                                     user_query="Test",
                                     runtime=rt, **kwargs)
        assert "# Laufzeit" in prompt
        assert "Antworten:" in prompt
