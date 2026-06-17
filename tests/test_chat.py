"""ClaudeCliChat command builder — resume vs. create-with-id."""

from context_flow.adapters.chat import claude_cli


def test_resume_existing_session():
    cmd, sid = claude_cli.build_command("sess-1", "hi", transcript_exists=True)
    assert sid == "sess-1"
    assert "--resume" in cmd and "sess-1" in cmd
    assert "-p" in cmd and "hi" in cmd
    assert "--output-format" in cmd and "stream-json" in cmd


def test_create_with_known_id_when_no_transcript():
    cmd, sid = claude_cli.build_command("new-1", "hi", transcript_exists=False)
    assert sid == "new-1"
    assert "--session-id" in cmd and "--resume" not in cmd


def test_fresh_session_gets_generated_id():
    cmd, sid = claude_cli.build_command(None, "hi", transcript_exists=False)
    assert sid and "--session-id" in cmd
