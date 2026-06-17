"""Heuristic KB-entity recognition — pure, dependency-free.

Recognises likely schema / service / api references inside ``code spans`` so the graph
gains *seed* (unlinked) KB nodes without an LLM call. A later "grounding" pass can
promote a seed node to ``linked`` once the real KB object is fetched.

This is intentionally conservative: only backticked tokens that match a clear shape are
classified, everything else is ignored.
"""

from __future__ import annotations

import re

_CODE_SPAN = re.compile(r"`([^`\n]{2,60})`")
_API = re.compile(r"^(?:[A-Z][A-Za-z0-9]+\.[A-Za-z][A-Za-z0-9]+|[A-Za-z0-9_]+\(\))$")
_HTTP = re.compile(r"^(?:GET|POST|PUT|DELETE|PATCH)\s+/")
_SERVICE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)+$")
_SERVICE_HINT = re.compile(r"(svc|service|sync|infra|datastore|kafka|rms|tooling|gateway)")
_SCHEMA = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$")


def classify_token(token: str) -> str | None:
    """Guess a KB NodeType (``api``/``service``/``schema``) for a token, or None."""
    t = (token or "").strip()
    if not t:
        return None
    if _API.match(t) or _HTTP.match(t):
        return "api"
    if _SERVICE.match(t) and _SERVICE_HINT.search(t):
        return "service"
    if _SCHEMA.match(t) or t.endswith(tuple(f"_v{d}" for d in range(10))):
        return "schema"
    return None


def extract_seed_entities(*texts: str) -> list[tuple[str, str]]:
    """Return de-duplicated ``(label, node_type)`` pairs found in backticked tokens."""
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for text in texts:
        for match in _CODE_SPAN.finditer(text or ""):
            token = match.group(1).strip()
            node_type = classify_token(token)
            if node_type and token.lower() not in seen:
                seen.add(token.lower())
                out.append((token, node_type))
    return out
