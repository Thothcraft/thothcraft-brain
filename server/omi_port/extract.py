"""Conversation structuring + memory extraction (OMI-F4).

LLM path: one OpenAI-compatible chat-completions endpoint — the edge
compose stack's LiteLLM (``LLM_BASE_URL``/``LLM_MODEL``/``LLM_API_KEY``),
falling back to plain ``OPENAI_API_KEY`` when set. With no model
configured the deterministic minimum + heuristic extractor run instead:
a kept conversation always lands structured, and extraction output is
provenance-stamped either way.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from server.omi_port import minimum, prompts

logger = logging.getLogger(__name__)


# -- LLM plumbing ---------------------------------------------------------------

def _llm_configured() -> bool:
    return bool(os.getenv("LLM_BASE_URL") or os.getenv("OPENAI_API_KEY"))


def llm_chat_json(prompt: str, *, model_env: str = "LLM_MODEL",
                  temperature: float = 0.2) -> Optional[Dict[str, Any]]:
    """One chat completion expected to answer with a JSON object.

    Returns ``None`` (caller falls back) when no endpoint is configured,
    the client library is absent, the call fails, or the reply is not a
    JSON object — an unparseable model answer is a degraded lane, not a
    request failure.
    """
    base_url = os.getenv("LLM_BASE_URL")
    api_key = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or "sk-local"
    if not base_url and not os.getenv("OPENAI_API_KEY"):
        return None
    try:
        from openai import OpenAI
    except ImportError:
        return None
    client = OpenAI(base_url=base_url or None, api_key=api_key, timeout=60)
    model = os.getenv(model_env, "local/chat")
    try:
        resp = client.chat.completions.create(
            model=model, temperature=temperature,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"})
    except Exception as exc:
        try:  # providers that reject response_format
            resp = client.chat.completions.create(
                model=model, temperature=temperature,
                messages=[{"role": "user", "content": prompt}])
        except Exception:
            logger.info("omi_port llm call failed (%s); using deterministic lane", exc)
            return None
    raw = (resp.choices[0].message.content or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.S).strip()
    try:
        obj = json.loads(raw)
    except ValueError:
        m = re.search(r"\{.*\}", raw, re.S)
        try:
            obj = json.loads(m.group(0)) if m else None
        except ValueError:
            obj = None
    return obj if isinstance(obj, dict) else None


# -- deterministic extraction ---------------------------------------------------
#
# Heuristic floor for the no-model lane. Conservative on purpose: only
# first-person statements with a clear cue become memories, and only
# explicit intention markers become action items — a missed candidate is
# cheaper than a wrong memory.

_ACTION_CUES = [
    r"remind me to\b",
    r"(?:don't|do not|dont) forget to\b",
    r"\bi (?:need|have|got) to\b",
    r"\bi should\b",
    r"\bi must\b",
    r"\bwe (?:need|have) to\b",
    r"\bwe should\b",
    r"\blet's\b",
]
_ACTION_RE = re.compile("|".join(f"(?:{c})" for c in _ACTION_CUES), re.I)

_DISCOURSE_RE = re.compile(
    r"^(?:also|and|so|well|ok(?:ay)?|actually|anyway|then|plus|oh)\s*,?\s*", re.I)

_MEMORY_CUES = [
    (re.compile(r"\bi prefer (.+)", re.I), "prefers"),
    (re.compile(r"\bi (?:really )?(?:like|love|enjoy) (.+)", re.I), "likes"),
    (re.compile(r"\bi (?:really )?(?:hate|dislike|can't stand|cannot stand) (.+)", re.I),
     "dislikes"),
]
_POSSESSIVE_RE = re.compile(r"\bmy (.+?) (?:is|are) (.+)", re.I)


def _sentences(segments: Iterable[Dict[str, Any]]) -> List[str]:
    text = minimum.transcript_text(segments)
    out = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    return out


def _first_person_out(sentence: str) -> str:
    return re.sub(r"\bmy\b", "their", re.sub(r"\bI\b", "they", sentence))


def heuristic_action_items(segments: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for sentence in _sentences(segments):
        m = _ACTION_RE.search(sentence)
        if not m:
            continue
        task = sentence[m.end():].strip().rstrip(".!?").strip()
        task = _DISCOURSE_RE.sub("", task)
        if len(task.split()) < 2:
            continue
        description = task[0].upper() + task[1:]
        items.append({"description": description, "due_at": None, "completed": False})
    return items


def heuristic_memories(segments: Iterable[Dict[str, Any]],
                       user_name: str) -> List[Dict[str, str]]:
    found: List[Dict[str, str]] = []
    for sentence in _sentences(segments):
        clean = _DISCOURSE_RE.sub("", sentence.strip().rstrip(".!?"))
        body = _DISCOURSE_RE.sub("", clean)  # cue sits after the second marker too
        content: Optional[str] = None
        for rx, verb in _MEMORY_CUES:
            m = rx.search(body)
            if m:
                fact = _DISCOURSE_RE.sub("", m.group(1).strip())
                fact = re.sub(r"\bmy\b", "their", fact)
                if len(fact.split()) >= 2:
                    content = f"{user_name} {verb} {fact}"
                break
        if content is None:
            m = _POSSESSIVE_RE.search(body)
            if m and len(m.group(2).split()) >= 1:
                content = f"{user_name}'s {m.group(1)} is {m.group(2)}"
        if content:
            found.append({"content": content, "category": "system"})
    return found


# -- structuring -----------------------------------------------------------------

def _valid_action_items(raw: Any) -> List[Dict[str, Any]]:
    out = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and str(item.get("description") or "").strip():
            out.append({"description": str(item["description"]).strip(),
                        "due_at": item.get("due_at"), "completed": bool(item.get("completed", False))})
        elif isinstance(item, str) and item.strip():
            out.append({"description": item.strip(), "due_at": None, "completed": False})
    return out


def structure_from_segments(segments: List[Dict[str, Any]],
                            *, user_name: str, tz_name: Optional[str] = None,
                            source_label: str = minimum.DEFAULT_SOURCE_LABEL) -> Dict[str, Any]:
    """Transcript segments → Structured dict. LLM first, deterministic floor."""
    transcript = minimum.transcript_text(segments)
    if _llm_configured() and transcript:
        obj = llm_chat_json(prompts.STRUCTURE_PROMPT.format(
            user_line=f"The person recording is {user_name}." if user_name else "",
            categories="|".join(prompts.CATEGORIES), transcript=transcript))
        if obj and str(obj.get("title") or "").strip():
            return {
                "title": str(obj["title"]).strip(),
                "overview": str(obj.get("overview") or transcript[:400]).strip(),
                "category": str(obj.get("category") or minimum.MINIMUM_CATEGORY),
                "emoji": str(obj.get("emoji") or ""),
                "action_items": _valid_action_items(obj.get("action_items")),
                "events": [e for e in (obj.get("events") or []) if isinstance(e, dict)],
                "title_provenance": "model",
            }
    started = datetime.now(timezone.utc)
    return {
        "title": minimum.deterministic_minimum_title(
            segments, started_at=started, source_label=source_label),
        "overview": transcript[:400] or "",
        "category": minimum.MINIMUM_CATEGORY,
        "emoji": "",
        "action_items": heuristic_action_items(segments),
        "events": [],
        "title_provenance": "server_minimum",
    }


def extract_memories(segments: List[Dict[str, Any]],
                     *, user_name: str) -> List[Dict[str, str]]:
    """Transcript segments → memory candidates (D6 proposals, not silent writes)."""
    transcript = minimum.transcript_text(segments)
    if not transcript:
        return []
    if _llm_configured():
        obj = llm_chat_json(prompts.MEMORY_PROMPT.format(
            current_date=datetime.now(timezone.utc).date().isoformat(),
            user_name=user_name or "the user", transcript=transcript))
        if obj is not None:
            out = []
            for m in obj.get("memories") or []:
                if isinstance(m, dict) and str(m.get("content") or "").strip():
                    out.append({"content": str(m["content"]).strip(),
                                "category": str(m.get("category") or "system")})
                elif isinstance(m, str) and m.strip():
                    out.append({"content": m.strip(), "category": "system"})
            return out
    return heuristic_memories(segments, user_name or "the user")


# -- chat grounding retrieval ------------------------------------------------------

_STOPWORDS = frozenset(
    "the a an and or of to in on for at by with is are was were be been it its "
    "this that these those i you he she we they me him her us them my your his "
    "our their who what when where which how why do does did can could will "
    "would should not no yes".split())


def _doc_snippets(kind: str, doc: Dict[str, Any]) -> List[str]:
    if kind == "conversation":
        out = [str(doc.get("structured", {}).get("overview") or "")]
        out += [str(s.get("text") or "") for s in doc.get("transcript_segments") or []
                if isinstance(s, dict)]
        return [s for s in out if s.strip()]
    if kind == "memory":
        c = str(doc.get("content") or doc.get("text") or "")
        return [c] if c.strip() else []
    if kind == "action_item":
        d = str(doc.get("description") or "")
        return [d] if d.strip() else []
    return []


def retrieve_snippets(docs: Iterable[Dict[str, Any]], query: str,
                      limit: int = 4) -> List[str]:
    """Score stored doc snippets by query-term overlap; highest first."""
    terms = {t for t in re.findall(r"[a-z0-9']+", (query or "").lower())
             if t not in _STOPWORDS and len(t) > 2}
    if not terms:
        return []
    scored = []
    for kind, body in docs:
        for snippet in _doc_snippets(kind, body):
            low = snippet.lower()
            hits = sum(1 for t in terms if t in low)
            if hits:
                scored.append((hits, len(snippet), snippet))
    scored.sort(key=lambda s: (-s[0], s[1]))
    return [s for _, _, s in scored[:limit]]
