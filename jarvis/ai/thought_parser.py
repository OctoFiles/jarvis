"""Parsing von Denkprozessen (Chain-of-Thought / Reasoning) der Modelle.

Unterstuetzt die gaengigen Formate lokaler Reasoning-Modelle:

- `<thinking>...</thinking>`            (Qwen-3-Stil)
- `<reasoning>...</reasoning>`          (alternatives Tag)
- `[thinking] ... [/thinking]`
- `/think ... /end`  (Ollama/Qwen-Kurzform)
- OpenAI-kompatibel: `reasoning_content` im Nachrichtenobjekt (z.B. bei
  DeepSeek R1 über LM Studio / Ollama) - wird separat uebergeben.
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

_THINK_BLOCK_RE = re.compile(
    r"(?:<thinking>|<reasoning>|<Thought>|\x3cthink\x3e)\s*(.*?)\s*"
    r"(?:</thinking>|</reasoning>|</Thought>|\x3c/think\x3e)",
    re.DOTALL | re.IGNORECASE,
)
_THINK_ALT_RE = re.compile(
    r"(?:\[thinking\]|\[reasoning\])\s*(.*?)\s*(?:\[/thinking\]|\[/reasoning\])",
    re.DOTALL | re.IGNORECASE,
)
_THINK_LLAMA_RE = re.compile(r"(?:/(?:think|reasoning))\b\s*(.*?)\s*/(?:end|think)", re.DOTALL | re.IGNORECASE)

_OPEN_THINK_RE = re.compile(
    r"(?:<thinking>|<reasoning>|<Thought>|\x3cthink\x3e|\[thinking\]|\[reasoning\])\s*.*$",
    re.DOTALL | re.IGNORECASE,
)

# Uebrig gebliebene, einzelne Denk-Tags (z.B. nur ein schliessendes Tag).
_ORPHAN_TAG_RE = re.compile(
    r"</?(?:thinking|reasoning|thought|think)>|\[/?(?:thinking|reasoning)\]",
    re.IGNORECASE,
)

_REASONING_HINTS = (
    "think", "thought", "reasoning", "let me", "wait", "hmm", "i need",
    "i should", "ich muss", "lass mich", "denk", "ueberleg", "überleg",
    "erstmal", "moment mal", "pruef", "prüf", "schau ich", "check",
)


def _has_reasoning_hint(text: str) -> bool:
    low = (text or "").lower()
    return any(h in low for h in _REASONING_HINTS)

# DeepSeek-R1-Stil: "..." block am Anfang markiert den Denkblock.
_DEEPSEEK_BLOCK_RE = re.compile(r"^\s*/?think(?:ing)?\s*\n(.*?)\n\s*/?(?:think|end)\b", re.DOTALL | re.IGNORECASE)


def extract_reasoning(message: dict) -> str:
    """Liest 'reasoning_content' / 'reasoning' aus einem OpenAI-Nachrichtenobjekt."""
    if not isinstance(message, dict):
        return ""
    for field in ("reasoning_content", "reasoning", "thought"):
        value = message.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def split_reasoning(text: str) -> Tuple[str, str]:
    """Trennt eine Modellantwort in (thought_process, final_response).

    Entfernt explizite Thinking-Tags aus dem Text und gibt den Denkprozess
    separat zurueck. Taucht kein Denk-Tag auf, ist der ganze Text final.
    """
    if not text:
        return "", ""
    thoughts: List[str] = []
    remaining = text

    for pattern, flags in (
        (_THINK_BLOCK_RE, 0),
        (_THINK_ALT_RE, 0),
        (_THINK_LLAMA_RE, 0),
    ):
        parts = []
        last = 0
        for m in re.finditer(pattern, remaining, flags):
            inner = (m.group(1) or "").strip()
            if inner:
                thoughts.append(inner)
            parts.append(remaining[last : m.start()])
            last = m.end()
        parts.append(remaining[last:])
        remaining = "".join(parts)

    # DeepSeek-R1: erster "...\n..."-Block ist der Denkprozess.
    m = _DEEPSEEK_BLOCK_RE.match(remaining)
    if m:
        thoughts.append(m.group(1).strip())
        remaining = remaining[m.end():]
    elif not thoughts:
        stripped = remaining.lstrip()
        if stripped.startswith("..."):
            sep = stripped.find("...", 2)
            if sep != -1 and _has_reasoning_hint(stripped[3:sep]):
                thoughts.append(stripped[3:sep].strip())
                remaining = stripped[sep + 3:].strip()

    m_open = _OPEN_THINK_RE.search(remaining)
    if m_open:
        inner = re.sub(
            r"^(?:<thinking>|<reasoning>|<Thought>|\x3cthink\x3e|\[thinking\]|\[reasoning\])",
            "",
            m_open.group(0),
            flags=re.IGNORECASE,
        ).strip()
        if inner:
            thoughts.append(inner)
        remaining = remaining[: m_open.start()]

    remaining = _ORPHAN_TAG_RE.sub(" ", remaining)
    remaining = remaining.strip()
    thought = "\n\n".join(p for p in thoughts if p.strip())
    return thought, remaining


def clean_final(text: str) -> str:
    """Entfernt uebrig gebliebene Denk-Tags aus einer finalen Antwort."""
    text = text or ""
    text = _THINK_BLOCK_RE.sub(" ", text)
    text = _THINK_ALT_RE.sub(" ", text)
    text = _THINK_LLAMA_RE.sub(" ", text)
    text = _DEEPSEEK_BLOCK_RE.sub(" ", text)
    text = _OPEN_THINK_RE.sub(" ", text)
    text = _ORPHAN_TAG_RE.sub(" ", text)
    return text.strip()


def has_reasoning(text: str) -> bool:
    if not text:
        return False
    for pattern, flags in (
        (_THINK_BLOCK_RE, 0),
        (_THINK_ALT_RE, 0),
        (_THINK_LLAMA_RE, 0),
        (_OPEN_THINK_RE, 0),
    ):
        if re.search(pattern, text, flags):
            return True
    return bool(_DEEPSEEK_BLOCK_RE.match(text)) or bool(_ORPHAN_TAG_RE.search(text))