from pathlib import Path

from ancilla_bot.memory.core import build_core_memory
from ancilla_bot.runtime import persona as persona_mod
from ancilla_bot.runtime.persona import set_persona
from ancilla_bot.runtime.self_model import format_runtime_self_model


def test_self_model_has_persona_not_gpu(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("ANCILLA_PERSONAS_DIR", str(root / "personas"))
    monkeypatch.setenv("ANCILLA_ACTIVE_PERSONA_PATH", str(tmp_path / "active_persona.txt"))
    persona_mod.end_temporary_persona()
    set_persona("general")
    text = format_runtime_self_model()
    assert "active_persona:" in text
    assert "capabilities:" not in text  # ツール一覧は tools= で渡す
    assert "resources: local only" in text
    assert "gpu" not in text.lower()


def test_character_stable_across_personas(tmp_path: Path, monkeypatch, character_prompts):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(root / "workspace"))
    monkeypatch.setenv("ANCILLA_PERSONAS_DIR", str(root / "personas"))
    monkeypatch.setenv("ANCILLA_ACTIVE_PERSONA_PATH", str(tmp_path / "active_persona.txt"))
    persona_mod.end_temporary_persona()
    try:
        assert set_persona("general").startswith("Persona set to general")
        general = build_core_memory("- get_time: now")
        assert set_persona("researcher").startswith("Persona set to researcher")
        research = build_core_memory("- get_time: now")
    finally:
        set_persona("general")
        persona_mod.end_temporary_persona()
    assert "Precision Support AI Maid" in general
    assert "Precision Support AI Maid" in research
    assert "ご主人様" in general and "ご主人様" in research
    assert "Active persona: general" in general
    assert "Active persona: researcher" in research
    assert "Runtime self model" in research


def test_self_model_permissions_follow_mode_and_run(monkeypatch):
    """自己モデルの permissions は今のモードと実行の種類から作る（固定の文言で嘘をつかない）。"""
    from ancilla_bot.core.run_context import run_source

    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "auto")
    text = format_runtime_self_model()
    assert "approval_mode: auto" in text
    assert "  external_write: allow" in text and "  privileged: require_approval" in text
    token = run_source.set("heartbeat")
    try:
        text = format_runtime_self_model()
    finally:
        run_source.reset(token)
    assert "  external_write: deny" in text and "  privileged: deny" in text
