"""ClaudeCliTopicExtractor — parses `claude -p` output; degrades gracefully."""

import subprocess
import types

import pytest

from context_flow.adapters.topics import claude_cli
from context_flow.adapters.topics.claude_cli import ClaudeCliTopicExtractor
from context_flow.adapters.topics.keyword import KeywordTopicExtractor
from context_flow.infrastructure.container import Container


def test_parses_keyword_and_description(monkeypatch):
    monkeypatch.setattr(claude_cli.shutil, "which", lambda _: "/usr/bin/claude")

    def fake_run(cmd, **kw):
        out = 'Here you go:\n{"keyword": "sqlite-index", "description": "How to add a DB index"}\n'
        return types.SimpleNamespace(stdout=out, stderr="", returncode=0)

    monkeypatch.setattr(claude_cli.subprocess, "run", fake_run)

    topic = ClaudeCliTopicExtractor("claude-opus-4-8").extract("how to index?", "CREATE INDEX")
    assert topic.keyword == "sqlite-index"
    assert topic.description == "How to add a DB index"


def test_missing_binary_raises(monkeypatch):
    monkeypatch.setattr(claude_cli.shutil, "which", lambda _: None)
    with pytest.raises(RuntimeError):
        ClaudeCliTopicExtractor("claude-opus-4-8")


def test_no_json_in_output_raises(monkeypatch):
    monkeypatch.setattr(claude_cli.shutil, "which", lambda _: "/usr/bin/claude")
    monkeypatch.setattr(
        claude_cli.subprocess,
        "run",
        lambda cmd, **kw: types.SimpleNamespace(stdout="no json here", stderr="", returncode=0),
    )
    with pytest.raises(RuntimeError):
        ClaudeCliTopicExtractor("x").extract("q", "a")


def test_container_falls_back_to_keyword_without_cli(monkeypatch):
    # claude_cli builder used when no binary → keyword fallback (no crash)
    monkeypatch.setattr(claude_cli.shutil, "which", lambda _: None)
    extractor = Container._cli_or_keyword("claude-opus-4-8")
    assert isinstance(extractor, KeywordTopicExtractor)
