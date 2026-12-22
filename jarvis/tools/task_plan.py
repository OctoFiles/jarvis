"""Schritt 9: Zustandsbehafteter Plan fuer das Tool ``plan``.

Neutrales Modul ohne Abhaengigkeit vom AI-Paket, damit die ToolRegistry den
Plan-Zustand halten kann, ohne ``jarvis.ai`` (und damit den Agenten) zu
importieren. ``jarvis.ai.task_mode`` re-exportiert die Klassen fuer die
gemeinsame Nutzung mit dem Bau-Modus.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

PLAN_MAX_STEPS = 20
PLAN_STATUS_ICONS: Dict[str, str] = {
    "open": "[ ]",
    "active": "[>]",
    "done": "[x]",
    "skipped": "[-]",
    "failed": "[!]",
}
PLAN_STATUS_LABELS: Dict[str, str] = {
    "open": "offen",
    "active": "laeuft",
    "done": "erledigt",
    "skipped": "uebersprungen",
    "failed": "fehlgeschlagen",
}
_PLAN_ACTION_ALIASES: Dict[str, str] = {
    "create": "create", "neu": "create", "anlegen": "create",
    "erstelle": "create", "plan": "create",
    "start": "start", "begin": "start", "beginn": "start",
    "aktiv": "start", "weiter": "start",
    "done": "done", "erledigt": "done", "complete": "done",
    "fertig": "done", "abschliessen": "done",
    "fail": "fail", "failed": "fail", "fehler": "fail",
    "fehlgeschlagen": "fail",
    "skip": "skip", "skipped": "skip", "ueberspringen": "skip",
    "überspringen": "skip", "uebersprungen": "skip",
    "status": "status", "show": "status", "anzeigen": "status",
    "info": "status",
    "reset": "reset", "clear": "reset", "loeschen": "reset",
    "löschen": "reset", "zuruecksetzen": "reset",
    "zurücksetzen": "reset",
}
_PLAN_STEP_PREFIX_RE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)]|\(\d+\))\s*")


@dataclass
class PlanStep:
    """Ein Schritt eines mehrstufigen Plans."""
    title: str
    status: str = "open"
    note: str = ""


class TaskPlan:
    """Einfacher, zustandsbehafteter Plan fuer das Tool ``plan``.

    Der Zustand lebt in der ToolRegistry. Schritte sind 1-basiert nummeriert;
    Status: open, active, done, skipped, failed.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.goal: str = ""
        self.steps: List[PlanStep] = []

    @staticmethod
    def _parse_steps(steps: Any) -> List[str]:
        if steps is None:
            return []
        if isinstance(steps, str):
            raw_items: List[Any] = [steps]
        elif isinstance(steps, (list, tuple)):
            raw_items = list(steps)
        else:
            raw_items = [steps]
        out: List[str] = []
        for item in raw_items:
            if item is None:
                continue
            for part in re.split(r"[\n;]+", str(item)):
                cleaned = _PLAN_STEP_PREFIX_RE.sub("", part).strip()
                if cleaned:
                    out.append(cleaned)
        return out

    def _render_locked(self) -> str:
        done = sum(1 for s in self.steps if s.status == "done")
        total = len(self.steps)
        percent = int(round((done / total) * 100)) if total else 0
        lines = [f"Plan: {self.goal} ({done}/{total} erledigt, {percent}%)"]
        for index, step in enumerate(self.steps, start=1):
            icon = PLAN_STATUS_ICONS.get(step.status, "[ ]")
            line = f"{icon} {index}. {step.title}"
            if step.note:
                line += f" (Notiz: {step.note})"
            lines.append(line)
        return "\n".join(lines)

    def _step_index(self, step: Any) -> Tuple[Optional[int], str]:
        if step is None or (isinstance(step, str) and not step.strip()):
            return None, "Bitte eine Schritt-Nummer (step) angeben."
        try:
            number = int(str(step).strip())
        except (TypeError, ValueError):
            return None, f"Ungueltige Schritt-Nummer '{step}'."
        if number < 1 or number > len(self.steps):
            return None, (f"Schritt {number} existiert nicht "
                          f"(Plan hat {len(self.steps)} Schritte).")
        return number - 1, ""

    def _next_step(self) -> Optional[Tuple[int, str]]:
        for index, step in enumerate(self.steps, start=1):
            if step.status in ("open", "active"):
                return index, step.title
        return None

    def create(self, goal: str, steps: Any) -> Tuple[bool, str]:
        goal_text = str(goal or "").strip()
        if not goal_text:
            return False, "Bitte ein Ziel (goal) angeben."
        cleaned = self._parse_steps(steps)
        if not cleaned:
            return False, "Bitte mindestens einen Schritt (steps) angeben."
        if len(cleaned) > PLAN_MAX_STEPS:
            return False, (f"Zu viele Schritte ({len(cleaned)}). "
                           f"Maximal {PLAN_MAX_STEPS} erlaubt.")
        with self._lock:
            self.goal = goal_text
            self.steps = [PlanStep(title=title) for title in cleaned]
            return True, "Plan angelegt:\n" + self._render_locked()

    def reset(self) -> str:
        with self._lock:
            had_plan = bool(self.steps or self.goal)
            self.goal = ""
            self.steps = []
            return "Plan geloescht." if had_plan else "Kein aktiver Plan vorhanden."

    def status(self) -> str:
        with self._lock:
            if not self.steps:
                return "Kein aktiver Plan vorhanden."
            return self._render_locked()

    def update(self, action: str, step: Any, note: str = "") -> Tuple[bool, str]:
        new_status = {
            "start": "active", "done": "done",
            "fail": "failed", "skip": "skipped",
        }.get(action, "")
        if not new_status:
            return False, f"Unbekannte Plan-Aktion '{action}'."
        with self._lock:
            if not self.steps:
                return False, "Noch kein Plan vorhanden. Zuerst action='create' aufrufen."
            index, error = self._step_index(step)
            if index is None:
                return False, error
            if new_status == "active":
                for other in self.steps:
                    if other.status == "active" and other is not self.steps[index]:
                        other.status = "open"
            current = self.steps[index]
            current.status = new_status
            if note is not None and str(note).strip():
                current.note = str(note).strip()[:200]
            done = sum(1 for s in self.steps if s.status == "done")
            total = len(self.steps)
            label = PLAN_STATUS_LABELS.get(new_status, new_status)
            lines = [f"Schritt {index + 1} '{current.title}' auf '{label}' "
                     f"gesetzt ({done}/{total} erledigt)."]
            if all(s.status in ("done", "skipped") for s in self.steps):
                lines.append("Plan abgeschlossen.")
            else:
                nxt = self._next_step()
                if nxt and new_status != "active":
                    lines.append(f"Naechster Schritt: {nxt[0]}. {nxt[1]}")
            lines.append(self._render_locked())
            return True, "\n".join(lines)

    def apply(self, action: str = "", goal: str = "", steps: Any = None,
              step: Any = None, note: str = "") -> Tuple[bool, str]:
        key = str(action or "").strip().lower()
        canonical = _PLAN_ACTION_ALIASES.get(key, "")
        if not canonical:
            return False, (f"Unbekannte Plan-Aktion '{action}'. Erlaubt: "
                           "create, start, done, fail, skip, status, reset.")
        if canonical == "create":
            return self.create(goal, steps)
        if canonical == "reset":
            return True, self.reset()
        if canonical == "status":
            return True, self.status()
        return self.update(canonical, step, note=note)

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            done = sum(1 for s in self.steps if s.status == "done")
            total = len(self.steps)
            return {
                "goal": self.goal,
                "total": total,
                "done": done,
                "percent": int(round((done / total) * 100)) if total else 0,
                "steps": [
                    {"number": i, "title": s.title, "status": s.status,
                     "note": s.note}
                    for i, s in enumerate(self.steps, start=1)
                ],
            }
