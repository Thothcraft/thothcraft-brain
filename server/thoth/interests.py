"""Search authorized, owner-local observations. Never fetch a URL found in a page."""
import re


def matches(interests, evidence):
    hits = []
    for topic in interests:
        terms = set(re.findall(r"\w+", topic.casefold()))
        if not terms:
            continue
        for item in evidence:
            content = item.get("content", "")
            if terms.issubset(set(re.findall(r"\w+", content.casefold()))):
                hits.append({"topic": topic, "source_id": item["id"], "excerpt": content[:300]})
                break
    return hits[:12]
