"""The shared skill matcher: skills found in free text, by name and alias (#108)."""

from app.domain.gap import CustomSkillRef
from app.domain.skill_matcher import SkillMatcher

NAMES = {
    1: "Python",
    2: "Java",
    3: "JavaScript",
    4: "C++",
    5: "Node.js",
    6: "PostgreSQL",
    7: "Kubernetes",
    8: "React",
    9: "React Native",
    CustomSkillRef(3): "Rust",
}
MATCHER = SkillMatcher(NAMES, {"postgres": "PostgreSQL", "k8s": "Kubernetes", "js": "JavaScript"})


def test_names_match_whatever_the_case() -> None:
    assert MATCHER.find("We use PYTHON and kubernetes daily") == {1, 7}


def test_a_name_inside_a_longer_word_does_not_match() -> None:
    assert MATCHER.find("JavaScript, a Pythonic mindset, Javanese food") == {3}


def test_names_with_symbols_match_at_word_boundaries() -> None:
    assert MATCHER.find("Strong C++, Node.js; no Java") == {2, 4, 5}


def test_an_alias_finds_its_skill() -> None:
    assert MATCHER.find("Postgres, k8s and JS") == {6, 7, 3}


def test_a_custom_skill_is_found_by_its_name() -> None:
    assert MATCHER.find("Rust is a plus") == {CustomSkillRef(3)}


def test_a_skill_counts_once_however_often_it_appears() -> None:
    assert MATCHER.find("Python python PYTHON Postgres postgres") == {1, 6}


def test_a_longer_skill_name_does_not_hide_the_shorter_one() -> None:
    assert MATCHER.find("React Native apps") == {8, 9}


def test_text_without_skills_matches_nothing() -> None:
    assert MATCHER.find("Great culture, remote first") == frozenset()
