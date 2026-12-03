"""§1.7 deterministic minimum — no-LLM floor for a kept conversation.

Ported from thothcraft-apps backend @ b08597ddf0c5
``utils/conversations/deterministic_minimum.py`` (MIT, Based Hardware
Contributors). Kept pure: same input → same output; the only clock is
``started_at``. The desktop client carries an equivalent Swift copy —
keep the algorithms in step.
"""

from __future__ import annotations

from datetime import datetime, timezone, tzinfo
from typing import Any, Iterable, List, Optional

TITLE_MAX_CHARS = 60
MINIMUM_CATEGORY = "other"
DEFAULT_SOURCE_LABEL = "Recording"

_SENTENCE_TERMINATORS = frozenset(".!?")


def transcript_text(segments: Iterable[Any]) -> str:
    """Flatten transcript segments (dicts or objects) into one string."""
    parts: List[str] = []
    for segment in segments:
        text = (segment.get("text") if isinstance(segment, dict)
                else getattr(segment, "text", "")) or ""
        text = text.strip()
        if text:
            parts.append(text)
    return " ".join(parts)


def first_sentence(text: str) -> str:
    """Everything up to and including the first ``.``/``!``/``?``, or all."""
    collapsed = " ".join((text or "").split())
    if not collapsed:
        return ""
    for index, character in enumerate(collapsed):
        if character in _SENTENCE_TERMINATORS:
            return collapsed[: index + 1]
    return collapsed


def truncate_on_word_boundary(text: str, max_chars: int = TITLE_MAX_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    head = text[:max_chars]
    boundary = head.rfind(" ")
    if boundary <= 0:
        return head
    return head[:boundary].rstrip()


def fallback_title(started_at: Optional[datetime], *,
                   source_label: str = DEFAULT_SOURCE_LABEL,
                   tz_name: Optional[str] = None) -> str:
    """``"Recording · 3:14 PM"`` — the empty-transcript title."""
    label = (source_label or "").strip() or DEFAULT_SOURCE_LABEL
    moment = started_at
    if moment is None:
        return label
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    zone = _resolve_zone(tz_name)
    if zone is not None:
        moment = moment.astimezone(zone)
    rendered = moment.strftime("%I:%M %p").lstrip("0")
    return f"{label} · {rendered}"


def _resolve_zone(tz_name: Optional[str]) -> Optional[tzinfo]:
    if not tz_name:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(tz_name)
    except Exception:
        return None


def deterministic_minimum_title(segments: Iterable[Any], *,
                                started_at: Optional[datetime] = None,
                                source_label: str = DEFAULT_SOURCE_LABEL,
                                tz_name: Optional[str] = None) -> str:
    """§1.7's title. Never empty — an empty title marks a conversation discarded."""
    sentence = first_sentence(transcript_text(segments))
    if sentence:
        return truncate_on_word_boundary(sentence)
    return fallback_title(started_at, source_label=source_label, tz_name=tz_name)
