"""Read-only workers. Untrusted model proposals never become shell or coding tasks."""
import json
import math
import time
import hashlib
import re
from .interests import matches

READ_ONLY = frozenset({"timeline", "files", "interests", "embeddings"})


def embed(text):
    # Offline lexical feature hashing; no embedding service or data export.
    vector = [0] * 256
    for word in re.findall(r"\w+", text.lower()):
        vector[hashlib.sha256(word.encode()).digest()[0]] += 1
    norm = math.sqrt(sum(x*x for x in vector)) or 1
    return [x/norm for x in vector]


def work(plugin, prompt, evidence, interests):
    if plugin == "timeline":
        result = evidence[:12]
    elif plugin == "files":
        result = [row for row in evidence if row["kind"] in ("file", "note", "note.pin")][:12]
    elif plugin == "interests":
        result = matches(interests, evidence)
    elif plugin == "embeddings":
        query = embed(prompt)
        def score(row):
            return sum(a*b for a, b in zip(query, embed(row["content"])))
        result = sorted(evidence, key=score, reverse=True)[:5]
    else:
        raise ValueError("Unsupported worker")
    return json.dumps(result, ensure_ascii=False)[:8000]
