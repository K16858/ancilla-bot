import subprocess
from pathlib import Path

import pytest

from ancilla_bot.core.run_context import run_source
from ancilla_bot.runtime.capability import effect_for, get_capability, scope_for
from ancilla_bot.runtime.policy import ALLOW, decide
from ancilla_bot.tools import sandbox as sb


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(sb, "_cache", None)
    return tmp_path


def _fake_docker(monkeypatch, *, info=0, inspect=0, pull=0, run_exc=None):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        sub = cmd[1]
        if sub == "info":
            return subprocess.CompletedProcess(cmd, info, stdout=b"", stderr=b"")
        if sub == "image":
            return subprocess.CompletedProcess(cmd, inspect, stdout=b"", stderr=b"")
        if sub == "pull":
            return subprocess.CompletedProcess(cmd, pull, stdout="", stderr="boom")
        if run_exc:
            raise run_exc
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(sb.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(sb.subprocess, "run", fake_run)
    return calls


def test_command_line_has_isolation_flags_and_mounts(monkeypatch, workspace: Path):
    calls = _fake_docker(monkeypatch)
    assert sb.sandbox_run("ls") == "ok"
    cmd = next(c for c in calls if c[1] == "run")
    ws = str(workspace.resolve())
    for flag in ("--rm", "--network=none", "--memory=512m", "--cpus=1.0", "--pids-limit=256",
                 "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges"):
        assert flag in cmd
    assert cmd[cmd.index("--tmpfs") + 1] == "/tmp"
    assert f"{ws}:/workspace:ro" in cmd
    assert f"{ws}/sandbox:/workspace/sandbox:rw" in cmd
    assert cmd[cmd.index("-w") + 1] == "/workspace/sandbox"
    assert cmd[-3:] == ["sh", "-c", "ls"]
    assert (workspace / "sandbox").is_dir()


def test_unavailable_never_runs_on_host(monkeypatch):
    ran = []
    monkeypatch.setattr(sb.shutil, "which", lambda name: None)
    monkeypatch.setattr(sb.subprocess, "run", lambda *a, **k: ran.append(a))
    assert sb.sandbox_run("echo hi") == sb.NO_DOCKER_ERROR
    assert ran == []
    assert get_capability("sandbox_run").available is False


def test_docker_info_failure_is_unavailable(monkeypatch):
    calls = _fake_docker(monkeypatch, info=1)
    assert sb.sandbox_run("ls").startswith("Error: Docker")
    assert all(c[1] == "info" for c in calls)


def test_availability_is_cached(monkeypatch):
    calls = _fake_docker(monkeypatch)
    assert sb.docker_available() and sb.docker_available()
    assert [c[1] for c in calls].count("info") == 1


def test_capability_effects(monkeypatch):
    monkeypatch.setenv("ANCILLA_SANDBOX", "docker")  # 古い設定は無視される
    assert effect_for("sandbox_run") == "local_write"
    assert scope_for("sandbox_run") == "sandbox"
    assert effect_for("bash") == "privileged"


def test_image_pull_once_then_run(monkeypatch):
    calls = _fake_docker(monkeypatch, inspect=1)
    out = sb.sandbox_run("ls")
    assert [c[1] for c in calls].count("pull") == 1
    assert out.splitlines()[0].startswith("(初回のため") and out.endswith("ok")


def test_pull_failure_is_error(monkeypatch):
    calls = _fake_docker(monkeypatch, inspect=1, pull=1)
    assert sb.sandbox_run("ls").startswith("Error: イメージ")
    assert not any(c[1] == "run" for c in calls)


def test_timeout(monkeypatch):
    _fake_docker(monkeypatch, run_exc=subprocess.TimeoutExpired("docker", 5))
    assert sb.sandbox_run("sleep 99", timeout_sec=5) == "Error: タイムアウト（5 秒）しました。"


@pytest.mark.parametrize("ok", [True, False])
def test_doctor_check(monkeypatch, ok):
    from ancilla_bot.cli.commands import doctor

    monkeypatch.setattr(sb, "docker_available", lambda: ok)
    check = next(c for c in doctor.collect_checks(include_core=False) if c["id"] == "sandbox")
    assert check["ok"] is ok
    assert ("bash" in check["detail"]) is (not ok)


@pytest.mark.parametrize("source", ["user", "heartbeat"])
def test_policy_sandbox_allowed_bash_not(source):
    token = run_source.set(source)
    try:
        assert decide("sandbox_run", {"command": "ls"}).verdict == ALLOW
        assert decide("bash", {"command": "ls"}).verdict != ALLOW
    finally:
        run_source.reset(token)
