"""Classify a prompt's origin so command/system turns can be filtered from the graph.

Claude Code records slash-commands and injected context as ``user`` text events wrapped
in tags like ``<command-name>/model</command-name>`` or ``<local-command-caveat>…``.
These aren't real dialogue, so we tag them ``command`` and let the read API filter them.
"""

from __future__ import annotations

import re

_COMMAND_TAG = re.compile(
    r"^\s*<(command-name|command-message|command-args|"
    r"local-command-stdout|local-command-stderr|local-command-caveat)[ >]"
)


def classify_origin(question: str) -> str:
    """Return ``"command"`` for slash-command / injected-system turns, else ``"user"``."""
    q = question or ""
    if _COMMAND_TAG.match(q):
        return "command"
    first = q.strip().splitlines()[0] if q.strip() else ""
    if first.startswith("/") and " " not in first and len(first) > 1:
        return "command"
    return "user"
