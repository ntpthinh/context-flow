"""Claude-CLI-backed extractor — drives the local ``claude`` CLI (Claude Code).

Unlike :class:`ClaudeTopicExtractor` (which uses the Anthropic SDK and needs
``ANTHROPIC_API_KEY``), this shells out to ``claude -p`` so topic extraction works wherever
Claude Code is installed — no API key required. The container prefers the SDK, then this,
then the keyword fallback, so node names are as good as the environment allows.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess

from ...application.ports import TopicExtractor
from ...domain.entities import Topic

_MAX_CHARS = 6000
_TIMEOUT_S = 120
_JSON_OBJ = re.compile(r"\{.*\}", re.S)
_PROMPT = (
    "Label this developer Q&A for a knowledge graph, considering BOTH the question and the "
    "answer. Reply with ONLY a JSON object "
    '{{"keyword": "<3-6 word topic label, a noun phrase, no trailing punctuation>", '
    '"description": "<one short sentence describing the question>"}} and nothing else.\n\n'
    "<question>\n{question}\n</question>\n\n<answer>\n{answer}\n</answer>"
)


class ClaudeCliTopicExtractor(TopicExtractor):
    def __init__(self, model: str) -> None:
        self._claude = shutil.which("claude")
        if not self._claude:
            raise RuntimeError("`claude` CLI not found on PATH")
        self._model = model

    def extract(self, question: str, answer: str) -> Topic:
        prompt = _PROMPT.format(
            question=question[:_MAX_CHARS], answer=answer[:_MAX_CHARS]
        )
        try:
            proc = subprocess.run(
                [self._claude, "-p", prompt, "--model", self._model],
                capture_output=True,
                text=True,
                timeout=_TIMEOUT_S,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:  # pragma: no cover - env-specific
            raise RuntimeError(f"claude CLI invocation failed: {exc}") from exc

        match = _JSON_OBJ.search(proc.stdout or "")
        if not match:
            raise RuntimeError(f"no JSON object in claude output: {(proc.stdout or '')[:120]!r}")
        data = json.loads(match.group(0))
        return Topic(
            keyword=data.get("keyword", "unclassified"),
            description=data.get("description", ""),
        )
