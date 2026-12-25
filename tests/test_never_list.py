import pytest

from ancilla_bot.core.run_context import run_source
from ancilla_bot.runtime.never import never_reason
from ancilla_bot.runtime.policy import DENY, decide


def _fake(monkeypatch, name, effect):
    from ancilla_bot.runtime import capability as capability_mod
    from ancilla_bot.tools import registry as registry_mod

    monkeypatch.setitem(capability_mod._BUILTIN, name, (effect, "demo"))
    monkeypatch.setitem(registry_mod.TOOL_REGISTRY, name, lambda **kwargs: "ok")


_BASH_DENIED = [
    "cat .env",
    "cat ./.env.example",
    "sqlite3 data/conversation/ancilla.db .tables",
    "rm mcp.json",
    "cat data/conversation/local_api_token",
    "cp data/conversation/vault.key /tmp/k",
    "echo x > homelab.yaml",
    "cat active_persona.txt",
    "ls personas/",
    "ancilla setup set ANCILLA_APPROVAL_MODE=auto",
    "ancilla.exe api token create x --role operate",
    "uv run ancilla vault set mail-imap",
    "python -m ancilla_bot.cli setup keys",
    "python -m ancilla_bot.cli.main -v api code",
    "ancilla --log-file x.log setup",
    "ancilla approve 1a2b3c",
    "ancilla mail owner someone@example.com",
    '"C:/x/ancilla.exe" setup',
]
_BASH_OK = ["ls -la", "cat .envrc", "ls .environment", "source .venv/bin/activate", "echo foo.env",
            "ancilla status", "ancilla logs core", "ancilla mail status", "ls ancilla_bot/api", "cat docs/vault.md"]

_TOOLS = [
    ("bank__transfer_funds", "external_write", True),
    ("shop__checkout", "send", True),
    ("broker__sellStock", "destructive", True),
    ("bank__get_payment_status", "external_read", False),
    ("shop__placeOrder", "external_write", False),
    ("auth__change_password", "external_write", True),
    ("auth__enableTotp", "send", True),
    ("auth__password_policy", "local_read", False),
    ("acct__delete_account", "destructive", True),
    ("acct__list_accounts", "external_read", False),
    ("acct__delete_comment", "destructive", False),
]


def _modes():
    return [(m, s) for m in ("careful", "standard", "auto") for s in ("user", "heartbeat")]


@pytest.mark.parametrize("mode,source", _modes())
def test_bash_never_list(monkeypatch, mode, source):
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", mode)
    token = run_source.set(source)
    try:
        for cmd in _BASH_DENIED:
            d = decide("bash", {"command": cmd})
            assert d.verdict == DENY, cmd
            assert "protected_state" in d.message and "every approval mode" in d.message
            assert never_reason("bash", {"command": cmd})
        for cmd in _BASH_OK:
            assert never_reason("bash", {"command": cmd}) is None, cmd
    finally:
        run_source.reset(token)


def test_bash_not_on_list_still_asks(monkeypatch):
    token = run_source.set("user")
    try:
        assert decide("bash", {"command": "ls -la"}).verdict == "require_approval"
        assert decide("bash", {"command": "cat .envrc"}).verdict == "require_approval"
    finally:
        run_source.reset(token)


@pytest.mark.parametrize("mode,source", _modes())
@pytest.mark.parametrize("name,effect,denied", _TOOLS)
def test_tool_never_list(monkeypatch, name, effect, denied, mode, source):
    _fake(monkeypatch, name, effect)
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", mode)
    token = run_source.set(source)
    try:
        assert (never_reason(name) is not None) == denied
        d = decide(name)
        if denied:
            assert d.verdict == DENY and "is never executed" in d.message
        else:
            assert "is never executed" not in d.message
    finally:
        run_source.reset(token)
