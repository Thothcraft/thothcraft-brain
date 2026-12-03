"""Omi conversation/memory processing ported to the edge brain (OMI-F4).

Ported from Thothcraft/thothcraft-apps ``backend/`` @ b08597ddf0c5
(MIT License, Copyright (c) 2024 Based Hardware Contributors) — prompt
text in ``prompts.py`` is adapted from ``utils/prompts.py`` and
``utils/llm/conversation_processing.py``; ``minimum.py`` ports
``utils/conversations/deterministic_minimum.py`` (the §1.7 deterministic
minimum, kept in step with the desktop client's copy).

Differences vs upstream: Firestore/Pinecone/Typesense are replaced by the
brain's ``app_doc`` JSON store (D6 single authority) and LLM calls go
through one OpenAI-compatible chat-completions endpoint (LiteLLM on the
edge compose stack, ``LLM_BASE_URL``/``LLM_MODEL``); when no model is
configured the deterministic minimum plus the heuristic extractor run
instead, so capture → structure never hard-fails offline.
"""
