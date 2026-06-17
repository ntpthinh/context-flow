from context_flow.domain.classification import classify_origin


def test_real_prompt_is_user():
    assert classify_origin("Deploy the service to staging.") == "user"


def test_command_tag_is_command():
    assert classify_origin("<command-name>/model</command-name>") == "command"
    assert classify_origin("<local-command-caveat>Caveat: ...") == "command"
    assert classify_origin("  <local-command-stdout>Set model</local-command-stdout>") == "command"


def test_bare_slash_command_is_command():
    assert classify_origin("/model") == "command"


def test_slash_path_is_not_command():
    # A real sentence that happens to contain a slash stays a user turn.
    assert classify_origin("update /etc/hosts and restart") == "user"
