"""No-API ADR drafter (offline fallback + tests).

Produces a usable starting draft without a model: a title from the question and the
decision seeded from the answer's first sentence. Crude by design — the Claude drafter
gives far better records; this keeps the "Save as ADR" prefill working offline and in
tests so the user still has fields to review and edit.
"""

from __future__ import annotations

import re

from ...application.ports import ADRDrafter
from ...domain.adr import ADRDraft

_TITLE_WORDS = 8


def _first_sentence(text: str, limit: int = 240) -> str:
    para = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    m = re.search(r"^(.+?[.!?])(\s|$)", para)
    sentence = (m.group(1) if m else para).strip()
    return sentence[:limit]


class KeywordADRDrafter(ADRDrafter):
    def draft(self, question: str, answer: str) -> ADRDraft:
        first_q = next((ln.strip() for ln in question.splitlines() if ln.strip()), "")
        title = " ".join(first_q.split()[:_TITLE_WORDS]) or "Decision"
        return ADRDraft(
            title=title,
            decision=_first_sentence(answer) or first_q,
            rationale="",
            status="accepted",
        )
