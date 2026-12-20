from ancilla_bot.cli.envfile import is_secret_key, mask_secret


def test_mask_secret_edges():
    assert mask_secret("") == "(empty)"
    assert mask_secret("abcd") == "****"
    assert mask_secret("abcdefghij") == "ab****ghij"


def test_is_secret_key():
    assert is_secret_key("LLM_API_KEY")
    assert is_secret_key("CUSTOM_TOKEN")
    assert not is_secret_key("LLM_PROVIDER")


def test_setup_keys_writes_llm_api_key(tmp_path, monkeypatch):
    """setup keys の最初の項目は、コードが読む LLM_API_KEY に書く（以前は OPENAI_API_KEY に書いていた）。"""
    from ancilla_bot.cli.commands import setup

    monkeypatch.setenv("ANCILLA_ROOT", str(tmp_path))
    answers = iter(["R", "Q"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    monkeypatch.setattr(setup.getpass, "getpass", lambda _prompt="": "sk-test")
    assert setup._setup_keys() == 0
    text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "LLM_API_KEY=sk-test" in text
    assert "OPENAI_API_KEY" not in text
