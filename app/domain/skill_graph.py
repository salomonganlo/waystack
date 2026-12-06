"""The skill graph: a fixed tree of skills where each skill may have one parent.

The source file may list a parent after its children, so the whole index is built
before any parent is resolved.
"""

import json
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Self

PATH_SEPARATOR = " › "


class SkillGraphError(ValueError):
    """The skill graph file is inconsistent (missing parent, cycle, duplicate id)."""


@dataclass(frozen=True, slots=True)
class Skill:
    id: int
    name: str
    parent_id: int | None


def skill_name_key(name: str) -> str:
    """The key two skill names are the same skill by: Unicode case, width and spacing folded.

    "Ärlang", " ärlang " and "ÄRLANG" share one key, and so do full-width "PYTHON" and "Python".
    """
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


class SkillGraph:
    """Read-only index over the skills, with lookup by id, by name and by ancestry."""

    def __init__(self, skills: Iterable[Skill]) -> None:
        self._by_id: dict[int, Skill] = {}
        for skill in skills:
            if skill.id in self._by_id:
                raise SkillGraphError(f"duplicate skill id {skill.id}")
            self._by_id[skill.id] = skill
        self._by_name = {skill_name_key(skill.name): skill for skill in self._by_id.values()}
        self._ancestors = {skill_id: self._walk_up(skill_id) for skill_id in self._by_id}

    @classmethod
    def from_records(cls, records: Iterable[Mapping[str, object]]) -> Self:
        return cls(
            Skill(
                id=int(str(record["id"])),
                name=str(record["name"]),
                parent_id=None if record["parent_id"] is None else int(str(record["parent_id"])),
            )
            for record in records
        )

    def _walk_up(self, skill_id: int) -> tuple[Skill, ...]:
        chain: list[Skill] = []
        parent_id = self._by_id[skill_id].parent_id
        while parent_id is not None:
            parent = self._by_id.get(parent_id)
            if parent is None:
                raise SkillGraphError(f"skill {skill_id} has an unknown ancestor {parent_id}")
            if parent.id == skill_id or parent in chain:
                raise SkillGraphError(f"cycle in the skill graph at skill {skill_id}")
            chain.append(parent)
            parent_id = parent.parent_id
        return tuple(chain)

    def __len__(self) -> int:
        return len(self._by_id)

    def __iter__(self) -> Iterator[Skill]:
        return iter(self._by_id.values())

    def __contains__(self, skill_id: object) -> bool:
        return skill_id in self._by_id

    def __getitem__(self, skill_id: int) -> Skill:
        return self._by_id[skill_id]

    def find_by_name(self, name: str) -> Skill | None:
        """Find a skill by name, compared by `skill_name_key`."""
        return self._by_name.get(skill_name_key(name))

    def ancestors(self, skill_id: int) -> list[Skill]:
        """The parent chain of a skill, nearest parent first."""
        return list(self._ancestors[skill_id])

    def path_label(self, skill_id: int) -> str:
        """The skill with its parents from the root, e.g. "JavaScript › Node.js › Next.js"."""
        chain = [*reversed(self._ancestors[skill_id]), self._by_id[skill_id]]
        return PATH_SEPARATOR.join(skill.name for skill in chain)


def load_skill_graph(path: Path) -> SkillGraph:
    """Load the skill graph from its JSON file (a list of {id, name, parent_id})."""
    return SkillGraph.from_records(json.loads(path.read_text(encoding="utf-8")))
