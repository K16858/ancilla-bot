from ancilla_bot.heartbeat import db


def _rows() -> str:
    return db.manage_state("audit_log", "select", {"limit": 50})


def test_audit_log_is_read_only_for_tools():
    db.append_audit_log("seed_tool", "seed")
    before = _rows()
    assert "seed_tool" in before
    for op, payload in (
        ("insert", {"tool_name": "evil"}),
        ("update", {"id": 1, "tool_name": "evil"}),
        ("delete", {"id": 1}),
    ):
        assert db.manage_state("audit_log", op, payload).startswith("Error: audit_log is read-only")
    assert _rows() == before


def test_append_audit_log_still_works():
    db.append_audit_log("core_tool", "args")
    assert "core_tool" in _rows()
