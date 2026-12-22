"""Tests fuer Schritt 8: kompakter Regelblock, Beispielketten, Tool-Ergebnis-Limit."""
from __future__ import annotations

import os
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")

from jarvis.ai.agent import TOOL_RESULT_MAX_CHARS, VISION_MARKER, _tool_result_message
from jarvis.ai.system_prompt import build_system_prompt
from jarvis.config.settings import Settings
from jarvis.tools.registry import ToolRegistry


def _compact_prompt() -> str:
    return build_system_prompt("[]", user_query="", tools_enabled=True, compact=True)


def _rules_block(prompt: str) -> str:
    start = prompt.index("# Regeln")
    end = prompt.index("\n# Jetzt")
    return prompt[start:end]


def test_compact_rules_block_shortened_and_complete():
    prompt = _compact_prompt()
    rules = _rules_block(prompt)
    # Vorher 9.136 Zeichen; gekuerzter Block inkl. 10 Beispielketten bleibt deutlich darunter.
    assert len(rules) < 7000, len(rules)
    assert len(prompt) < 8300, len(prompt)
    # Zentrale Wirkregeln muessen erhalten bleiben.
    for needle in (
        "Ziel-App", "NIEMALS", "GPS", "window(action='focus'",
        "move_to_monitor", "close_tab", "NICHT close_window", "pc_control",
        "app(action='open_path'", "write_file", "volume(action='set_volume'",
        "play_music", "Spotube", "ask_user(question)", "memory(action='save'",
        "read_own_source", "google_kalender", "list_skills", "call_user(",
        "Ohne [TOOL RESULT] nie behaupten", "diese Datei",
    ):
        assert needle in rules, needle


def test_compact_prompt_has_group_call_examples():
    prompt = _compact_prompt()
    rules = _rules_block(prompt)
    examples = rules.split("# Beispiele", 1)[1]
    chains = [line for line in examples.splitlines() if line.startswith('- "')]
    assert 5 <= len(chains) <= 10, len(chains)
    for needle in (
        "volume(action='set_volume'", "window(action='move_to_monitor'",
        "app(action='open'", "window(action='focus'", "screen(action='read_screen'",
        "files(action='latest'", "files(action='read'", "maps(action='nearby'",
        "media(action='play_music'", "memory(action='save'",
    ):
        assert needle in examples, needle


def test_compact_examples_are_valid_group_calls():
    registry = ToolRegistry(Settings())
    calls = [
        ("volume", {"action": "set_volume", "volume": 30}),
        ("window", {"action": "move_to_monitor", "title": "Chrome", "monitor": "2"}),
        ("window", {"action": "focus", "title": "Chrome"}),
        ("app", {"action": "open", "name": "Chrome"}),
        ("screen", {"action": "read_screen"}),
        ("screen", {"action": "screenshot", "monitor": "1"}),
        ("files", {"action": "latest", "item_type": "datei", "category": "pdf"}),
        ("files", {"action": "read", "path": "/tmp/test.pdf"}),
        ("maps", {"action": "nearby", "was": "Supermarkt", "wo": "mir"}),
        ("maps", {"action": "open", "von": "mir", "nach": "Supermarkt", "modus": "auto"}),
        ("media", {"action": "play_music", "query": "Bohemian Rhapsody", "source": "spotify"}),
        ("memory", {"action": "save", "key_or_topic": "Auto", "content": "blau"}),
    ]
    for tool_name, arguments in calls:
        ok, error = registry.validate(tool_name, dict(arguments))
        assert ok, (tool_name, arguments, error)


def test_tool_result_message_limited_to_2000():
    assert TOOL_RESULT_MAX_CHARS == 2000
    msg = _tool_result_message("[TOOL RESULT]", "files", "A" * 5000)
    content = msg["content"]
    prefix = "[TOOL RESULT] (files) "
    assert content.startswith(prefix)
    assert len(content) == TOOL_RESULT_MAX_CHARS
    assert content.endswith("A" * (TOOL_RESULT_MAX_CHARS - len(prefix)))
    assert "A" * (TOOL_RESULT_MAX_CHARS - len(prefix) + 1) not in content

    vision_fallback = _tool_result_message(
        "[TOOL RESULT]", "screen", VISION_MARKER + "\n" + "B" * 5000, vision_ok=False
    )
    fb_content = vision_fallback["content"]
    assert len(fb_content) == TOOL_RESULT_MAX_CHARS
    assert "B" * 100 in fb_content
    assert "B" * 2000 not in fb_content


def test_vision_attached_question_stays_bounded():
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as fh:
        fh.write(b"\xff\xd8\xff\xd9")
        path = fh.name
    try:
        msg = _tool_result_message(
            "[TOOL RESULT]", "screen", VISION_MARKER + path + "\n" + "C" * 3000
        )
        text = msg["content"][0]["text"]
        assert "C" * 1500 in text
        assert "C" * 1501 not in text
    finally:
        os.unlink(path)
