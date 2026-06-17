"""Branching use case — create a child session with summarized context."""

from __future__ import annotations

import json
import logging
import os
import uuid
from pathlib import Path

from ..domain.entities import Edge, MessageRef, Node, QAPair
from .ports import GraphRepository, TranscriptRepository

log = logging.getLogger("context_flow")


class BranchSession:
    """Create a branch from a conversation at a specific point with summarized context.

    Steps:
    1. Extract conversation from start to branch point
    2. Generate AI summary of the context
    3. Create new session file with summary as first message
    4. Create branch nodes and edges linking parent→child
    """

    def __init__(
        self,
        transcripts: TranscriptRepository,
        graph: GraphRepository,
        projects_dir: Path,
        model: str = "claude-opus-4-8",
    ) -> None:
        self._transcripts = transcripts
        self._graph = graph
        self._projects_dir = projects_dir
        self._model = model
        self._client = None  # built on first use so the read-only viewer needs no key

    def execute(
        self,
        session_id: str,
        turn_index: int,
        summary_type: str = "ai"
    ) -> dict[str, str]:
        """Create a branch at the specified turn index.

        Args:
            session_id: Parent session ID
            turn_index: Turn index from UI (index into sorted message nodes from graph)
            summary_type: 'ai' or 'compressed' (default: ai)

        Returns:
            Dict with new_session_id and summary
        """
        # 1. Load parent session
        infos = self._transcripts.find(session_id)
        if not infos:
            raise ValueError(f"Session not found: {session_id}")

        # 2. Get sorted message nodes from graph (same order as UI displays)
        message_nodes = self._graph.list_nodes(session_id, origins=None)
        message_nodes = [n for n in message_nodes if n.type == "message"]
        message_nodes.sort(key=lambda n: n.created_at)

        if not message_nodes:
            raise ValueError(f"No indexed message nodes found for session {session_id}")

        # 3. Use turn_index to select the branch point node
        if turn_index < 0:
            turn_index = len(message_nodes) + turn_index

        if turn_index < 0 or turn_index >= len(message_nodes):
            raise ValueError(
                f"Invalid turn index {turn_index}. Session has {len(message_nodes)} indexed messages."
            )
        branch_point_uuid = message_nodes[turn_index].id

        # 4. Parse messages from session file for summarization
        messages = self._parse_session_messages(infos[0].location)

        # 5. Find how many parsed messages to include (up to branch point)
        # Match the branch_point_uuid in the parsed messages
        summary_cutoff = next(
            (i for i, m in enumerate(messages) if m.get('uuid') == branch_point_uuid),
            None
        )
        if summary_cutoff is None:
            # Fallback: use all messages up to turn_index
            summary_cutoff = min(turn_index, len(messages) - 1)

        messages_to_summarize = messages[:summary_cutoff + 1]

        # 6. Generate summary
        if summary_type == "ai":
            summary = self._generate_ai_summary(messages_to_summarize)
        else:
            summary = self._generate_compressed_summary(messages_to_summarize)

        # 7. Create new session ID
        new_session_id = str(uuid.uuid4())

        # 8. Create branch session file
        self._create_branch_session_file(
            parent_session_id=session_id,
            new_session_id=new_session_id,
            summary=summary,
            branch_point_uuid=branch_point_uuid,
            parent_cwd=infos[0].cwd
        )

        # 7. Create branch nodes and edges in graph
        self._create_branch_graph_elements(
            parent_session_id=session_id,
            new_session_id=new_session_id,
            branch_point_uuid=branch_point_uuid,
            summary=summary
        )

        log.info(
            f"Created branch from {session_id} at turn {turn_index} -> {new_session_id}"
        )

        return {
            "new_session_id": new_session_id,
            "parent_session_id": session_id,
            "branch_point_turn": turn_index,
            "summary": summary
        }

    def _parse_session_messages(self, location: str) -> list[dict]:
        """Parse messages from session .jsonl file."""
        messages = []
        with open(location, 'r') as f:
            for line in f:
                try:
                    entry = json.loads(line.strip())
                    entry_type = entry.get('type')

                    if entry_type == 'user':
                        msg_content = entry.get('message', {})
                        content = msg_content.get('content', '')

                        if isinstance(content, list):
                            text_parts = [c.get('text', '') for c in content if c.get('type') == 'text']
                            content = '\n'.join(text_parts)

                        messages.append({
                            'role': 'user',
                            'content': str(content),
                            'timestamp': entry.get('timestamp'),
                            'uuid': entry.get('uuid')
                        })

                    elif entry_type == 'assistant':
                        msg_content = entry.get('message', {})
                        content_list = msg_content.get('content', [])

                        text_parts = []
                        for block in content_list:
                            if isinstance(block, dict) and block.get('type') == 'text':
                                text_parts.append(block.get('text', ''))

                        messages.append({
                            'role': 'assistant',
                            'content': '\n'.join(text_parts),
                            'timestamp': entry.get('timestamp'),
                            'uuid': entry.get('uuid')
                        })
                except (json.JSONDecodeError, Exception):
                    continue

        return messages

    def _get_client(self):
        """Build Anthropic client on first use (lazy loading pattern from topic extractor)."""
        if self._client is None:
            import anthropic  # lazy: branch path needs no SDK until AI summary is requested

            self._client = anthropic.Anthropic()  # raises if ANTHROPIC_API_KEY is unset
        return self._client

    def _generate_ai_summary(self, messages: list[dict]) -> str:
        """Summarize the branch context via Anthropic API, Claude CLI, or compressed fallback.

        Priority: Anthropic API (fastest, most reliable) → Claude CLI (no key needed) →
        Compressed summary (always works). This ensures branch summarization works in all
        environments while preferring the best quality when available.
        """
        import shutil
        import subprocess

        # Build conversation text
        conversation_text = []
        for i, msg in enumerate(messages):
            role = msg['role'].upper()
            conversation_text.append(f"\n=== Turn {i} - {role} ===")
            conversation_text.append(msg['content'])

        full_conversation = "\n".join(conversation_text)

        prompt = f"""Summarize the following conversation context concisely.

Focus on:
- Key technical concepts and decisions
- Code implementations and solutions
- Important commands and workflows
- Main outcomes and results

Be concise and preserve only essential knowledge/facts.

Conversation ({len(messages)} messages):

{full_conversation}

Provide a concise markdown summary."""

        # Try 1: Use Anthropic API (requires ANTHROPIC_API_KEY)
        try:
            log.info("Using Anthropic API for branch summary")
            response = self._get_client().messages.create(
                model=self._model,
                max_tokens=4096,
                messages=[{"role": "user", "content": prompt}],
            )
            result = next((b.text for b in response.content if getattr(b, "type", "") == "text"), "")
            if result:
                log.info(f"Anthropic API succeeded, output length: {len(result)}")
                return result
        except Exception as e:
            log.warning(f"Anthropic API unavailable: {e}")

        # Try 2: Use Claude CLI (no API key needed)
        claude_cli = shutil.which("claude")
        if claude_cli:
            try:
                log.info("Falling back to Claude CLI for branch summary")
                proc = subprocess.run(
                    [claude_cli, "-p", prompt],
                    capture_output=True,
                    text=True,
                    timeout=120
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    log.info(f"Claude CLI succeeded, output length: {len(proc.stdout)}")
                    return proc.stdout.strip()
                else:
                    log.warning(f"Claude CLI failed with return code {proc.returncode}")
            except subprocess.TimeoutExpired:
                log.warning("Claude CLI timed out after 120s")
            except Exception as e:
                log.warning(f"Claude CLI exception: {e}")

        # Try 3: Fall back to compressed summary (always works)
        log.warning("Both Anthropic API and Claude CLI failed, using compressed summary")
        return self._generate_compressed_summary(messages)

    def _generate_compressed_summary(self, messages: list[dict]) -> str:
        """Generate simple compressed text summary."""
        parts = ["# Conversation Summary\n"]
        parts.append(f"**Total messages:** {len(messages)}\n\n")

        for i, msg in enumerate(messages):
            role = msg['role'].upper()
            content = msg['content'][:200]  # Truncate
            if len(msg['content']) > 200:
                content += "..."
            parts.append(f"**[{i}] {role}:** {content}\n")

        return "".join(parts)

    def _create_branch_session_file(
        self,
        parent_session_id: str,
        new_session_id: str,
        summary: str,
        branch_point_uuid: str,
        parent_cwd: str
    ):
        """Create a new session .jsonl file with summary as first message."""
        import time

        # Determine project directory
        # Try to find parent's project dir
        project_dir = None
        for project in self._projects_dir.iterdir():
            if project.is_dir():
                session_file = project / f"{parent_session_id}.jsonl"
                if session_file.exists():
                    project_dir = project
                    break

        if not project_dir:
            # Create new project dir for this cwd
            project_dir = self._projects_dir / parent_cwd.replace('/', '-')
            project_dir.mkdir(parents=True, exist_ok=True)

        # Create new session file
        session_file = project_dir / f"{new_session_id}.jsonl"

        # Create user message with summary as initial context
        now = time.time()
        timestamp = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(now))

        user_uuid = str(uuid.uuid4())

        # User message: contains the summary as context
        user_entry = {
            "type": "user",
            "sessionId": new_session_id,
            "cwd": parent_cwd,
            "uuid": user_uuid,
            "timestamp": timestamp,
            "parentUuid": None,
            "message": {
                "role": "user",
                "content": f"**[Context from session {parent_session_id[:8]}]**\n\n{summary}\n\n---\n\nContinue from this context.",
                "type": "message"
            },
            "meta": {
                "branch_from": parent_session_id,
                "branch_point": branch_point_uuid,
                "is_branch_summary": True
            }
        }

        with open(session_file, 'w') as f:
            f.write(json.dumps(user_entry) + '\n')

        log.info(f"Created branch session file: {session_file}")

    def _create_branch_graph_elements(
        self,
        parent_session_id: str,
        new_session_id: str,
        branch_point_uuid: str,
        summary: str
    ):
        """Create branch nodes and edges in the graph."""
        import time

        now_ms = int(time.time() * 1000)

        # Create branch node in parent session
        branch_node = Node(
            id=f"branch-{branch_point_uuid}",
            type="branch",
            label=f"Branch to {new_session_id[:8]}",
            state="linked",
            refs=[MessageRef(
                message_id=branch_point_uuid,
                session_id=parent_session_id,
                reason="branched"
            )],
            meta={
                "target_session": new_session_id,
                "branch_point": branch_point_uuid
            },
            session_id=parent_session_id,
            created_at=now_ms,
            updated_at=now_ms
        )

        # Create edge from branch point to branch node
        fork_edge = Edge(
            id=f"fork-{branch_point_uuid}",
            from_id=branch_point_uuid,
            to_id=branch_node.id,
            type="branch_fork",
            session_id=parent_session_id,
            created_at=now_ms,
            meta={"target_session": new_session_id}
        )

        # Save to graph
        self._graph.add_node(branch_node)
        self._graph.add_edge(fork_edge)

        log.info(f"Created branch graph elements: {branch_node.id}")
