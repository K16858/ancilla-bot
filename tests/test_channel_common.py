import asyncio
from types import SimpleNamespace

import httpx
import pytest

from ancilla_bot import discord_bot, slack_bot
from ancilla_bot.channels import common
from tests.test_channel_access import _FakeSlackApp, _start_discord, _start_slack


class _Resp:
    def __init__(self, data):
        self._d = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._d


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    common._thread_cache.clear()
    monkeypatch.setattr(common, "core_base", lambda: "http://core")


def _capture(monkeypatch, reply):
    sent = []

    def post(url, json=None, headers=None, timeout=None):
        sent.append((url, json))
        return _Resp(reply(url, json))

    monkeypatch.setattr(common.httpx, "post", post)
    return sent


def test_chat_sends_thread_id_only_when_given(monkeypatch):
    sent = _capture(monkeypatch, lambda u, j: {"response": "ok"})
    assert common.chat("hi", channel="slack") == "ok"
    assert common.chat("hi", channel="slack", thread_id=7, images=["a"]) == "ok"
    assert "thread_id" not in sent[0][1] and sent[0][1]["channel"] == "slack"
    assert sent[1][1]["thread_id"] == 7 and sent[1][1]["images"] == ["a"]


def test_thread_for_caches_and_reports_errors(monkeypatch):
    sent = _capture(monkeypatch, lambda u, j: {"id": 5})
    assert common.thread_for("discord", "1", "t") == 5 and common.thread_for("discord", "1", "t") == 5
    assert len(sent) == 1 and sent[0][0] == "http://core/threads"
    assert sent[0][1] == {"title": "t", "external": {"channel": "discord", "id": "1"}}

    def boom(*a, **k):
        raise httpx.ConnectError("x")

    monkeypatch.setattr(common.httpx, "post", boom)
    with pytest.raises(common.CoreError):
        common.thread_for("discord", "2", "t")


def test_split_text():
    assert common.split_text("abc", 10) == ["abc"] and common.split_text("  ", 10) == []
    parts = common.split_text("aaaa\nbbbb\ncccc", 10)
    assert parts == ["aaaa\nbbbb", "cccc"]
    assert common.split_text("x" * 25, 10) == ["x" * 10, "x" * 10, "x" * 5]


def _discord_msg(channel, guild=object()):
    replies = []

    async def reply(r, **k):
        replies.append(r)

    msg = SimpleNamespace(
        author=SimpleNamespace(id=42), content="hi", guild=guild, attachments=[], channel=channel, reply=reply
    )
    return msg, replies


def test_discord_routing(monkeypatch):
    class FakeThread:
        def __init__(self):
            self.id, self.name = 99, "話題"

    monkeypatch.setattr(discord_bot.discord, "Thread", FakeThread)
    on_message = _start_discord(monkeypatch, "42")
    monkeypatch.setattr(discord_bot.common, "thread_for", lambda ch, xid, title: (ch, xid, title) and 5)
    seen = []

    async def fake_call(channel, text, images=None, thread_id=None):
        seen.append(thread_id)
        return "ok"

    monkeypatch.setattr(discord_bot, "_call_daemon_with_typing", fake_call)
    msg, replies = _discord_msg(FakeThread(), guild=None)
    asyncio.run(on_message(msg))
    dm, _ = _discord_msg(SimpleNamespace(), guild=None)
    asyncio.run(on_message(dm))
    assert seen == [5, None] and replies == ["ok"]


def test_slack_routing(monkeypatch):
    handle = _start_slack(monkeypatch, "U1")
    handlers = _FakeSlackApp.handlers
    calls = []
    monkeypatch.setattr(slack_bot.common, "chat", lambda text, **k: calls.append(k.get("thread_id")) or "ok")
    monkeypatch.setattr(slack_bot.common, "thread_for", lambda ch, xid, title: (ch, xid, title()) and 8)
    monkeypatch.setattr(slack_bot, "_parent_title", lambda *a: "親")
    said = []
    say = lambda **k: said.append(k)  # noqa: E731
    base = {"user": "U1", "text": "hi", "channel_type": "im", "channel": "D1"}
    handle({"event": {**base, "ts": "2"}}, say)  # トップレベル
    handle({"event": {**base, "ts": "3", "thread_ts": "2"}}, say)  # スレッドの中
    handle({"event": {**base, "ts": "4", "thread_ts": "4"}}, say)  # スレッドの親自身 = トップレベル扱い
    assert calls == [None, 8, None]
    assert said == [{"text": "ok"}, {"text": "ok", "thread_ts": "2"}, {"text": "ok"}]
    assert "app_mention" in handlers


def test_slack_parent_title():
    app = SimpleNamespace(client=SimpleNamespace(conversations_replies=lambda **k: {"messages": [{"text": "<@U1> " + "あ" * 60}]}))
    assert slack_bot._parent_title(app, "C", "1") == "あ" * 40
    app.client.conversations_replies = lambda **k: 1 / 0
    assert slack_bot._parent_title(app, "C", "1") == "Slack のスレッド"
