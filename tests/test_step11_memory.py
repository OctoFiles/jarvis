"""Tests fuer Schritt 11: besseres Gedaechtnis und dauerhafte Regeln.

Deckt ab:
- relevanz-sortierter Abruf der 3 bis 5 besten Erinnerungen mit Token-Limit
- Platzierung des Gedaechtnisses ganz am Ende des Prompts (Prefix-Cache)
- automatische Zusammenfassung aelterer Gespraechsrunden
- Zusammenfuehren von Duplikaten und veralteten Eintraegen (Memory + Learning)
- Nutzer-Korrekturen als dauerhafte Regeln (auch ohne Tool-Aktion)
"""
from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
sys.path.insert(0, ".")

import pytest

import jarvis.config.settings as settings_mod
import jarvis.memory.learning as learning_mod
import jarvis.memory.store as store_mod
from jarvis.ai.system_prompt import build_system_prompt


@pytest.fixture(autouse=True)
def _isolated_memory(tmp_path, monkeypatch):
    root = tmp_path / "root"
    data = root / "data"
    data.mkdir(parents=True)

    # Offene Verbindungen (ggf. aus anderen Tests) schliessen und auf die
    # temporaere Datenbank umbiegen - die echten JarvisData-DBs bleiben sauber.
    for mod in (store_mod, learning_mod):
        old = getattr(mod, "_CONN", None)
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        mod._CONN = None
    monkeypatch.setattr(settings_mod, "JARVIS_ROOT", str(root))
    monkeypatch.setattr(store_mod, "MEMORY_DB", str(data / "memory.db"))
    monkeypatch.setattr(store_mod, "_MIGRATED", True)
    monkeypatch.setattr(store_mod, "_FTS_OK", True)
    monkeypatch.setattr(learning_mod, "LEARNING_DB", str(data / "learning.db"))
    yield root
    for mod in (store_mod, learning_mod):
        conn = getattr(mod, "_CONN", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        mod._CONN = None


def _entries(ctx: str) -> int:
    return sum(1 for line in ctx.splitlines() if line.startswith("- "))


# ---------------------------------------------------------------------------
# Automatischer Abruf: 3 bis 5 relevante Erinnerungen + Token-Limit
# ---------------------------------------------------------------------------
def test_relevant_memories_returns_three_to_five_best_with_token_limit():
    for i in range(7):
        store_mod.remember(f"Auto {i}", f"Mein Auto Nummer {i} ist ein Kombi.", tags=["auto"])
    store_mod.remember("Hund", "Mein Hund heisst Bello.", tags=["tier"])
    store_mod.remember("Wohnort", "Ich wohne in Grossefehn.", tags=["adresse"])

    selected = store_mod.relevant_memories("Was ist mein Auto?", limit=5)
    assert 3 <= len(selected) <= 5
    assert all(e["key"].startswith("Auto ") for e in selected[:3])

    ctx = store_mod.memory_context_text("Was ist mein Auto?")
    assert ctx.startswith("CURRENT_MEMORY")
    assert 3 <= _entries(ctx) <= 5
    assert store_mod.estimate_tokens(ctx) <= store_mod.CONTEXT_TOKEN_LIMIT

    # Hartes Token-Limit auch bei langem Inhalt.
    store_mod.remember("Langtext", "Auto " + "sehr lang " * 400, tags=["auto"])
    limited = store_mod.memory_context_text("Auto", token_limit=80)
    assert store_mod.estimate_tokens(limited) <= 80
    assert len(limited) <= 80 * 4

    tiny = store_mod.memory_context_text("Auto", token_limit=10)
    assert tiny == ""
    # Konservative Schaetzung (~3 Zeichen/Token) statt 4.
    assert store_mod.estimate_tokens("a" * 300) == 100


def test_retrieval_finds_old_facts_and_ignores_substrings():
    conn, _ = store_mod._connect()
    now = time.time()
    for i in range(450):
        conn.execute(
            "INSERT INTO memories(key,content,tags,scope,created,updated) VALUES (?,?,?,?,?,?)",
            (f"Auto Fakt {i}", f"Auto Fakt {i} Inhalt", "", "lt",
             now - 1000 + i, now - 1000 + i),
        )
    conn.commit()
    selected = store_mod.relevant_memories("Auto Fakt 0")
    assert selected and selected[0]["key"] == "Auto Fakt 0"

    store_mod.forget_all()
    store_mod.remember("Auto", "Mein Auto ist blau.")
    store_mod.remember("Autobahn", "Die Autobahn ist frei.")
    store_mod.remember("Wohnort", "Ich wohne in Grossefehn.")
    keys = [e["key"] for e in store_mod.relevant_memories("Was ist mein Auto?")]
    assert keys and keys[0] == "Auto"
    assert "Autobahn" not in keys


def test_relevant_memories_fills_minimum_but_not_with_chatter():
    store_mod.remember("Auto", "Mein Auto ist blau.")
    store_mod.remember("Auto 2", "Der Zweitwagen ist ein Auto.")
    store_mod.remember("Beruf", "Ich arbeite als Entwickler.")
    store_mod.remember("Hund", "Mein Hund heisst Bello.")

    ctx = store_mod.memory_context_text("Auto")
    assert _entries(ctx) == 3  # 2 Treffer + 1 kurzer LT-Fakt, nicht mehr

    # Small Talk ohne LT-Fakten zieht keine Kurzzeit-Testgespraeche herein.
    store_mod.forget_all()
    for i in range(6):
        store_mod.remember_conversation(f"Testfrage {i}", f"Testantwort {i}")
    assert store_mod.memory_context_text("Wie geht es dir?") == ""

    # Leere Anfrage liefert die neuesten Eintraege (maximal 5).
    empty_ctx = store_mod.memory_context_text("")
    assert 3 <= _entries(empty_ctx) <= 5


# ---------------------------------------------------------------------------
# Duplikate und veraltete Eintraege zusammenfuehren
# ---------------------------------------------------------------------------
def test_remember_merges_duplicate_content_and_keeps_stable_key():
    store_mod.remember("Auto", "Mein Auto ist blau.", tags=["fahrzeug"])
    store_mod.remember("Auto-Farbe", "  mein   AUTO ist BLAU. ", tags=["farbe", "fahrzeug"])
    entries = store_mod.search("", limit=50, scope="lt")
    assert len(entries) == 1
    assert entries[0]["key"] == "Auto"
    assert "fahrzeug" in entries[0]["tags"] and "farbe" in entries[0]["tags"]

    store_mod.remember("Auto", "Mein Auto ist jetzt rot.")
    entries = store_mod.search("", limit=50, scope="lt")
    assert len(entries) == 1
    assert entries[0]["content"] == "Mein Auto ist jetzt rot."


def test_consolidate_merges_raw_duplicates_and_removes_stale_scratch():
    conn, _ = store_mod._connect()
    now = time.time()
    conn.execute(
        "INSERT INTO memories(key,content,tags,scope,created,updated) VALUES (?,?,?,?,?,?)",
        ("Alt", "Doppelter Inhalt", "a", "lt", now - 100, now - 100),
    )
    conn.execute(
        "INSERT INTO memories(key,content,tags,scope,created,updated) VALUES (?,?,?,?,?,?)",
        ("Neu", "doppelter   inhalt", "b", "lt", now - 50, now - 50),
    )
    conn.execute(
        "INSERT INTO memories(key,content,tags,scope,created,updated) VALUES (?,?,?,?,?,?)",
        ("G1", "Frage\n-> Antwort", "konversation", "st", now - 40, now - 40),
    )
    conn.execute(
        "INSERT INTO memories(key,content,tags,scope,created,updated) VALUES (?,?,?,?,?,?)",
        ("G2", "Frage\n-> Antwort", "konversation", "st", now - 30, now - 30),
    )
    conn.execute(
        "INSERT INTO memories(key,content,tags,scope,created,updated) VALUES (?,?,?,?,?,?)",
        ("Alt-Notiz", "uralt", "notiz", "scratch", now - 10 * 86400, now - 10 * 86400),
    )
    conn.commit()

    stats = store_mod.consolidate_memories(summarize=False)
    assert stats["removed_duplicates"] == 2
    assert stats["stale_removed"] == 1
    lt = store_mod.search("", limit=50, scope="lt")
    assert len(lt) == 1
    assert set(lt[0]["tags"]) == {"a", "b"}
    assert len(store_mod.search("", limit=50, scope="st")) == 1
    assert store_mod.search("", limit=50, scope="scratch") == []


# ---------------------------------------------------------------------------
# Aeltere Gespraechsteile automatisch zusammenfassen
# ---------------------------------------------------------------------------
def test_old_conversations_are_summarized_automatically_and_deduped():
    for i in range(12):
        store_mod.remember_conversation(
            f"Frage {i} zum Projekt", f"Antwort {i} mit Details")
    st = store_mod.search("", limit=100, scope="st")
    summaries = store_mod.search("", limit=10, scope=store_mod.SUMMARY_SCOPE)
    assert len(st) <= store_mod.SUMMARY_TRIGGER
    assert len(summaries) == 1
    assert summaries[0]["key"] == store_mod.SUMMARY_KEY
    assert "Frage 0 zum Projekt" in summaries[0]["content"]
    assert "Antwort 0" in summaries[0]["content"]

    # Doppelte Gespraechsrunde wird zusammengefuehrt statt erneut gespeichert.
    store_mod.remember_conversation("Was ist 17*4?", "68")
    store_mod.remember_conversation("Was ist 17*4?", "68")
    st = store_mod.search("", limit=100, scope="st")
    assert sum(1 for e in st if "17*4" in e["content"]) == 1

    # Externe/LLM-Zusammenfassung wird rollend und entdoppelt gespeichert.
    store_mod.record_conversation_summary("- Nutzer plant Urlaub\n- Termin am Freitag")
    store_mod.record_conversation_summary("- Nutzer plant Urlaub\n- Termin am Freitag")
    summary = store_mod.search("", limit=10, scope=store_mod.SUMMARY_SCOPE)[0]["content"]
    assert summary.count("Nutzer plant Urlaub") == 1
    assert "Termin am Freitag" in summary
    assert "Frage 0 zum Projekt" in summary


def test_manual_summarize_moves_all_old_short_term_rounds():
    for i in range(3):
        store_mod.remember_conversation(f"Kurzfrage {i}", f"Kurzantwort {i}")
    ok, msg = store_mod.summarize_old_conversations(keep=0, force=True)
    assert ok and "zusammengefasst" in msg
    assert store_mod.search("", limit=50, scope="st") == []
    summary = store_mod.search("", limit=10, scope=store_mod.SUMMARY_SCOPE)
    assert summary and "Kurzfrage 0" in summary[0]["content"]


def test_bulk_legacy_short_term_is_summarized_without_silent_loss():
    conn, _ = store_mod._connect()
    now = time.time()
    for i in range(40):
        conn.execute(
            "INSERT INTO memories(key,content,tags,scope,created,updated) "
            "VALUES (?,?,?,?,?,?)",
            (f"Roh-Gespraech {i}", f"Frage {i} zum Projekt\n-> Antwort {i}",
             "konversation", "st", now - 500 + i, now - 500 + i),
        )
    conn.commit()
    stats = store_mod.consolidate_memories()
    assert stats["summarized"] == 35
    assert len(store_mod.search("", limit=100, scope="st")) == 5
    summary = store_mod.search("", limit=10, scope=store_mod.SUMMARY_SCOPE)[0]["content"]
    # Auch aelteste und juengste verdichtete Runde stecken in der Zusammenfassung.
    assert "Frage 0" in summary
    assert "Frage 32" in summary


def test_cleanup_runs_automatically_on_new_connection():
    conn, _ = store_mod._connect()
    now = time.time()
    conn.execute(
        "INSERT INTO memories(key,content,tags,scope,created,updated) VALUES (?,?,?,?,?,?)",
        ("Fakt", "Fakt doppelt", "", "lt", now - 100, now - 100),
    )
    conn.execute(
        "INSERT INTO memories(key,content,tags,scope,created,updated) VALUES (?,?,?,?,?,?)",
        ("Fakt 2", "fakt doppelt", "", "lt", now - 90, now - 90),
    )
    conn.execute(
        "INSERT INTO memories(key,content,tags,scope,created,updated) VALUES (?,?,?,?,?,?)",
        ("Alt-Notiz", "uralt", "", "scratch", now - 10 * 86400, now - 10 * 86400),
    )
    for i in range(12):
        conn.execute(
            "INSERT INTO memories(key,content,tags,scope,created,updated) VALUES (?,?,?,?,?,?)",
            (f"Alt {i}", f"Alte Frage {i}\n-> Alte Antwort {i}", "", "st",
             now - 400 + i, now - 400 + i),
        )
    conn.commit()
    conn.close()
    store_mod._CONN = None  # simuliert neuen Prozess/Verbindungsaufbau
    store_mod.memory_context_text("Fakt")
    assert len(store_mod.search("", limit=50, scope="lt")) == 1
    assert store_mod.search("", limit=50, scope="scratch") == []
    assert len(store_mod.search("", limit=50, scope="st")) <= store_mod.SUMMARY_TRIGGER
    summaries = store_mod.search("", limit=10, scope=store_mod.SUMMARY_SCOPE)
    assert summaries and "Alte Frage 0" in summaries[0]["content"]


# ---------------------------------------------------------------------------
# Prompt-Platzierung: Gedaechtnis ganz am Ende (Prefix-Cache)
# ---------------------------------------------------------------------------
def test_memory_block_is_last_in_compact_full_smalltalk_and_build_prompts():
    store_mod.remember("Auto", "Mein Auto ist blau und ein Kombi.", tags=["fahrzeug"])
    store_mod.remember("Hund", "Mein Hund heisst Bello.", tags=["tier"])
    store_mod.remember("Beruf", "Ich arbeite als Entwickler.", tags=["arbeit"])
    q = "Was ist mein Auto?"
    ctx = store_mod.memory_context_text(q)
    tail = ctx.splitlines()[-1]
    specs = '[{"name": "open_app"}]'

    for kwargs in (
        dict(tools_enabled=True, compact=True),
        dict(tools_enabled=True, compact=False),
        dict(tools_enabled=True, compact=True, allow_thinking=True),
    ):
        prompt = build_system_prompt(specs, user_query=q, **kwargs)
        assert "# Gedaechtnis (CURRENT_MEMORY)" in prompt
        assert prompt.rindex("# Gedaechtnis") > prompt.rindex("# Jetzt")
        assert prompt.rstrip().endswith(tail)

    small = build_system_prompt("", user_query="Wie geht es dir?", tools_enabled=False)
    assert small.rindex("# Gedaechtnis") > small.rindex("ohne <thinking>")
    assert small.rstrip().endswith(store_mod.memory_context_text("Wie geht es dir?").splitlines()[-1])

    built = build_system_prompt(specs, user_query="Baue eine Seite", tools_enabled=True,
                                build_mode=True)
    build_ctx = store_mod.memory_context_text("Baue eine Seite")
    assert build_ctx
    assert built.rstrip().endswith(build_ctx.splitlines()[-1])


# ---------------------------------------------------------------------------
# Nutzer-Korrekturen als dauerhafte Regeln
# ---------------------------------------------------------------------------
def test_corrections_become_permanent_deduplicated_rules_in_every_prompt():
    learning_mod.record_correction(
        request="Oeffne Chrome", correction="Nein, ab jetzt immer Kleinbuchstaben",
        tool="open_app")
    assert learning_mod.counts()["rules"] == 1
    rules = learning_mod.list_rules()
    assert len(rules) == 1
    assert "ab jetzt immer Kleinbuchstaben" in rules[0]["rule"]

    block = learning_mod.rules_prompt_block()
    assert "# Dauerhafte Regeln" in block
    assert "ab jetzt immer Kleinbuchstaben" in block
    # Auch bei voellig anderer Anfrage bleibt die Regel im Lernblock.
    full_block = learning_mod.prompt_block("Wie ist das Wetter morgen?")
    assert "ab jetzt immer Kleinbuchstaben" in full_block
    assert full_block.count("ab jetzt immer Kleinbuchstaben") == 1  # keine Dopplung

    # Regel erscheint in Tool-Prompts unabhaengig vom Anfrage-Stichwort ...
    compact = build_system_prompt(
        '[{"name": "open_app"}]', user_query="Oeffne Firefox",
        tools_enabled=True, compact=True)
    assert "ab jetzt immer Kleinbuchstaben" in compact
    # ... und auch im Small-Talk-Prompt.
    small = build_system_prompt("", user_query="Wie geht es dir?", tools_enabled=False)
    assert "ab jetzt immer Kleinbuchstaben" in small

    # Gleiche/aehnliche Korrektur wird zusammengefuehrt (kein Duplikat).
    learning_mod.record_correction(
        request="Oeffne Chrome", correction="Nein, ab jetzt immer Kleinbuchstaben",
        tool="open_app")
    learning_mod.record_correction(
        request="Oeffne Chrome",
        correction="Nein, ab jetzt immer Kleinbuchstaben, bitte",
        tool="open_app")
    rules = learning_mod.list_rules()
    assert len(rules) == 1
    assert rules[0]["hits"] == 3
    assert "bitte" in rules[0]["rule"]


def test_learning_consolidation_merges_duplicates_and_drops_stale():
    conn = learning_mod._connect()
    now = time.time()
    dup_lesson = 'open_app mit {"name": "X"} scheiterte: Timeout'
    for i in range(2):
        conn.execute(
            "INSERT INTO lessons(kind, subject, trigger, lesson, request, hits, "
            "resolved, created, last_seen) VALUES ('tool_error', 'open_app', ?, ?, "
            "'test', ?, 0, ?, ?)",
            (f"trigger{i}", dup_lesson, 1 + i, now - 100, now - 10 + i),
        )
    conn.execute(
        "INSERT INTO lessons(kind, subject, trigger, lesson, request, hits, "
        "resolved, created, last_seen) VALUES ('tool_error', 'old', '{}', ?, "
        "'test', 1, 0, ?, ?)",
        ("alter Fehler: uiautomation Modul fehlt", now - 200, now - 5),
    )
    conn.execute(
        "INSERT INTO lessons(kind, subject, trigger, lesson, request, hits, "
        "resolved, created, last_seen) VALUES ('tool_error', 'old2', '{}', ?, "
        "'test', 1, 1, ?, ?)",
        ("alter geloester Fehler", now - 60 * 86400, now - 30 * 86400),
    )
    conn.execute(
        "INSERT INTO lessons(kind, subject, trigger, lesson, request, hits, "
        "resolved, created, last_seen) VALUES ('tool_error', 'open_path', '{}', ?, "
        "'test', 1, 0, ?, ?)",
        ("Datei gesperrt: wichtiger aktueller Fehler", now, now),
    )
    conn.commit()

    stats = learning_mod.consolidate_learning()
    assert stats["removed"] >= 3
    rows = conn.execute(
        "SELECT lesson, hits FROM lessons WHERE kind='tool_error' ORDER BY id"
    ).fetchall()
    assert len(rows) == 2
    top = [r for r in rows if r[0] == dup_lesson][0]
    # 1 + 2 Hits der Dublette (der erste Datensatz hatte 1, der zweite 2).
    assert top[1] == 3
    # Allgemeine Woerter wie "gesperrt" duerfen legitime Fehler nicht loeschen.
    assert any("Datei gesperrt" in r[0] for r in rows)
    assert "uiautomation" not in learning_mod.prompt_block("open_app")


def test_agent_records_corrections_as_rules_even_without_tool_step():
    from jarvis.ai.agent import Agent

    agent = Agent.__new__(Agent)
    agent._last_request = "Welche Farbe hat mein Auto?"
    agent._last_tool_step = None
    agent._last_tool_at = 0.0

    agent._note_correction("Nein, das war falsch, ich meinte Gruen.")
    rules = learning_mod.list_rules()
    assert len(rules) == 1
    assert "ich meinte Gruen" in rules[0]["rule"]
    assert rules[0]["tool"] == "antwort"

    # Ausdruecklicher Regelwunsch wird ebenfalls dauerhaft gespeichert.
    agent._note_correction("Ab jetzt antworte immer in einem kurzen Satz.")
    assert any("Ab jetzt antworte immer" in r["rule"]
               for r in learning_mod.list_rules())

    # Mit frischer Tool-Aktion wird das Tool als Ausloeser vermerkt.
    agent._last_tool_step = ("open_app", {"name": "Chrome"})
    agent._last_tool_at = time.time()
    agent._note_correction("Das stimmt nicht, so nicht.")
    assert agent._last_tool_step is None
    assert any(r["tool"] == "open_app" for r in learning_mod.list_rules())
    # Die alte Lektion wird nicht doppelt im Prompt gezeigt.
    block = learning_mod.prompt_block("Oeffne Chrome", {"open_app"})
    assert "Nutzer korrigierte" not in block or block.count("# Dauerhafte Regeln") == 1


def test_old_correction_stays_visible_and_all_rules_fit_prompt():
    for i in range(6):
        learning_mod.record_correction(
            request="test", correction=f"Regel Nummer {i} immer beachten", tool="regel")
    block = learning_mod.rules_prompt_block()
    for i in range(6):
        assert f"Regel Nummer {i} immer beachten" in block

    conn = learning_mod._connect()
    now = time.time()
    conn.execute(
        "INSERT INTO lessons(kind, subject, trigger, lesson, request, hits, "
        "resolved, created, last_seen) VALUES ('user_correction', 'antwort', '', ?, "
        "'test', 1, 0, ?, ?)",
        ('Nutzer korrigierte (antwort): "Alte Regel beachten"', now, now),
    )
    conn.commit()
    prompt = learning_mod.prompt_block("Alte Regel beachten")
    assert "Alte Regel beachten" in prompt


def test_agent_trim_history_persists_llm_and_fallback_summaries():
    from jarvis.ai.agent import Agent

    class _Client:
        def __init__(self, answer=None, fail=False):
            self.answer = answer
            self.fail = fail

        def chat(self, messages, max_tokens=None):
            if self.fail:
                raise RuntimeError("LLM nicht erreichbar")
            return self.answer

    agent = Agent.__new__(Agent)
    agent.settings = SimpleNamespace(history_limit=4)
    agent.client = _Client("LLM-Kurzfassung: Auto ist blau")
    agent.history = [
        {"role": "user" if i % 2 == 0 else "assistant",
         "content": f"Alte Nachricht {i} zum Auto"}
        for i in range(10)
    ]
    agent._trim_history()
    assert len(agent.history) == 5
    assert agent.history[0]["role"] == "system"
    assert "LLM-Kurzfassung: Auto ist blau" in agent.history[0]["content"]
    summary = store_mod.search("", limit=10, scope=store_mod.SUMMARY_SCOPE)
    assert summary and "LLM-Kurzfassung" in summary[0]["content"]

    # LLM-Ausfall: deterministische Notfall-Zusammenfassung + Speicherung.
    agent2 = Agent.__new__(Agent)
    agent2.settings = SimpleNamespace(history_limit=4)
    agent2.client = _Client(fail=True)
    agent2.history = [
        {"role": "user" if i % 2 == 0 else "assistant",
         "content": f"Notfall Nachricht {i} zum Hund"}
        for i in range(10)
    ]
    agent2._trim_history()
    assert len(agent2.history) == 5
    assert agent2.history[0]["role"] == "system"
    assert "Notfall Nachricht" in agent2.history[0]["content"]
    summary = store_mod.search("", limit=10, scope=store_mod.SUMMARY_SCOPE)
    assert summary and "Notfall Nachricht" in summary[0]["content"]
