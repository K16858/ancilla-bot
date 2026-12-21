import json
import os

import pytest

from ancilla_bot.core.run_context import run_source
from ancilla_bot.notes import tools as nt
from ancilla_bot.runtime import capability, policy


@pytest.fixture
def vault(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    v.mkdir()
    monkeypatch.setenv("ANCILLA_NOTES_DIR", str(v))
    return v


def _w(v, rel, text):
    p = v / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="")
    return p


def test_pack_loads_and_tools_register():
    import ancilla_bot.tools.defs  # noqa: F401
    from ancilla_bot.packs import load_packs
    from ancilla_bot.tools.spec import TOOL_REGISTRY

    assert "notes" in [p.name for p in load_packs()]
    assert {"notes_search", "notes_read", "notes_append"} <= set(TOOL_REGISTRY)


def test_availability(tmp_path, monkeypatch):
    monkeypatch.delenv("ANCILLA_NOTES_DIR", raising=False)
    assert capability.tool_available("notes_search") is False
    monkeypatch.setenv("ANCILLA_NOTES_DIR", str(tmp_path / "missing"))
    assert capability.tool_available("notes_append") is False
    monkeypatch.setenv("ANCILLA_NOTES_DIR", str(tmp_path))
    assert all(capability.tool_available(n) for n in ("notes_search", "notes_read", "notes_append"))


def _search(q, **kw):
    return json.loads(nt.notes_search(q, **kw))


def test_search_title_heading_body_and_skips(vault):
    _w(vault, "alpha.md", "nothing\n")
    _w(vault, "b.md", "# x\n## Alpha plan\n")
    _w(vault, "c.md", "intro\nthe ALPHA wolf\n")
    _w(vault, ".obsidian/d.md", "alpha")
    _w(vault, "sub/.trash/e.md", "alpha")
    _w(vault, "big.md", "alpha " + "x" * nt.MAX_FILE_BYTES)
    _w(vault, "n.txt", "alpha")
    r = _search("alpha")["results"]
    assert [x["path"] for x in r] == ["alpha.md", "b.md", "c.md"]
    assert r[1]["title"] == "x" and "ALPHA wolf" in r[2]["snippet"]
    assert len(_search("alpha", limit=2)["results"]) == 2


def test_search_scan_cap(vault, monkeypatch):
    for i in range(5):
        _w(vault, f"n{i}.md", "hit")
    monkeypatch.setattr(nt, "MAX_FILES", 3)
    out = _search("hit", limit=50)
    assert len(out["results"]) == 3 and "note" in out


def test_read_confinement(vault, tmp_path):
    _w(vault, "a/ok.md", "hello")
    (tmp_path / "secret.md").write_text("s", encoding="utf-8")
    _w(vault, "x.txt", "t")
    assert nt.notes_read("a/ok.md") == "hello"
    for bad in ("../secret.md", str(tmp_path / "secret.md"), "/etc/x.md", "x.txt", "a/../../secret.md", ".obsidian/a.md"):
        assert nt.notes_read(bad).startswith("Error"), bad
    try:
        os.symlink(tmp_path / "secret.md", vault / "link.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlink not available")
    assert nt.notes_read("link.md").startswith("Error")
    assert _search("s")["results"] == [] or all(x["path"] != "link.md" for x in _search("s")["results"])


def test_linked_folder_outside_vault_is_not_reached(vault, tmp_path):
    out = tmp_path / "outside"
    out.mkdir()
    (out / "secret.md").write_text("TOPSECRET", encoding="utf-8")
    _w(vault, "in.md", "TOPSECRET inside")
    try:
        if os.name == "nt":  # Windows はシンボリックリンクに権限が要るので、権限の要らないジャンクションで
            import _winapi

            _winapi.CreateJunction(str(out), str(vault / "link"))
        else:
            os.symlink(out, vault / "link", target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("linked folder not available")
    assert [x["path"] for x in _search("TOPSECRET")["results"]] == ["in.md"]  # 中は見つかり、外は出ない
    assert nt.notes_read("link/secret.md").startswith("Error")
    assert nt.notes_append("link/secret.md", "x").startswith("Error")
    assert (out / "secret.md").read_text(encoding="utf-8") == "TOPSECRET"


def test_append_existing_new_and_folders(vault):
    _w(vault, "a.md", "# A\nold\n")
    assert "追記" in nt.notes_append("a.md", "new")
    assert (vault / "a.md").read_text(encoding="utf-8") == "# A\nold\n\nnew\n"
    assert "新規" in nt.notes_append("deep/er/n.md", "hi")
    assert (vault / "deep/er/n.md").read_text(encoding="utf-8") == "hi\n"
    assert not [p for p in vault.rglob("*.tmp")]


def test_append_keeps_crlf(vault):
    _w(vault, "w.md", "a\r\nb\r\n")
    nt.notes_append("w.md", "c")
    assert (vault / "w.md").read_bytes() == b"a\r\nb\r\n\r\nc\r\n"


def test_append_under_heading(vault):
    _w(vault, "h.md", "# T\n## Log\nl1\n\n### sub\ns1\n## Next\nn1\n")
    nt.notes_append("h.md", "l2", heading="## Log")
    assert (vault / "h.md").read_text(encoding="utf-8") == "# T\n## Log\nl1\n\n### sub\ns1\n\nl2\n\n## Next\nn1\n"
    nt.notes_append("h.md", "n2", heading="Next")
    assert (vault / "h.md").read_text(encoding="utf-8").endswith("## Next\nn1\n\nn2\n")
    nt.notes_append("h.md", "z", heading="## New")
    assert (vault / "h.md").read_text(encoding="utf-8").endswith("n2\n\n## New\n\nz\n")


def test_append_rejects(vault, tmp_path):
    p = _w(vault, "a.md", "keep\n")
    assert nt.notes_append("../o.md", "x").startswith("Error")
    assert nt.notes_append("a.txt", "x").startswith("Error")
    assert nt.notes_append("a.md", "x" * (nt.MAX_APPEND_BYTES + 1)).startswith("Error")
    assert nt.notes_append("a.md", "  ").startswith("Error")
    assert p.read_text(encoding="utf-8") == "keep\n"
    assert not (tmp_path / "o.md").exists()


def test_effects_and_policy():
    import ancilla_bot.tools.defs  # noqa: F401

    assert capability.effect_for("notes_search") == "local_read"
    assert capability.effect_for("notes_read") == "local_read"
    assert capability.effect_for("notes_append") == "local_write"
    tok = run_source.set("routine")
    try:
        assert policy.decide("notes_append").verdict == policy.ALLOW
    finally:
        run_source.reset(tok)
