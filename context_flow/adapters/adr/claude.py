"""Claude-backed ADR drafter with structured output.

Reads one conversation turn (question + answer) and proposes a small decision record:
a title, the decision, and the rationale (why). The surrounding context is intentionally
left out of the prose — the ADR is linked back to this turn, so the conversation is the
context. Requires ``ANTHROPIC_API_KEY``; the client is built lazily so the read-only
viewer needs no key.
"""

from __future__ import annotations

import json

from ...application.ports import ADRDrafter
from ...domain.adr import ADR_STATUSES, ADRDraft

_SYSTEM = (
    "You write Architecture Decision Records (ADRs) from developer conversations. Given "
    "one question and the assistant's answer, identify the single most important decision "
    "that was finalized and capture it concisely. Return: (1) a short title (3-8 words, a "
    "noun phrase, no trailing punctuation); (2) the decision — one or two sentences stating "
    "what was decided; (3) the rationale — one or two sentences on why, including the key "
    "trade-off. Do not restate the whole conversation. Respond only with the structured object."
)

_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "Short title, 3-8 words"},
        "decision": {"type": "string", "description": "What was decided, 1-2 sentences"},
        "rationale": {"type": "string", "description": "Why it was decided, 1-2 sentences"},
        "status": {"type": "string", "enum": list(ADR_STATUSES)},
    },
    "required": ["title", "decision", "rationale"],
    "additionalProperties": False,
}

_MAX_CHARS = 6000


class ClaudeADRDrafter(ADRDrafter):
    def __init__(self, model: str) -> None:
        self._model = model
        self._client = None  # built on first use so the read-only viewer needs no key

    def _get_client(self):
        if self._client is None:
            import anthropic  # lazy: keyword path needs no SDK

            self._client = anthropic.Anthropic()  # raises if ANTHROPIC_API_KEY is unset
        return self._client

    def draft(self, question: str, answer: str) -> ADRDraft:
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
        status = data.get("status")
        return ADRDraft(
            title=data.get("title", ""),
            decision=data.get("decision", ""),
            rationale=data.get("rationale", ""),
            status=status if status in ADR_STATUSES else "accepted",
        )
