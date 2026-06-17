from pathlib import Path

from context_flow.adapters.transcripts.filesystem import (
    FilesystemTranscriptRepository,
    _is_real_user_prompt,
)

FIXTURE = Path(__file__).parent / "fixtures" / "sample.jsonl"
# parse_pairs only needs a location; the projects dir is irrelevant here.
REPO = FilesystemTranscriptRepository(Path("/nonexistent"))


def test_two_pairs_extracted():
    assert len(REPO.parse_pairs(str(FIXTURE))) == 2  # tool_result user event is not a pair


def test_first_pair_question_and_answer():
    first = REPO.parse_pairs(str(FIXTURE))[0]
    assert first.uuid == "u1"
    assert first.question == "How do I create a SQLite table in Python?"
    # only Claude's final message is kept — the pre-tool preamble is dropped
    assert first.answer == "Done, the table was created."
    assert "CREATE TABLE" not in first.answer  # earlier narration excluded
    assert "internal" not in first.answer  # thinking excluded
    assert first.parent_uuid is None
    assert first.model == "claude-opus-4-8"


def test_sequential_parent_link():
    pairs = REPO.parse_pairs(str(FIXTURE))
    assert pairs[1].uuid == "u2"
    assert pairs[1].parent_uuid == "u1"


def test_tool_result_user_event_excluded():
    assert all(p.uuid != "u_tr" for p in REPO.parse_pairs(str(FIXTURE)))


def _user(text, **extra):
    return {"type": "user", "message": {"role": "user", "content": text}, **extra}


def test_system_injected_user_events_are_not_prompts():
    # a plainly typed prompt counts
    assert _is_real_user_prompt(_user("how do I do X?"))
    # task notifications (e.g. "◇ ultraplan …") carry an origin and must not count
    assert not _is_real_user_prompt(
        _user("◇ ultraplan ready", origin={"kind": "task-notification"})
    )
    # harness meta (skill loads, "tell the user …" notes) must not count
    assert not _is_real_user_prompt(_user("Base directory for this skill: …", isMeta=True))


def test_tool_calls_captured_in_answer_span():
    pairs = REPO.parse_pairs(str(FIXTURE))
    # the `Write` tool_use between u1 and u2 is attributed to u1's pair
    assert [t.name for t in pairs[0].tool_calls] == ["Write"]
    assert pairs[1].tool_calls == ()
