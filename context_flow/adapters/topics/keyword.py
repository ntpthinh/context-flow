"""No-API extractor (offline fallback + tests).

Produces a short topic label of a few salient words (drawn from the question, in order)
and a one-line description. Crude by design — the Claude SDK/CLI extractors give better
labels; this keeps capture working offline and in tests.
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


_LABEL_WORDS = 5


class KeywordTopicExtractor(TopicExtractor):
    def extract(self, question: str, answer: str) -> Topic:
        first_line = next((ln.strip() for ln in question.splitlines() if ln.strip()), "")
        description = first_line[:80] or "untitled"

        # several-word label: salient question words in order, most-frequent ones first
        q_tokens = re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{2,}", question.lower())
        counts = Counter(t for t in q_tokens if t not in _STOPWORDS)
        seen: set[str] = set()
        ordered = [t for t in q_tokens if t in counts and not (t in seen or seen.add(t))]
        ordered.sort(key=lambda t: (-counts[t], q_tokens.index(t)))
        label_words = ordered[:_LABEL_WORDS]
        if not label_words:
            label_words = first_line.split()[:_LABEL_WORDS]
        keyword = " ".join(label_words) or "untitled"

        return Topic(keyword=keyword, description=description)
