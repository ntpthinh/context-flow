import pytest
from context_flow.entrypoints import http_api
from context_flow.infrastructure import config


def test_set_model_persists_and_validates(tmp_path):
    config.set_model("claude-sonnet-4-6", tmp_path)
    assert config.read_config(tmp_path)["model"] == "claude-sonnet-4-6"

    with pytest.raises(ValueError):
        config.set_model("gpt-4", tmp_path)  # non-Claude rejected
    with pytest.raises(ValueError):
        config.set_model("claude-fable-5", tmp_path)  # excluded by policy


def test_from_env_precedence(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXT_FLOW_HOME", str(tmp_path))
    monkeypatch.delenv("CONTEXT_FLOW_MODEL", raising=False)

    # default when nothing set
    assert config.from_env().model == config.DEFAULT_MODEL

    # config file wins over default
    config.set_model("claude-haiku-4-5", tmp_path)
    assert config.from_env().model == "claude-haiku-4-5"

    # env wins over config file
    monkeypatch.setenv("CONTEXT_FLOW_MODEL", "claude-opus-4-7")
    assert config.from_env().model == "claude-opus-4-7"

    # invalid value falls back to default (lenient at runtime)
    monkeypatch.setenv("CONTEXT_FLOW_MODEL", "bogus")
    assert config.from_env().model == config.DEFAULT_MODEL


def test_http_get_and_set_model(container):
    status, payload = http_api.dispatch(container, "GET", "/model")
    assert status == 200
    assert payload["model"] == container.model
    assert "claude-opus-4-8" in payload["supported"]
    assert "claude-fable-5" not in payload["supported"]

    status, payload = http_api.dispatch(
        container, "POST", "/model", body={"model": "claude-sonnet-4-6"}
    )
    assert status == 200 and payload["model"] == "claude-sonnet-4-6"
    assert container.model == "claude-sonnet-4-6"  # re-wired in-process

    status, _ = http_api.dispatch(container, "POST", "/model", body={"model": "gpt-4"})
    assert status == 400
