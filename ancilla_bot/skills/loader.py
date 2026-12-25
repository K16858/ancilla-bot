"""
SKILL.md の発見と読み込み。
同梱 skills/ の名前は workspace から上書きできない。
workspace Skill は catalog 上の Capability だけを要求できる。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from ancilla_bot import settings
from ancilla_bot.cli.paths import get_workspace
from ancilla_bot.skills import drafts


@dataclass(frozen=True)
class SkillMeta:
    name: str
    description: str
    path: Path
    body: str
    version: int = 1
    requires_capabilities: tuple[str, ...] = ()
    recommended_personas: tuple[str, ...] = ()
    risk: str = "read_only"


def _split_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    rest = text[3:].lstrip("\n")
    end = rest.find("\n---")
    if end < 0:
        return {}, text
    raw = rest[:end]
    body = rest[end + 4 :].lstrip("\n")
    data = yaml.safe_load(raw) or {}
    if not isinstance(data, dict):
        return {}, text
    return data, body


def _load_skill_file(path: Path, dir_name: str) -> SkillMeta | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    meta, body = _split_frontmatter(text)
    name = str(meta.get("name") or dir_name).strip()
    description = str(meta.get("description") or "").strip()
    if not name:
        return None
    requires = meta.get("requires") if isinstance(meta.get("requires"), dict) else {}
    caps = requires.get("capabilities") if isinstance(requires, dict) else []
    if not isinstance(caps, list):
        caps = []
    personas = meta.get("recommended_personas")
    if not isinstance(personas, list):
        personas = []
    try:
        version = int(meta.get("version") or 1)
    except (TypeError, ValueError):
        version = 1
    risk = str(meta.get("risk") or "read_only").strip() or "read_only"
    status = str(meta.get("status") or "active").strip().lower() or "active"
    if status not in ("active", "trial"):  # trial は旧版の名残。active として読む
        return None
    return SkillMeta(
        name=name,
        description=description,
        path=path,
        body=body.strip(),
        version=version,
        requires_capabilities=tuple(str(c) for c in caps),
        recommended_personas=tuple(str(m) for m in personas),
        risk=risk,
    )


def _scan_dir(root: Path) -> dict[str, SkillMeta]:
    found: dict[str, SkillMeta] = {}
    if not root.is_dir():
        return found
    for child in sorted(root.iterdir()):
        skill_md = child / "SKILL.md"
        if not child.is_dir() or not skill_md.is_file():
            continue
        skill = _load_skill_file(skill_md, child.name)
        if skill is not None:
            found[skill.name] = skill
    return found


def _requires_known_capabilities(skill: SkillMeta) -> bool:
    from ancilla_bot.runtime.capability import get_capability

    return all(get_capability(name) is not None for name in skill.requires_capabilities)


def list_skills() -> list[SkillMeta]:
    bundled = Path(settings.get("ANCILLA_SKILLS_DIR"))
    workspace = get_workspace() / "skills"
    merged = _scan_dir(bundled)
    for name, skill in _scan_dir(workspace).items():
        if name in merged:
            continue
        if not _requires_known_capabilities(skill) or drafts.is_hidden(skill.path):
            continue
        merged[name] = skill
    from ancilla_bot.runtime.policy import agent_may_use

    # 外のエージェントの依頼では、使えない道具の要るスキルを見せない（できないことを約束するもとになる）
    usable = (s for s in merged.values() if all(agent_may_use(c) for c in s.requires_capabilities))
    return sorted(usable, key=lambda s: s.name)


def read_skill(name: str, **kwargs: object) -> str:
    _ = kwargs
    key = (name or "").strip()
    if not key:
        return "Error: name is required."
    for skill in list_skills():
        if skill.name == key:
            text = skill.body or skill.description
            if skill.recommended_personas:
                text += "\n\nRecommended personas: " + ", ".join(skill.recommended_personas)
            return text
    return f"Error: unknown skill: {key}"


def format_skills_catalog() -> str:
    skills = list_skills()
    if not skills:
        return ""
    from ancilla_bot.runtime.persona import get_active_persona

    priority = {name: i for i, name in enumerate(get_active_persona().preferred_skills)}
    skills = sorted(skills, key=lambda s: (priority.get(s.name, len(priority)), s.name))
    lines = ["## Available skills", ""]
    for skill in skills:
        desc = skill.description or "(no description)"
        lines.append(f"- {skill.name}: {desc}")
    return "\n".join(lines)
