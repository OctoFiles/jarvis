"""Zentrale Rechte-Stufen fuer alle Quellen.

Die Einstellung ``permission_max_tier`` (1 = nur lesen, 2 = aendern,
3 = alles) gilt fuer ALLE Quellen. Die frueheren Remote-Grenzen
(``remote_*_max_tier``) bleiben als zusaetzliche Obergrenze fuer web,
telegram und satellite erhalten. Eine Bestaetigung hebt eine gesperrte
Stufe niemals auf.
"""
from __future__ import annotations

TIER_READ = 1
TIER_MODIFY = 2
TIER_DESTRUCTIVE = 3

REMOTE_SOURCES = ("web", "telegram", "satellite")
KNOWN_SOURCES = ("gui", "call") + REMOTE_SOURCES

TIER_LABELS = {
    TIER_READ: "nur lesen",
    TIER_MODIFY: "aendern",
    TIER_DESTRUCTIVE: "alles (volle Rechte)",
}

_REMOTE_KEYS = {
    "web": "remote_web_max_tier",
    "telegram": "remote_telegram_max_tier",
    "satellite": "remote_satellite_max_tier",
}


def normalize_tier(value, default: int = TIER_DESTRUCTIVE) -> int:
    try:
        tier = int(value)
    except (TypeError, ValueError):
        tier = int(default)
    return max(TIER_READ, min(TIER_DESTRUCTIVE, tier))


def tier_label(tier: int) -> str:
    return TIER_LABELS.get(normalize_tier(tier), TIER_LABELS[TIER_DESTRUCTIVE])


def global_tier_limit(settings) -> int:
    """Zentrale Rechte-Einstellung (gilt fuer jede Quelle)."""
    raw = getattr(settings, "permission_max_tier", TIER_DESTRUCTIVE)
    return normalize_tier(raw, TIER_DESTRUCTIVE)


def remote_tier_limit(settings, source: str) -> int:
    key = _REMOTE_KEYS.get((source or "").strip().lower())
    if key is None:
        return TIER_DESTRUCTIVE
    return normalize_tier(getattr(settings, key, TIER_DESTRUCTIVE),
                          TIER_DESTRUCTIVE)


def effective_tier_limit(settings, source: str) -> int:
    """Hoechste erlaubte Stufe fuer eine Quelle (ohne Bestaetigungs-Ausnahme)."""
    src = (source or "").strip().lower()
    if src not in KNOWN_SOURCES:
        return TIER_READ
    limit = global_tier_limit(settings)
    if src in REMOTE_SOURCES:
        limit = min(limit, remote_tier_limit(settings, src))
    return limit


def allowed_tiers_text(limit: int) -> str:
    limit = normalize_tier(limit)
    if limit == TIER_READ:
        return "nur Stufe 1 (Lesen)"
    if limit == TIER_MODIFY:
        return "Stufen 1-2 (Lesen und Aendern)"
    return "Stufen 1-3 (alles)"


def permission_denied_message(settings, tier: int, source: str) -> str:
    tier = normalize_tier(tier)
    src = (source or "").strip().lower() or "unbekannt"
    limit = effective_tier_limit(settings, src)
    return (
        f"Diese Aktion (Stufe {tier} - {tier_label(tier)}) ist gesperrt: "
        "Die Einstellung 'Jarvis-Rechte' erlaubt fuer "
        f"'{src}' derzeit {allowed_tiers_text(limit)}. "
        "Erhoehe die Stufe in den Einstellungen unter 'Rechte', "
        "falls du das erlauben willst."
    )
