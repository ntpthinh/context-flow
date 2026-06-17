"""Command-line interface.

context-flow sessions                 # on-disk sessions + indexed status
context-flow index <session_id>       # index one old session
context-flow index --all              # index every session on disk
context-flow graph <session_id>       # nodes + edges for a session, as JSON
context-flow graph --all              # the full graph across sessions
context-flow source <node_id>         # original conversation content for a node
context-flow model [<model_id>]       # show, or set, the Claude model used for extraction
context-flow branch <session_id> <turn_index>  # create branch with summarized context
context-flow adrs <session_id>        # list a session's decision records (ADRs)
context-flow adr <session_id> --title T --decision D  # record a new ADR
"""

from __future__ import annotations

import argparse
import json
import sys

from ..adapters import presenters
from ..domain.adr import ADR_STATUSES
from ..infrastructure import config
from ..infrastructure.config import from_env
from ..infrastructure.container import Container


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="context-flow")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("sessions", help="list on-disk sessions + indexed status")

    p_index = sub.add_parser("index", help="index old session(s)")
    p_index.add_argument("session_id", nargs="?")
    p_index.add_argument("--all", action="store_true", help="index every session on disk")
    p_index.add_argument(
        "--reindex",
        action="store_true",
        help="clear + re-extract the session (e.g. after switching the model)",
    )

    p_graph = sub.add_parser("graph", help="print a session's graph (or --all) as JSON")
    p_graph.add_argument("session_id", nargs="?")
    p_graph.add_argument("--all", action="store_true", help="full graph across sessions")
    p_graph.add_argument(
        "--include",
        choices=["conversation", "all", "commands"],
        default="conversation",
        help="which turns to include (default: conversation = real dialogue only)",
    )

    p_source = sub.add_parser("source", help="print a node's original conversation content")
    p_source.add_argument("node_id")

    p_model = sub.add_parser("model", help="show or set the Claude model used for extraction")
    p_model.add_argument("model_id", nargs="?", help="model to set (omit to show current)")

    p_branch = sub.add_parser("branch", help="create branch with summarized context")
    p_branch.add_argument("session_id", help="session to branch from")
    p_branch.add_argument("turn_index", type=int, help="turn index to branch at (summarize 0 to this)")
    p_branch.add_argument("--type", choices=["ai", "compressed"], default="ai", help="summary type (default: ai)")

    p_adrs = sub.add_parser("adrs", help="list a session's decision records (ADRs)")
    p_adrs.add_argument("session_id", help="session to list ADRs for")

    p_adr = sub.add_parser("adr", help="record a new ADR for a session")
    p_adr.add_argument("session_id", help="session to record the ADR in")
    p_adr.add_argument("--title", required=True, help="short title for the decision")
    p_adr.add_argument("--decision", required=True, help="what was decided")
    p_adr.add_argument("--context", default="", help="where it came from / the situation")
    p_adr.add_argument("--consequences", default="", help="why / the trade-offs accepted")
    p_adr.add_argument(
        "--status",
        choices=list(ADR_STATUSES),
        default="accepted",
        help="ADR lifecycle status (default: accepted)",
    )
    p_adr.add_argument(
        "--from-message",
        dest="source_message_id",
        help="message/turn id this decision came from (provenance)",
    )

    args = parser.parse_args(argv)
    container = Container(from_env())

    if args.command == "sessions":
        sessions = container.list_sessions.execute()
        for s in sessions:
            status = f"indexed ({s.nodes} nodes)" if s.indexed else "NOT indexed"
            print(f"{s.session_id}  [{status}]  {s.cwd}")
        return 0

    if args.command == "index":
        if args.all:
            results = container.index_all.execute()
            for sid, written in results:
                if written:
                    print(f"  {sid}: +{written}")
            print(f"Indexed {len(results)} transcript(s); {sum(w for _, w in results)} new pair(s)")
            return 0
        if not args.session_id:
            print("usage: context-flow index <session_id> [--reindex] | --all", file=sys.stderr)
            return 2
        if args.reindex:
            written = container.reindex_session.execute(args.session_id)
            verb = "re-extracted"
        else:
            written = container.index_session.execute(args.session_id)
            verb = "new"
        if written < 0:
            print(f"No transcript found for session {args.session_id!r}", file=sys.stderr)
            return 1
        print(f"Session {args.session_id}: {written} {verb} pair(s)")
        return 0

    if args.command == "graph":
        origins = {"conversation": ("user",), "all": None, "commands": ("command",)}[args.include]
        if args.all:
            nodes, edges = container.get_full_graph.execute(origins)
        elif args.session_id:
            nodes, edges = container.get_session_graph.execute(args.session_id, origins)
        else:
            print("usage: context-flow graph <session_id> | --all", file=sys.stderr)
            return 2
        print(json.dumps(presenters.graph_to_dict(nodes, edges), indent=2))
        return 0

    if args.command == "source":
        source = container.get_node_source.execute(args.node_id)
        if source is None:
            print(f"No source for node {args.node_id!r}", file=sys.stderr)
            return 1
        print(json.dumps(presenters.source_to_dict(source), indent=2))
        return 0

    if args.command == "model":
        if args.model_id:
            try:
                config.set_model(args.model_id, container.settings.data_dir)
            except ValueError as exc:
                print(exc, file=sys.stderr)
                return 1
            print(f"Model set to {args.model_id}")
            return 0
        print(f"current: {container.model}")
        print("supported:")
        for m in config.SUPPORTED_MODELS:
            print(f"  - {m}{'  (current)' if m == container.model else ''}")
        return 0

    if args.command == "branch":
        try:
            result = container.branch_session.execute(
                session_id=args.session_id,
                turn_index=args.turn_index,
                summary_type=args.type
            )
            print(f"✓ Created branch: {result['new_session_id']}")
            print(f"  From: {result['parent_session_id']} at turn {result['branch_point_turn']}")
            print(f"  Summary length: {len(result['summary'])} chars")
            return 0
        except Exception as e:
            print(f"Error creating branch: {e}", file=sys.stderr)
            import traceback
            traceback.print_exc()
            return 1

    if args.command == "adrs":
        adrs = container.list_adrs.execute(args.session_id)
        if not adrs:
            print(f"No ADRs recorded for session {args.session_id!r}")
            return 0
        for n in adrs:
            m = n.meta
            print(f"[{m.get('status', '?')}] {m.get('title', n.label)}")
            print(f"  decision: {m.get('decision', '')}")
            if m.get("context"):
                print(f"  context:  {m['context']}")
            if m.get("consequences"):
                print(f"  why:      {m['consequences']}")
            print(f"  id: {n.id}")
        return 0

    if args.command == "adr":
        try:
            node = container.create_adr.execute(
                session_id=args.session_id,
                title=args.title,
                decision=args.decision,
                context=args.context,
                consequences=args.consequences,
                status=args.status,
                source_message_id=args.source_message_id,
            )
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
        print(f"✓ Recorded ADR {node.id}: {node.label}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
