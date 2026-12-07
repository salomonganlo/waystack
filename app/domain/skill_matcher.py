"""The shared skill matcher: which known skills a text names.

It knows skills by name, plus a small alias list ("Postgres", "k8s", "JS"). It takes the
names to look for, so it is independent of job posts: the CV import reuses it. Pure: no I/O.
"""

import re
from collections.abc import Mapping

from app.domain.gap import SkillKey

ALIASES = {
    "postgres": "PostgreSQL",
    "k8s": "Kubernetes",
    "js": "JavaScript",
    "ts": "TypeScript",
    "nodejs": "Node.js",
    "reactjs": "React.js",
    "vuejs": "Vue.js",
    "nextjs": "Next.js",
    "mongo": "MongoDB",
    "amazon web services": "AWS",
    "dotnet": ".NET",
}
"""Alias → the skill name it stands for; an alias whose skill is unknown is ignored."""


class SkillMatcher:
    """Finds the skills among `names` (key → name) in a text, case-insensitively and on
    word boundaries, so "Java" is not found inside "JavaScript". A skill is found once
    however often it appears; a longer name never hides a shorter one."""

    def __init__(self, names: Mapping[SkillKey, str], aliases: Mapping[str, str] = ALIASES) -> None:
        by_name: dict[str, list[SkillKey]] = {}
        for key, name in names.items():
            by_name.setdefault(name.casefold(), []).append(key)
        terms: dict[str, list[SkillKey]] = {term: list(keys) for term, keys in by_name.items()}
        for alias, name in aliases.items():
            if keys := by_name.get(name.casefold()):
                terms.setdefault(alias.casefold(), []).extend(keys)
        self._terms = terms
        self._patterns = [
            (re.compile(rf"(?<![\w.]){re.escape(term)}(?!\w)", re.IGNORECASE), keys)
            for term, keys in terms.items()
        ]

    def find(self, text: str) -> frozenset[SkillKey]:
        return frozenset(
            key for pattern, keys in self._patterns if pattern.search(text) for key in keys
        )

    def resolve(self, name: str) -> frozenset[SkillKey]:
        """The skills a name stands for exactly (a skill's name or alias, ignoring case and
        surrounding space); none when it is not one of `names`."""
        return frozenset(self._terms.get(" ".join(name.split()).casefold(), ()))
