"""Robustes Parsen von Tool-Aufrufen aus Modellantworten.

Zusaetzlich erkennt ``looks_like_tool_call`` einen *abgeschnittenen*
Aufruf: laeuft das Modell mitten im JSON an die Antwortgrenze, ist der
Text kein gueltiges JSON, sieht aber wie ein Aufruf aus. Der Agent wertet
ihn dann nicht als Antwort, sondern versucht es erneut.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


def _normalize_args(item: Dict[str, Any]) -> Dict[str, Any]:
    """Argumente als Dict - auch wenn das Modell sie als JSON-Text liefert.

    Schwache Modelle schreiben haeufig ``"arguments": "{\\"name\\": \\"X\\"}"``
    (String statt Objekt) oder nennen das Feld ``parameters``. Vorher fielen
    solche Aufrufe mit leeren Argumenten durch und das Tool schlug fehl.
    """
    args: Any = None
    for key in ("arguments", "parameters", "args"):
        if key in item:
            args = item.get(key)
            break
    if isinstance(args, str):
        text = args.strip()
        if not text:
            return {}
        try:
            loaded = json.loads(text)
        except Exception:
            return {}
        args = loaded
    return args if isinstance(args, dict) else {}


def _try_parse(candidate: str) -> Optional[Dict[str, Any]]:
    candidate = candidate.strip()
    if not candidate.startswith("{"):
        return None
    try:
        obj = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    if isinstance(obj, dict) and isinstance(obj.get("tool"), str):
        tool = obj["tool"].strip()
        if not tool:
            return None
        return {"tool": tool, "arguments": _normalize_args(obj)}
    return None


def _calls_from_obj(obj: Any) -> List[Dict[str, Any]]:
    """Normalisiert eine Modellantwort zu einer Liste von Tool-Aufrufen.

    Unterstuetzte Formen::

        {"tool": "open_app", "arguments": {...}}
        [{"tool": "..."}, {"tool": "..."}]
        {"tools": [{"tool": "..."}, ...]}

    Mehrere Aufrufe in einer Antwort sind der Hinweis an den Agenten, sie
    parallel auszufuehren (unabhaengige Aktionen wie "oeffne Chrome und
    Spotify").
    """
    calls: List[Dict[str, Any]] = []

    def add(item: Any) -> None:
        if not isinstance(item, dict) or not isinstance(item.get("tool"), str):
            return
        tool = item["tool"].strip()
        if not tool:
            return
        calls.append({"tool": tool, "arguments": _normalize_args(item)})

    if isinstance(obj, list):
        for item in obj:
            add(item)
    elif isinstance(obj, dict):
        if isinstance(obj.get("tool"), str):
            add(obj)
        elif isinstance(obj.get("tools"), list):
            for item in obj["tools"]:
                add(item)
    return calls


def _balanced_objects(text: str):
    depth = 0
    start = -1
    in_string = False
    escape = False
    for idx, char in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                start = idx
            depth += 1
        elif char == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    yield (start, text[start : idx + 1])
                    start = -1


_TOOL_KEY_RE = re.compile(r"[\"']tool[\"']\s*:", re.IGNORECASE)


def looks_like_tool_call(text: str) -> bool:
    """Sieht der Text nach einem (evtl. abgeschnittenen) Tool-Aufruf aus?

    Wenn das Modell mitten im JSON an die Antwortgrenze laeuft, parst
    ``extract_tool_call`` nichts - der halbe Aufruf wuerde dann als Antwort
    angezeigt und vorgelesen. Damit die App das erkennen kann, prueft diese
    Funktion nur die Form (``"tool":`` und eine geoeffnete Klammer).
    """
    if not text or "{" not in text:
        return False
    return bool(_TOOL_KEY_RE.search(text))


def extract_tool_calls(text: str) -> Tuple[List[Dict[str, Any]], str]:
    """Gibt (alle_tool_aufrufe, restlicher_Anzeige-Text) zurueck.

    Im Gegensatz zu :func:`extract_tool_call` bleiben hier ALLE Aufrufe
    erhalten. Das Modell darf mehrere unabhaengige Aktionen als JSON-Array
    liefern; der Agent fuehrt sie dann parallel aus. Doppelte Aufrufe
    (gleiches Werkzeug, gleiche Argumente) werden entfernt.
    """
    if not text or "{" not in text:
        return [], text.strip()

    calls: List[Dict[str, Any]] = []
    spans: List[Tuple[int, int]] = []

    def add(candidates: List[Dict[str, Any]], start: int, end: int) -> None:
        if not candidates:
            return
        spans.append((start, end))
        calls.extend(candidates)

    def covered(pos: int) -> bool:
        return any(start <= pos < end for start, end in spans)

    # 1) Codebloecke ```json ... ``` (duerfen ein Objekt oder eine Liste enthalten)
    for fence in _FENCE_RE.finditer(text):
        body = fence.group(1)
        try:
            obj = json.loads(body)
        except Exception:
            obj = None
        add(_calls_from_obj(obj), fence.start(), fence.end())

    # 2) Einzelne JSON-Objekte ausserhalb bereits verbrauchter Bloecke
    for pos, raw in _balanced_objects(text):
        if covered(pos):
            continue
        parsed = _try_parse(raw)
        if parsed is not None:
            add([parsed], pos, pos + len(raw))
            continue
        # {"tools": [...]} oder ein Objekt mit anderer Huelle
        try:
            obj = json.loads(raw)
        except Exception:
            obj = None
        add(_calls_from_obj(obj), pos, pos + len(raw))

    if not calls:
        cleaned = _FENCE_RE.sub("", text)
        return [], cleaned.strip()

    # Duplikate entfernen (Reihenfolge bleibt erhalten).
    unique: List[Dict[str, Any]] = []
    seen = set()
    for call in calls:
        try:
            key = (call["tool"],
                   json.dumps(call["arguments"], sort_keys=True,
                              ensure_ascii=False))
        except Exception:
            key = (call["tool"], str(call["arguments"]))
        if key in seen:
            continue
        seen.add(key)
        unique.append(call)

    display = text
    for start, end in sorted(spans, reverse=True):
        display = display[:start] + display[end:]
    display = _FENCE_RE.sub("", display).strip()
    # Uebrig gebliebene Array-Klammern/Kommas (z.B. aus "[{...},{...}]")
    # sind kein Text zum Anzeigen oder Vorlesen.
    if display and not re.search(r"[A-Za-z0-9\u00c0-\u024f]", display):
        display = ""
    else:
        display = re.sub(r"\[\s*[,\s]*\]", " ", display).strip()
    return unique, display


def extract_tool_call(text: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """Gibt (tool_call|None, restlicher_Anzeige-Text) zurueck.

    Kompatibilitaets-Wrapper fuer Aufrufer, die nur eine Aktion erwarten.
    """
    calls, display = extract_tool_calls(text)
    return (calls[0] if calls else None), display
