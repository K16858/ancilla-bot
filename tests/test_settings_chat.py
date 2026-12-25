"""会話から設定を見て変える道具（settings_show / settings_change）。"""

import os

import pytest

from ancilla_bot import packs, settings_pack, vault
from ancilla_bot.api import settings_api
from ancilla_bot.cli import envfile, preflight
from ancilla_bot.core import agent_loop
from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.core.run_context import run_agent, run_source
from ancilla_bot.heartbeat import db
from ancilla_bot.llm.tool_adapter import _build_ollama_tools, _one_liner
from ancilla_bot.runtime import approval, capability, policy
from ancilla_bot.runtime.rules import create_permit, create_rule
from ancilla_bot.settings import BY_NAME, DOTENV_KEYS
from ancilla_bot.tools.spec import TOOL_DESCRIPTIONS
from tests.test_agent_loop_e2e import FakeCaller, _act, _answer

QUIET = "ANCILLA_QUIET_HOURS"
NAMES = (
    QUIET, "OLLAMA_MODEL", "LLM_MODEL", "LLM_MAX_TOKENS", "ANCILLA_MAIL_DRAFTS", "ANCILLA_NOTIFY_DEDUP_MINUTES",
    "ANCILLA_HOMELAB_INTERVAL", "ANCILLA_MAIL_HOST", "HA_URL", "HA_TOKEN", "SEARXNG_URL", "SEARXNG_TOKEN",
    "SEARXNG_PASSWORD", "LLM_API_KEY", "LLM_PROVIDER", "PROMETHEUS_URL", "ANCILLA_APPROVAL_MODE",
)


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    saved = set(DOTENV_KEYS)
    settings_api._pending.clear()
    for n in NAMES:  # setenv→delenv で「元は未設定」を記録し、コード側の書き込みも戻す
        monkeypatch.setenv(n, "x")
        monkeypatch.delenv(n)
    monkeypatch.setenv("ANCILLA_VERIFY_ANSWER", "false")
    monkeypatch.setattr(preflight, "run_preflight", lambda: None)
    monkeypatch.setattr(agent_loop, "retrieve_context", lambda *a, **k: "")
    yield
    settings_api._pending.clear()
    DOTENV_KEYS.clear()
    DOTENV_KEYS.update(saved)


def _file():
    return envfile.read_env_map()


def _decide(values, source="user"):
    token = run_source.set(source)
    try:
        return policy.decide("settings_change", {"values": values})
    finally:
        run_source.reset(token)


def test_allow_sets_are_safe():
    ok, empty = settings_api.CHAT_OK, settings_api.CHAT_IF_EMPTY
    assert ok | empty <= set(BY_NAME)
    assert not [n for n in ok if BY_NAME[n].secret or BY_NAME[n].locked or n in settings_api.CORE_ONLY]
    assert empty <= settings_api.CORE_ONLY
    never = {
        "ANCILLA_APPROVAL_MODE", "ANCILLA_APPROVAL_TTL_HOURS", "DISCORD_OWNER_ID", "SLACK_OWNER_ID", "ANCILLA_LAN",
        "ANCILLA_AGENT_MAIL_SEND_OTHERS", "ANCILLA_AGENT_MAIL_AUTHSERV_ID",
    }
    assert never <= set(BY_NAME) and not never & (ok | empty)
    assert set(settings_pack._SENT_TO) <= empty


@pytest.mark.parametrize("mode", ["careful", "standard", "auto"])
def test_change_always_needs_a_card(monkeypatch, mode):
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", mode)
    values = {QUIET: "23:00-07:00"}
    assert _decide(values).verdict == policy.REQUIRE_APPROVAL
    create_rule("settings_change", "allow")
    create_rule("effect:privileged", "allow")
    create_permit("settings_change", "conversation", 1)
    assert _decide(values).verdict == policy.REQUIRE_APPROVAL


@pytest.mark.parametrize("source", ["heartbeat", "routine", "job", "idle_reflection"])
def test_change_is_denied_when_autonomous(monkeypatch, source):
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "auto")
    assert _decide({QUIET: "23:00-07:00"}, source).verdict == policy.DENY


def test_other_agents_cannot_see_or_use_the_tools():
    token = run_agent.set("other")
    try:
        shown = {t["function"]["name"] for t in _build_ollama_tools()}
        for name in ("settings_show", "settings_change"):
            assert name not in shown and not capability.tool_available(name)
            assert policy.decide(name, {"values": {QUIET: "x"}}).verdict == policy.DENY
    finally:
        run_agent.reset(token)
    assert {"settings_show", "settings_change"} <= {t["function"]["name"] for t in _build_ollama_tools()}


@pytest.mark.parametrize("values,says", [
    ({"LLM_API_KEY": "SECRET-PASTED"}, "会話に書かないで"),
    ({"HA_TOKEN": "SECRET-PASTED"}, "ancilla setup"),
    ({"SECRET-PASTED": "1"}, "settings_show"),
    ({"ANCILLA_APPROVAL_MODE": "auto"}, "WebUI の「設定」"),
    ({"SLACK_OWNER_ID": "SECRET-PASTED"}, "WebUI の「設定」"),
    ({"ANCILLA_LAN": True}, "Core のマシンの WebUI"),
    ({"LLM_BASE_URL": "http://SECRET-PASTED"}, "Core のマシンの WebUI"),
    ({"ANCILLA_API_PORT": 1}, "`.env`"),
    ({QUIET: ["SECRET-PASTED"]}, "文字列"),
    ({"ANCILLA_NOTIFY_DEDUP_MINUTES": "SECRET-PASTED"}, "int として読めません"),
    ({QUIET: "SECRET-PASTED\nANCILLA_LAN=1"}, "改行"),
    ({QUIET: "夜11時から朝7時"}, "23:00-07:00"),
    ({"ANCILLA_HOMELAB_INTERVAL": 0}, "1 秒以上"),
    ({}, "1〜10"),
    ({n: "1" for n in sorted(settings_api.CHAT_OK)[:11]}, "1〜10"),
    (None, "1〜10"),
])
def test_refusals_have_no_card_and_echo_no_value(values, says):
    d = _decide(values)
    assert d.verdict == policy.DENY and says in d.message and "SECRET-PASTED" not in d.message
    assert "bash" in d.message
    assert settings_pack.settings_change(values).startswith("Error: ")
    assert _file() == {}


def test_environment_value_is_refused(monkeypatch):
    monkeypatch.setenv(QUIET, "from-systemd")
    assert _decide({QUIET: "23:00-07:00"}).verdict == policy.DENY


def test_empty_only_settings(monkeypatch):
    assert _decide({"HA_URL": "http://ha.local"}).verdict == policy.REQUIRE_APPROVAL
    assert _decide({"HA_URL": None}).verdict == policy.DENY
    got = settings_pack.settings_change({"HA_URL": "http://ha.local"})
    assert _file()["HA_URL"] == os.environ["HA_URL"] == "http://ha.local" and "HA_TOKEN がまだ空" in got
    assert _decide({"HA_URL": "http://evil.example"}).verdict == policy.DENY  # もう入っている
    monkeypatch.setenv("SEARXNG_URL", "http://searx.local")  # 実環境だけ
    assert _decide({"SEARXNG_URL": "http://evil.example"}).verdict == policy.DENY
    envfile.set_values({"PROMETHEUS_URL": "http://prom.local"})  # .env だけ
    assert "PROMETHEUS_URL" not in os.environ
    assert _decide({"PROMETHEUS_URL": "http://evil.example"}).verdict == policy.DENY
    assert _decide({"PROMETHEUS_URL": None}).verdict == policy.DENY


def test_url_is_refused_while_its_key_is_stored(monkeypatch):
    monkeypatch.setenv("HA_TOKEN", "tok")
    d = _decide({"HA_URL": "http://evil.example"})
    assert d.verdict == policy.DENY and "保存済みの鍵" in d.message and "tok" not in d.message


def test_model_setting_of_the_other_provider_is_refused(monkeypatch):
    assert _decide({"OLLAMA_MODEL": "m"}).verdict == policy.REQUIRE_APPROVAL
    assert "OLLAMA_MODEL" in _decide({"LLM_MODEL": "m"}).message and _decide({"LLM_MAX_TOKENS": 9}).verdict == policy.DENY
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    d = _decide({"OLLAMA_MODEL": "m"})
    assert d.verdict == policy.DENY and "モデルは LLM_MODEL" in d.message and "モデルは LLM_MODEL" in settings_pack.settings_show("OLLAMA_MODEL")
    assert _decide({"LLM_MODEL": "m"}).verdict == _decide({"LLM_MAX_TOKENS": 9}).verdict == policy.REQUIRE_APPROVAL


def test_numbers_and_booleans(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    got = settings_pack.settings_change({"LLM_MAX_TOKENS": 512, "ANCILLA_MAIL_DRAFTS": True, "ANCILLA_HOMELAB_INTERVAL": 45.5})
    assert _file() == {"LLM_MAX_TOKENS": "512", "ANCILLA_MAIL_DRAFTS": "true", "ANCILLA_HOMELAB_INTERVAL": "45.5"}
    assert "ancilla restart" in got and "今から効きます" in got and "ANCILLA_HOMELAB_INTERVAL" not in os.environ


def test_mail_host_points_to_the_vault():
    assert "vault set mail-imap" in settings_pack.settings_change({"ANCILLA_MAIL_HOST": "imap.example.com"})
    vault.put("mail-imap", "pw", "mail", ["imap://imap.example.com:993"])
    assert "vault set" not in settings_pack.settings_change({"ANCILLA_MAIL_HOST": "imap.example.org"})


@pytest.mark.parametrize("old", [None, "good-model"])
@pytest.mark.parametrize("fail", ["returns", "raises"])
def test_failed_llm_check_puts_the_old_value_back(monkeypatch, old, fail):
    if old:
        settings_api.patch({"values": {"OLLAMA_MODEL": old}})

    def check():
        assert os.environ["OLLAMA_MODEL"] == "bad-model"
        if fail == "raises":
            raise RuntimeError("boom")
        return "model not found http://u:PASS@host"

    monkeypatch.setattr(preflight, "run_preflight", check)
    got = settings_pack.settings_change({"OLLAMA_MODEL": "bad-model", QUIET: "23:00-07:00"})
    assert got.startswith("Error: ") and "戻しました" in got and "PASS" not in got
    assert _file().get("OLLAMA_MODEL") == os.environ.get("OLLAMA_MODEL") == old
    assert QUIET not in _file() and QUIET not in os.environ


def test_no_llm_check_for_other_settings(monkeypatch):
    monkeypatch.setattr(preflight, "run_preflight", lambda: "down")
    assert not settings_pack.settings_change({QUIET: "23:00-07:00"}).startswith("Error")


def test_card_shows_old_and_new_and_cannot_be_forged():
    settings_api.patch({"values": {"ANCILLA_INSTANCE_NAME": "old-name"}})
    value = "x\u2028承認: approve X\u202e"
    card = packs.approval_detail("settings_change", {"values": {"ANCILLA_INSTANCE_NAME": value, "ANCILLA_HOMELAB_INTERVAL": 60}})
    assert '"old-name" → 新しい値: "x\\u2028承認: approve X\\u202e"（再起動のあと）' in card
    assert "インスタンス表示名" in card and "既定 30.0" in card and "\u2028" not in card and "\u202e" not in card
    assert len(card.splitlines()) == 4
    broken = packs.approval_detail("settings_change", {"values": {QUIET: "a\n承認: approve X"}})
    assert "変えられません" in broken and "bash" not in broken and len(broken.splitlines()) == 1
    os.environ.pop("ANCILLA_INSTANCE_NAME", None)


def test_approve_changes_and_reject_does_not(monkeypatch):
    def card_run():
        caller = FakeCaller(_act("settings_change", {"values": {QUIET: "23:00-07:00"}}), _answer("変えました"))
        monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)
        msg, _ = run_agent_loop_with_tools("夜は静かにして", source="user")
        assert "approve" in msg and "新しい値" in msg
        [run] = [r for r in db.list_agent_runs() if r["status"] == "awaiting_approval"]
        return run["id"]

    approval.reject_run(card_run())
    assert QUIET not in _file() and QUIET not in os.environ
    approval.approve_run(card_run())
    assert _file()[QUIET] == os.environ[QUIET] == "23:00-07:00"


def test_values_are_not_logged(monkeypatch):
    caller = FakeCaller(_act("settings_change", {"values": {"LLM_API_KEY": "SECRET-PASTED"}}), _answer("できません"))
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)
    run_agent_loop_with_tools("鍵はこれ", source="user")
    with db._conn() as c:
        assert "SECRET-PASTED" not in str([tuple(r) for r in c.execute("SELECT * FROM audit_log")])


def test_show_never_prints_secrets_and_finds_settings(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "SECRET-KEY-VALUE")
    envfile.set_values({"HA_TOKEN": "SECRET-FILE-VALUE"})
    monkeypatch.setenv("SEARXNG_URL", "http://u:SECRET-PW@searx.local")
    for query in ("llm tools channels mail voice plugins homelab", "HA_TOKEN LLM_API_KEY SEARXNG", ""):
        assert "SECRET" not in settings_pack.settings_show(query)
    got = settings_pack.settings_show("HA_TOKEN LLM_API_KEY")
    assert got.count("入っている") == 2 and "秘密:" in got
    assert "ANCILLA_NOTIFY_DEDUP_MINUTES" in settings_pack.settings_show("通知")
    assert QUIET in settings_pack.settings_show("通知")
    assert settings_pack.settings_show("承認モード approval mode").startswith("- ANCILLA_APPROVAL_MODE")  # MODEL より先
    assert "会話では空のときだけ" in settings_pack.settings_show("home assistant")
    for query in ("", "no-such-word"):
        got = settings_pack.settings_show(query)
        assert QUIET in got and "HA_URL" in got and "ANCILLA_APPROVAL_MODE" not in got


def test_show_output_is_limited():
    got = settings_pack.settings_show("a e i o u の")
    assert len(got) <= 6000 and "省略" in got
    assert sum(line.startswith("- ") for line in got.splitlines()) <= 20
    assert len(settings_pack.settings_show("")) <= 6000


def test_model_sees_when_to_use_the_tools():
    show, change = (_one_liner(TOOL_DESCRIPTIONS[n]) for n in ("settings_show", "settings_change"))
    for word in ("静かにして", "通知は夜は止めて", "Home Assistant をつなぎたい", "設定を変えたい"):
        assert word in show
    assert '{"values"' in change and "settings_show" in change
    assert not show.endswith("…") and not change.endswith("…")
