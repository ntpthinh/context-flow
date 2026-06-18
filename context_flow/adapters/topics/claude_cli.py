"""Claude CLI-backed extractor — no API key.

Shells out to the local ``claude`` binary (via :mod:`context_flow.adapters.cli_json`) to
label a Q→A pair, so topic extraction works when the Anthropic API key/SDK is unavailable.
This is the automatic fallback for the default ``claude`` extractor, and can also be forced
with ``CONTEXT_FLOW_EXTRACTOR=claude-cli``. Heavier than the SDK extractor — one subprocess
per turn.
"""

from __future__ import annotations

from ...application.ports import TopicExtractor
from ...domain.entities import Topic
from ..cli_json import run_claude_json

_PROMPT = (
    "Label this developer Q&A for a knowledge graph. Respond with ONLY a JSON object of "
    'the form {"keyword": "<3-6 word noun phrase naming the exchange, from BOTH question '
    'and answer>", "description": "<one-sentence description of the question>"} and nothing '
    "else.\n\n"
)
_MAX_CHARS = 6000


class ClaudeCliTopicExtractor(TopicExtractor):
    def __init__(self, model: str = "") -> None:
        self._model = model

    def extract(self, question: str, answer: str) -> Topic:
        prompt = (
            _PROMPT
            + f"<question>\n{question[:_MAX_CHARS]}\n</question>\n\n"
            + f"<answer>\n{answer[:_MAX_CHARS]}\n</answer>"
        )
        data = run_claude_json(prompt, self._model)
        return Topic(
            keyword=(data.get("keyword") or "unclassified"),
            description=(data.get("description") or ""),
        )
