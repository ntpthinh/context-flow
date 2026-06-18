"""Claude CLI-backed ADR drafter — no API key.

Mirrors :class:`ClaudeADRDrafter` but shells out to the local ``claude`` binary (via
:mod:`context_flow.adapters.cli_json`) instead of the Anthropic SDK, so the "Save as ADR"
prefill works when the API key/SDK isn't available. The automatic fallback for the default
drafter.
"""

from __future__ import annotations

from ...application.ports import ADRDrafter
from ...domain.adr import ADR_STATUSES, ADRDraft
from ..cli_json import run_claude_json

_PROMPT = (
    "Write an Architecture Decision Record (ADR) from this developer Q&A. Identify the "
    "single most important decision that was finalized. Respond with ONLY a JSON object of "
    'the form {"title": "<3-8 word noun phrase>", "decision": "<what was decided, 1-2 '
    'sentences>", "rationale": "<why, including the key trade-off, 1-2 sentences>", '
    '"status": "accepted"} and nothing else. Do not restate the whole conversation.\n\n'
)
_MAX_CHARS = 6000


class ClaudeCliADRDrafter(ADRDrafter):
    def __init__(self, model: str = "") -> None:
        self._model = model

    def draft(self, question: str, answer: str) -> ADRDraft:
        prompt = (
            _PROMPT
            + f"<question>\n{question[:_MAX_CHARS]}\n</question>\n\n"
            + f"<answer>\n{answer[:_MAX_CHARS]}\n</answer>"
        )
        data = run_claude_json(prompt, self._model)
        status = data.get("status")
        return ADRDraft(
            title=data.get("title", ""),
            decision=data.get("decision", ""),
            rationale=data.get("rationale", ""),
            status=status if status in ADR_STATUSES else "accepted",
        )
