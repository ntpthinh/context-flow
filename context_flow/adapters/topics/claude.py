"""Claude-backed extractor (Opus 4.8) with structured output.

Extracts two things from a Q→A pair: a single keyword that best describes it, and a
short text describing the question.
"""

from __future__ import annotations

import json

from ...application.ports import TopicExtractor
from ...domain.entities import Topic

_SYSTEM = (
    "You label developer conversations for a knowledge graph. Given one question and the "
    "assistant's answer, extract exactly two things: (1) a short topic label of three to "
    "six words naming what the exchange is about, considering BOTH the question and the "
    "answer (a noun phrase, not a sentence, no trailing punctuation); and (2) a short "
    "one-sentence description of the question. Respond only with the structured object."
)

_SCHEMA = {
    "type": "object",
    "properties": {
        "keyword": {
            "type": "string",
            "description": "Short topic label, 3-6 words, naming the exchange (question + answer)",
        },
        "description": {
            "type": "string",
            "description": "A short one-sentence description of the question",
        },
    },
    "required": ["keyword", "description"],
    "additionalProperties": False,
}

_MAX_CHARS = 6000


class ClaudeTopicExtractor(TopicExtractor):
    def __init__(self, model: str) -> None:
        self._model = model
        self._client = None  # built on first use so the read-only viewer needs no key

    def _get_client(self):
        if self._client is None:
            import anthropic  # lazy: keyword path needs no SDK

            self._client = anthropic.Anthropic()  # raises if ANTHROPIC_API_KEY is unset
        return self._client

    def extract(self, question: str, answer: str) -> Topic:
        prompt = (
            f"<question>\n{question[:_MAX_CHARS]}\n</question>\n\n"
            f"<answer>\n{answer[:_MAX_CHARS]}\n</answer>"
        )
        response = self._get_client().messages.create(
            model=self._model,
            max_tokens=1024,
            system=_SYSTEM,
            thinking={"type": "adaptive"},
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": _SCHEMA}},
            messages=[{"role": "user", "content": prompt}],
        )
        text = next((b.text for b in response.content if b.type == "text"), "")
        data = json.loads(text)
        return Topic(
            keyword=data.get("keyword", "unclassified"),
            description=data.get("description", ""),
        )
