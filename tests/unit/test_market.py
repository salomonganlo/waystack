"""Market demand rules: which search results count as job posts, and what they say (#108)."""

from datetime import date, timedelta

import pytest

from app.domain.gap import CustomSkillRef, SkillKey, TargetSkill
from app.domain.market import (
    ALLOWLIST,
    MAX_MINIMUM_SAMPLE,
    MIN_MINIMUM_SAMPLE,
    MarketSuggestion,
    Post,
    SearchScope,
    kept_posts,
    market_ordered,
    market_suggestions,
    percent,
    sample_explanation,
    search_plan,
)
from app.domain.profile import Level

TODAY = date(2026, 12, 7)


def result(
    url: str, title: str, score: float = 0.9, published: str | None = None
) -> dict[str, object]:
    found: dict[str, object] = {"url": url, "title": title, "content": "text", "score": score}
    if published:
        found["published_date"] = published
    return found


def kept(*results: dict[str, object], min_score: float = 0.5) -> list[Post]:
    return kept_posts(results, min_score=min_score, today=TODAY)


@pytest.mark.parametrize(
    ("url", "title", "company", "post_title"),
    [
        (
            "https://boards.greenhouse.io/medora/jobs/1",
            "Backend Engineer",
            "Medora",
            "Backend Engineer",
        ),
        (
            "https://job-boards.greenhouse.io/care-link/jobs/2",
            "Job Application for Backend Engineer at CareLink",
            "Care Link",
            "Backend Engineer",
        ),
        (
            "https://jobs.lever.co/pulsewise/abc",
            "Pulsewise - Backend Engineer",
            "Pulsewise",
            "Pulsewise - Backend Engineer",
        ),
        (
            "https://jobs.ashbyhq.com/pulse_wise/xyz",
            "Backend Engineer",
            "Pulse Wise",
            "Backend Engineer",
        ),
        (
            "https://weworkremotely.com/remote-jobs/medora-backend",
            "Backend Engineer at Medora | We Work Remotely",
            "Medora",
            "Backend Engineer",
        ),
        (
            "https://www.linkedin.com/jobs/view/3",
            "Medora hiring Backend Engineer in Remote | LinkedIn",
            "Medora",
            "Backend Engineer in Remote",
        ),
    ],
)
def test_the_company_comes_from_an_ats_url_or_from_a_board_title(
    url: str, title: str, company: str, post_title: str
) -> None:
    (post,) = kept(result(url, title))
    assert (post.company, post.title) == (company, post_title)


def test_a_post_whose_company_cannot_be_identified_is_dropped() -> None:
    assert kept(result("https://remotive.com/remote-jobs/dev/backend-9", "Backend Developer")) == []


def test_results_below_the_score_setting_are_dropped_before_anything_else() -> None:
    low = result("https://boards.greenhouse.io/medora/jobs/1", "Backend Engineer", score=0.49)
    ok = result("https://boards.greenhouse.io/medora/jobs/2", "Data Engineer", score=0.5)
    assert [post.title for post in kept(low, ok)] == ["Data Engineer"]
    assert kept(low, min_score=0.4) != []


def test_a_post_older_than_a_month_is_dropped_and_an_undated_one_kept() -> None:
    old = result(
        "https://jobs.lever.co/a/1", "Old", published=(TODAY - timedelta(days=31)).isoformat()
    )
    recent = result(
        "https://jobs.lever.co/b/2", "Recent", published=f"{TODAY - timedelta(days=3)}T08:00:00Z"
    )
    undated = result("https://jobs.lever.co/c/3", "Undated")
    assert [post.title for post in kept(old, recent, undated)] == ["Recent", "Undated"]
    assert kept(recent)[0].published == TODAY - timedelta(days=3)


def test_duplicates_by_company_and_title_count_once() -> None:
    first = result("https://boards.greenhouse.io/medora/jobs/1", "Backend Engineer")
    again = result("https://jobs.lever.co/MEDORA/9", "backend engineer ")
    other = result("https://jobs.lever.co/medora/10", "Data Engineer")
    assert [post.title for post in kept(first, again, other)] == [
        "Backend Engineer",
        "Data Engineer",
    ]


def test_a_post_records_its_site() -> None:
    (post,) = kept(result("https://www.linkedin.com/jobs/view/3", "Medora hiring SRE | LinkedIn"))
    assert post.site == "linkedin.com"


def test_the_allowlist_has_ats_hosts_and_curated_boards() -> None:
    for host in ("greenhouse.io", "lever.co", "ashbyhq.com", "weworkremotely.com", "remotive.com"):
        assert host in ALLOWLIST
    assert "wellfound.com" in ALLOWLIST and "linkedin.com" in ALLOWLIST


@pytest.mark.parametrize(
    ("found", "minimum", "margin", "recommended"),
    [
        (26, 20, 22, 26),  # 1.96 * sqrt(0.25 / 20) = 21.9 points
        (8, 20, 22, 10),  # never below 10
        (80, 50, 14, 50),  # 1.96 * sqrt(0.25 / 50) = 13.9 points
        (10, 10, 31, 10),
    ],
)
def test_the_sample_explanation_is_computed(
    found: int, minimum: int, margin: int, recommended: int
) -> None:
    explanation = sample_explanation(found, minimum)
    assert (explanation.margin_points, explanation.found, explanation.recommended_minimum) == (
        margin,
        found,
        recommended,
    )
    assert MIN_MINIMUM_SAMPLE <= explanation.recommended_minimum <= MAX_MINIMUM_SAMPLE


def test_percent_rounds_the_share_of_posts() -> None:
    assert (percent(21, 26), percent(0, 26), percent(1, 0)) == (81, 0, 0)


def test_the_search_goes_from_the_target_domain_to_domain_experience_to_the_role_alone() -> None:
    assert search_plan("Space Tech", "fintech") == [
        SearchScope.TARGET_DOMAIN.at("Space Tech"),
        SearchScope.DOMAIN_EXPERIENCE.at("fintech"),
        SearchScope.ROLE_ALONE.at(None),
    ]


def test_an_experience_domain_that_is_the_target_domain_with_other_case_is_not_searched_twice() -> (
    None
):
    assert search_plan("space tech", "  Space   Tech ") == [
        SearchScope.TARGET_DOMAIN.at("space tech"),
        SearchScope.ROLE_ALONE.at(None),
    ]


def test_without_a_target_domain_the_role_is_searched_alone() -> None:
    assert search_plan(None, "fintech") == [SearchScope.ROLE_ALONE.at(None)]


def test_ecommerce_and_e_commerce_stay_separate_domains() -> None:
    assert len(search_plan("ecommerce", "e-commerce")) == 3


def test_targets_follow_market_demand_and_ties_keep_template_priority() -> None:
    targets = [
        TargetSkill(1, Level.INTERMEDIATE, 1),
        TargetSkill(2, Level.INTERMEDIATE, 2),
        TargetSkill(CustomSkillRef(3), Level.BEGINNER, 3),
        TargetSkill(4, Level.BEGINNER, 4),
    ]
    ordered = market_ordered(targets, {4: 5, 2: 5, CustomSkillRef(3): 9})
    assert [(t.skill_id, t.priority) for t in ordered] == [
        (CustomSkillRef(3), 1),
        (2, 2),
        (4, 3),
        (1, 4),
    ]


def test_a_host_that_only_ends_like_an_allowed_one_is_not_an_ats() -> None:
    assert kept(result("https://notgreenhouse.io/medora/jobs/1", "Backend Engineer")) == []
    assert kept(result("https://evil-lever.co/medora/1", "Backend Engineer")) == []


def test_a_subdomain_of_an_allowed_host_is_that_site() -> None:
    (post,) = kept(result("https://boards.greenhouse.io/medora/jobs/1", "Backend Engineer"))
    assert post.site == "greenhouse.io"


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)//jobs.lever.co/medora/1",
        "ftp://jobs.lever.co/medora/1",
        "//jobs.lever.co/medora/1",
        "data:text/html,jobs.lever.co",
    ],
)
def test_a_result_that_is_not_an_http_link_is_dropped(url: str) -> None:
    assert kept(result(url, "Backend Engineer at Medora")) == []


def test_suggestions_are_the_unknown_skills_in_a_fifth_of_the_posts_most_asked_first() -> None:
    counts: dict[SkillKey, int] = {1: 50, 2: 20, 3: 19, 4: 80, CustomSkillRef(7): 30}

    found = market_suggestions(counts, 100, known={4})

    assert found == [
        MarketSuggestion(1, 50, 50),
        MarketSuggestion(CustomSkillRef(7), 30, 30),
        MarketSuggestion(2, 20, 20),
    ]  # 19% is too rare, 4 is known


def test_suggestions_stop_at_five_and_need_posts() -> None:
    counts: dict[SkillKey, int] = {skill: 90 - skill for skill in range(1, 9)}

    assert [found.skill for found in market_suggestions(counts, 100, known=())] == [1, 2, 3, 4, 5]
    assert market_suggestions(counts, 0, known=()) == []
