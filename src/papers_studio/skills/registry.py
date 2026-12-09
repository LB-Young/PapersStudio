"""Skill registry loading SKILL.md workflows."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

BUILTIN_SKILLS_DIR = Path(__file__).resolve().parent / "builtin"


@dataclass(slots=True)
class SkillSpec:
    """Loaded skill metadata and instructions."""

    name: str
    description: str
    instructions: str


def _parse_skill_md(path: Path) -> SkillSpec:
    raw = path.read_text(encoding="utf-8")
    name = path.parent.name
    description = ""
    body = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) == 3:
            front, body = parts[1], parts[2].strip()
            for line in front.splitlines():
                if line.startswith("name:"):
                    name = line.split(":", 1)[1].strip()
                elif line.startswith("description:"):
                    description = line.split(":", 1)[1].strip()
    return SkillSpec(name=name, description=description, instructions=body)


class SkillRegistry:
    """Discovers built-in and user-defined SKILL.md workflows."""

    def __init__(self, extra_dirs: list[Path] | None = None) -> None:
        self._skills: dict[str, SkillSpec] = {}
        dirs = [BUILTIN_SKILLS_DIR, *(extra_dirs or [])]
        for base in dirs:
            if not base.is_dir():
                continue
            for skill_md in sorted(base.glob("*/SKILL.md")):
                spec = _parse_skill_md(skill_md)
                self._skills[spec.name] = spec

    def get(self, name: str) -> SkillSpec | None:
        return self._skills.get(name)

    def list_names(self) -> list[str]:
        return list(self._skills.keys())

    def summary_prompt(self) -> str:
        lines = ["可用 Skills（可通过 `load_skill` 工具加载完整流程）："]
        for s in self._skills.values():
            lines.append(f"- `{s.name}`: {s.description}")
        return "\n".join(lines)
