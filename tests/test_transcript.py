from pathlib import Path

from context_flow.adapters.transcripts.filesystem import FilesystemTranscriptRepository

FIXTURE = Path(__file__).parent / "fixtures" / "sample.jsonl"
# parse_pairs only needs a location; the projects dir is irrelevant here.
REPO = FilesystemTranscriptRepository(Path("/nonexistent"))


def test_two_pairs_extracted():
    assert len(REPO.parse_pairs(str(FIXTURE))) == 2  # tool_result user event is not a pair


def test_first_pair_question_and_answer():
    first = REPO.parse_pairs(str(FIXTURE))[0]
    assert first.uuid == "u1"
    assert first.question == "How do I create a SQLite table in Python?"
    assert "CREATE TABLE" in first.answer
    assert "the table was created" in first.answer  # text after the tool_result still counts
    assert "internal" not in first.answer  # thinking excluded
    assert first.parent_uuid is None
    assert first.model == "claude-opus-4-8"


def test_sequential_parent_link():
    pairs = REPO.parse_pairs(str(FIXTURE))
    assert pairs[1].uuid == "u2"
    assert pairs[1].parent_uuid == "u1"


def test_tool_result_user_event_excluded():
    assert all(p.uuid != "u_tr" for p in REPO.parse_pairs(str(FIXTURE)))


def test_tool_calls_captured_in_answer_span():
    pairs = REPO.parse_pairs(str(FIXTURE))
    # the `Write` tool_use between u1 and u2 is attributed to u1's pair
    assert [t.name for t in pairs[0].tool_calls] == ["Write"]
    assert pairs[1].tool_calls == ()
