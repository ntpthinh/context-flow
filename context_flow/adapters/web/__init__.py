"""Static web assets — the read-only graph viewer served by the HTTP entrypoint.

The package is a passive backend; this adapter just serves a single-page UI that reads
the existing JSON API (`/sessions`, `/graph`, `/sessions/<id>/graph`, `/nodes/<id>/source`)
and renders the node/edge graph. Layout lives entirely client-side, per the frontend
contract.
"""

from __future__ import annotations

from pathlib import Path

_DIR = Path(__file__).parent
_ROUTES = {"/": "flow.html", "/flow": "flow.html"}


def html_for(path: str) -> str | None:
    """Return the HTML for a web route, or None if `path` is not a web route."""
    name = _ROUTES.get(path)
    if name is None:
        return None
    try:
        return (_DIR / name).read_text(encoding="utf-8")
    except OSError:
        return None
