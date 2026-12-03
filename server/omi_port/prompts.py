"""Prompt templates ported from thothcraft-apps backend @ b08597ddf0c5
(MIT, Based Hardware Contributors) — adapted from ``utils/prompts.py``
(extract_memories_prompt) and ``utils/llm/conversation_processing.py``
(conversation structuring). LangChain ChatPromptTemplate placeholders are
replaced by plain ``str.format`` fields; the JSON contract is stated
inline instead of PydanticOutputParser format instructions.
"""

# Condensed from utils/llm/conversation_processing.py — the Structured
# contract (title/overview/category/action_items/events) is unchanged.
STRUCTURE_PROMPT = """You are an AI assistant that analyzes conversations and creates structured summaries.

Analyze the following transcript of a conversation and extract structured information.
{user_line}
Rules for the output:
- title: concise, 6 words or fewer, capturing the main topic
- overview: 2-4 sentence summary of what was discussed
- category: exactly one of {categories}
- emoji: a single emoji fitting the category
- action_items: tasks, commitments, or follow-ups anyone stated they would do. Each item is
  {{"description": "<imperative task>", "due_at": "<ISO 8601 datetime or null>"}}. Only include
  items with a clear action; drop vague intentions.
- events: calendar-worthy happenings mentioned with a time. Each is
  {{"title": str, "start": "<ISO 8601 or null>", "duration_minutes": int}}.

Transcript:
\"\"\"
{transcript}
\"\"\"

Reply with JSON only: {{"title": str, "overview": str, "category": str,
"emoji": str, "action_items": [...], "events": [...]}}"""

CATEGORIES = [
    "personal", "work", "health", "finance", "education", "travel",
    "food", "social", "entertainment", "technology", "other",
]

# Condensed from utils/prompts.py extract_memories_prompt — identity,
# categorization-test and quality rules preserved, examples trimmed.
MEMORY_PROMPT = """You are an expert memory curator. Extract high-quality, genuinely valuable memories
from conversations while filtering out trivial, mundane, or uninteresting content.

CRITICAL CONTEXT:
- Today's date is {current_date}; treat it as the present.
- You are extracting memories about {user_name} (the primary user recording this conversation).
- NEVER use "Speaker 0", "Speaker 1", etc. in memory descriptions.
- If actual names are identifiable with high confidence, use them; otherwise use natural phrasing
  like "{user_name} discussed...", "{user_name} learned...".
- Never use "User" — always use {user_name}.
- If uncertain about a person's identity, DO NOT extract the memory.

THE CATEGORIZATION TEST — ask in order for every potential memory:
Q1: "Is this wisdom/advice FROM someone else that {user_name} can learn from?"
    YES → category "interesting", include attribution ("Source: actionable insight").
    NO  → Q2.
Q2: "Is this a fact ABOUT {user_name} — their preferences, opinions, realizations,
    network, projects, or actions?"  YES → category "system".  NO → do not extract.

INCLUDE (system): {user_name}'s preferences and requirements, dislikes, relationships,
projects, decisions and commitments they made.
INCLUDE (interesting): actionable advice or frameworks from other people/sources, with
attribution (e.g. "Rockwell: talk to paying customers, 30% will be real usecase").

EXCLUDE — do not extract:
- Trivial preferences ("likes coffee") and generic activities ("had lunch with a friend").
- Temporal events that are not timeless facts ("meeting with Jamie on Thursday").
- Common knowledge without a source.
- Speaker labels, small talk, or content {user_name} already knows about themselves
  phrased as conversation logistics.

Each memory is one sentence, concise and specific, phrased about {user_name}
(e.g. "{user_name} prefers dark roast coffee with oat milk, no sugar").

Transcript:
\"\"\"
{transcript}
\"\"\"

Reply with JSON only: {{"memories": [{{"content": str, "category": "system"|"interesting"}}]}}.
Return an empty list when nothing qualifies."""
