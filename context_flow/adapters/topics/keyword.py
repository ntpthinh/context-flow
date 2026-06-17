"""No-API extractor (offline fallback + tests).

Produces a single keyword (most frequent salient token) and a short description (first
line of the question).
"""

from __future__ import annotations

import re
from collections import Counter

from ...application.ports import TopicExtractor
from ...domain.entities import Topic

_STOPWORDS = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "but",
    "is",
    "are",
    "was",
    "were",
    "be",
    "to",
    "of",
    "in",
    "on",
    "for",
    "with",
    "as",
    "by",
    "at",
    "this",
    "that",
    "it",
    "i",
    "you",
    "we",
    "they",
    "how",
    "what",
    "why",
    "can",
    "do",
    "does",
    "would",
    "should",
    "will",
    "my",
    "me",
    "please",
    "help",
    "want",
    "need",
    "set",
    "up",
    "then",
    "there",
    "if",
    "so",
    "not",
    "no",
    "yes",
    "from",
    "your",
}


class KeywordTopicExtractor(TopicExtractor):
    def extract(self, question: str, answer: str) -> Topic:
        first_line = next((ln.strip() for ln in question.splitlines() if ln.strip()), "")
        description = first_line[:80] or "untitled"

        tokens = re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{2,}", f"{question} {answer}".lower())
        counts = Counter(t for t in tokens if t not in _STOPWORDS)
        keyword = (
            counts.most_common(1)[0][0] if counts else (description.split(" ")[0] or "untitled")
        )

        return Topic(keyword=keyword, description=description)
