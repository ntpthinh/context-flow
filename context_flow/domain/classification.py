"""Classify a prompt's origin so command/system turns can be filtered from the graph.

Claude Code records slash-commands and injected context as ``user`` text events wrapped
in tags like ``<command-name>/model</command-name>`` or ``<local-command-caveat>…``. It
also writes synthetic markers such as ``[Request interrupted by user]`` when a turn is
cut short. None of these are real dialogue, so we tag them ``command`` and let the read
API filter them out of the default ``conversation`` view.
"""

from __future__ import annotations

import re

_COMMAND_TAG = re.compile(
    r"^\s*<(command-name|command-message|command-args|"
    r"local-command-stdout|local-command-stderr|local-command-caveat)[ >]"
)
_NOISE = re.compile(r"^\s*(\[Request (interrupted|cancelled)|API Error|Caveat:)")


def classify_origin(question: str) -> str:
    """Return ``"command"`` for slash-command / injected-system / synthetic turns."""
    q = question or ""
    if _COMMAND_TAG.match(q) or _NOISE.match(q):
        return "command"
    first = q.strip().splitlines()[0] if q.strip() else ""
    if first.startswith("/") and " " not in first and len(first) > 1:
        return "command"
    return "user"
