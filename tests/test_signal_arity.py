"""Statische Pruefung: Qt-Signale immer mit allen Argumenten emittieren.

Hintergrund: ``chat_system = Signal(str, bool)`` wurde an mehreren Stellen
mit nur einem Argument emittiert. PySide6 wirft dann
"chat_system(QString,bool) needs 2 argument(s), 1 given!" IN DEM THREAD, der
emit() aufruft - der Thread stirbt, ``_fastpath_busy`` bleibt True und Jarvis
nimmt danach keine Eingabe mehr an. Weil das schon dreimal im Log stand
(Preset, Einzelbefehl, Kette), prueft dieser Test alle Signale des Projekts.

    venv\\Scripts\\python.exe tests/test_signal_arity.py
"""
from __future__ import annotations

import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SCAN_DIR = os.path.join(ROOT, "jarvis")


def _signal_arity(node: ast.AST):
    """Gibt die Argumentanzahl eines ``Signal(...)``-Aufrufs zurueck oder None."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    name = getattr(func, "id", None) or getattr(func, "attr", None)
    if name != "Signal":
        return None
    return len(node.args) + len(node.keywords)


def _collect_signals(tree: ast.AST):
    signals = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.ClassDef, ast.Module)):
            for stmt in node.body:
                if not isinstance(stmt, ast.Assign):
                    continue
                arity = _signal_arity(stmt.value)
                if arity is None:
                    continue
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        signals[target.id] = arity
    return signals


def _emit_calls(tree: ast.AST):
    """(signalname, anzahl_argumente, zeile) fuer jeden ``....<sig>.emit(...)``."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "emit":
            continue
        owner = func.value
        name = getattr(owner, "attr", None) or getattr(owner, "id", None)
        if name:
            yield name, len(node.args) + len(node.keywords), node.lineno


def test_every_emit_matches_signal_arity():
    fehler = []
    geprueft = 0
    for base, _dirs, files in os.walk(SCAN_DIR):
        if "__pycache__" in base:
            continue
        for filename in files:
            if not filename.endswith(".py"):
                continue
            path = os.path.join(base, filename)
            with open(path, "r", encoding="utf-8-sig") as fh:
                source = fh.read()
            tree = ast.parse(source, filename=path)
            signals = _collect_signals(tree)
            if not signals:
                continue
            for name, count, line in _emit_calls(tree):
                if name not in signals:
                    continue
                geprueft += 1
                if count != signals[name]:
                    fehler.append(
                        f"{os.path.relpath(path, ROOT)}:{line}: "
                        f"{name}.emit() mit {count} Argument(en), "
                        f"Signal erwartet {signals[name]}"
                    )
    assert geprueft > 10, f"Zu wenige Emits gefunden ({geprueft})"
    assert not fehler, "\n".join(fehler)


def test_chat_system_emit_calls_pass_error_flag():
    """Der konkrete Bug: chat_system braucht (text, error)."""
    path = os.path.join(ROOT, "jarvis", "gui", "main_window.py")
    with open(path, "r", encoding="utf-8-sig") as fh:
        source = fh.read()
    tree = ast.parse(source, filename=path)
    for name, count, line in _emit_calls(tree):
        if name == "chat_system":
            assert count == 2, f"main_window.py:{line} chat_system.emit mit {count} Argumenten"
    assert "chat_system" in source


def test_fastpath_workers_release_busy_in_finally():
    """Ein Fehler im Worker darf Jarvis nicht dauerhaft blockieren."""
    path = os.path.join(ROOT, "jarvis", "gui", "main_window.py")
    with open(path, "r", encoding="utf-8-sig") as fh:
        tree = ast.parse(fh.read(), filename=path)
    absichern = 0
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name not in ("work", "work_chain"):
            continue
        for child in ast.walk(node):
            if not isinstance(child, ast.Try) or not child.finalbody:
                continue
            if any(
                isinstance(call.func, ast.Attribute)
                and call.func.attr == "_finish_fastpath"
                for stmt in child.finalbody
                for call in ast.walk(stmt)
                if isinstance(call, ast.Call)
            ):
                absichern += 1
                break
    # Preset, Einzelbefehl und Kette
    assert absichern >= 3, f"nur {absichern} Worker geben den Fastpath sicher frei"


def main() -> int:
    tests = [
        test_every_emit_matches_signal_arity,
        test_chat_system_emit_calls_pass_error_flag,
        test_fastpath_workers_release_busy_in_finally,
    ]
    fehler = 0
    for test in tests:
        try:
            test()
            print(f"  OK    {test.__name__}")
        except AssertionError as exc:
            fehler += 1
            print(f"  FEHLER {test.__name__}: {exc}")
    print("alle Tests bestanden" if not fehler else f"{fehler} Test(s) fehlgeschlagen")
    return 1 if fehler else 0


if __name__ == "__main__":
    raise SystemExit(main())
