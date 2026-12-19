import asyncio
import json
import sys

import httpx
import pytest

from ancilla_bot import discord_bot, slack_bot
from ancilla_bot.cli import main as cli_main
from ancilla_bot.runtime import approval


@pytest.mark.parametrize("text,want", [
    ("approve r1", ("approve", "r1")),
    ("  /Reject abc-1 ", ("reject", "abc-1")),
    ("approve", None),
    ("approve a b", None),
    ("please approve r1", None),
    ("", None),
    (None, None),
])
def test_parse_approval_command(text, want):
    assert approval.parse_approval_command(text) == want


@pytest.fixture
def core(monkeypatch):
    calls = []

    def fake(action, run_id, via):
        calls.append((action, run_id, via))
        return f"core:{action}:{run_id}"

    def boom(*a, **k):
        raise AssertionError("ローカルで実行してはいけない")

    monkeypatch.setattr(approval, "approve_run", boom)
    monkeypatch.setattr(approval, "reject_run", boom)
    monkeypatch.setattr(discord_bot, "request_core_approval", fake)
    monkeypatch.setattr(slack_bot, "request_core_approval", fake)
    monkeypatch.setattr(approval, "request_core_approval", fake)
    return calls


def test_discord_approval_goes_to_core(core):
    assert asyncio.run(discord_bot._handle_approval("approve r1")) == "core:approve:r1"
    assert core == [("approve", "r1", "discord")]
    assert asyncio.run(discord_bot._handle_approval("hello")) is None


def test_slack_approval_goes_to_core(core):
    assert slack_bot._handle_approval("reject r2") == "core:reject:r2"
    assert core == [("reject", "r2", "slack")]
    assert slack_bot._handle_approval("hello") is None


def test_cli_approval_goes_to_core(core, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["ancilla", "approve", "r3"])
    assert cli_main.main() == 0
    assert core == [("approve", "r3", "cli")]
    assert "core:approve:r3" in capsys.readouterr().out


def test_request_core_approval_posts_to_core(monkeypatch):
    seen = {}

    def handler(req):
        seen["url"], seen["body"] = str(req.url), req.content
        return httpx.Response(200, json={"message": "done"})

    real = httpx.Client
    monkeypatch.setattr("ancilla_bot.cli.health.core_url", lambda: "http://core.test")
    monkeypatch.setattr(httpx, "post", lambda url, **kw: real(transport=httpx.MockTransport(handler)).post(url, **kw))
    assert approval.request_core_approval("approve", "r1", "slack") == "done"
    assert seen["url"] == "http://core.test/approvals/r1/approve"
    assert json.loads(seen["body"]) == {"via": "slack"}


def test_request_core_approval_connect_error(monkeypatch):
    def refuse(url, **kw):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "post", refuse)
    assert "接続できません" in approval.request_core_approval("approve", "r1", "cli")
