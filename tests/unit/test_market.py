"""Market demand rules: which search results count as job posts, and what they say (#108)."""

from datetime import date, timedelta

import pytest

from app.domain.gap import CustomSkillRef, SkillKey, TargetSkill
from app.domain.market import (
    ALLOWLIST,
    MAX_MINIMUM_SAMPLE,
    MIN_MINIMUM_SAMPLE,
    MarketSuggestion,
    NewSkill,
    Post,
    PostReading,
    PostSkill,
    PostSkills,
    Requirement,
    SearchScope,
    kept_posts,
    market_suggestions,
    mention_counts,
    new_skill_demand,
    nice_counts,
    percent,
    required_counts,
    sample_explanation,
    search_plan,
    skill_counts,
    validated_reading,
    weighted_order,
    with_candidates_resolved,
)
from app.domain.profile import Level
from app.domain.skill_matcher import SkillMatcher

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


def test_a_post_the_database_cannot_store_is_left_out() -> None:
    url = "https://boards.greenhouse.io/medora/jobs/1"

    assert kept(result(url, "Backend\x00 Engineer"), result(url + "\x00", "Engineer")) == []
    assert kept(result(url, "Backend\ud800 Engineer")) == []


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
    ordered = weighted_order(targets, {4: 5, 2: 5, CustomSkillRef(3): 9})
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
        "https://[jobs.lever.co/medora/1",
        "https://jobs.lever.co]/medora/1",
        "https://[not-an-address]/medora/1",
        "https:///medora/1",
    ],
)
def test_a_result_that_is_not_an_http_link_is_dropped(url: str) -> None:
    good = result("https://jobs.lever.co/medora/2", "Data Engineer")

    assert [post.title for post in kept(result(url, "Backend Engineer at Medora"), good)] == [
        "Data Engineer"
    ]


def test_an_impossible_date_is_as_good_as_none() -> None:
    url = "https://jobs.lever.co/medora/1"

    (post,) = kept(result(url, "Engineer", published=f"Mon, 7 Dec 2026 10:00:00 +{'9' * 15}"))

    assert post.published is None


# --- The LLM's reading of a post (#109) ----------------------------------------------------

NAMES = {1: "Docker", 2: "PostgreSQL", CustomSkillRef(7): "Rust"}


def read(**asked: str) -> PostReading:
    answer = PostSkills(
        skills=[PostSkill(name=name, requirement=Requirement(kind)) for name, kind in asked.items()]
    )
    return validated_reading(answer, SkillMatcher(NAMES))


def test_known_skills_are_required_or_nice_and_unknown_names_are_candidates() -> None:
    reading = read(docker="required", Postgres="nice_to_have", Rust="required", Cobol="required")

    assert reading.required == {1, CustomSkillRef(7)}  # a custom skill counts; an alias too
    assert reading.nice == {2}
    assert reading.candidates == ("Cobol",)


def test_unknown_names_keep_whether_the_post_requires_them() -> None:
    reading = read(Cobol="required", Zig="nice_to_have")

    assert (reading.candidates, reading.nice_candidates) == (("Cobol",), ("Zig",))


def test_a_skill_listed_twice_counts_once_and_required_wins() -> None:
    answer = PostSkills(
        skills=[
            PostSkill(name="Docker", requirement=Requirement.NICE_TO_HAVE),
            PostSkill(name=" docker ", requirement=Requirement.REQUIRED),
            PostSkill(name="Zig", requirement=Requirement.REQUIRED),
            PostSkill(name="zig", requirement=Requirement.NICE_TO_HAVE),
        ]
    )

    reading = validated_reading(answer, SkillMatcher(NAMES))

    assert (reading.required, reading.nice, reading.candidates) == ({1}, frozenset(), ("Zig",))


def test_candidates_are_few_and_short() -> None:
    names = [f"Skill{i}" for i in range(30)] + ["x" * 61, "  "]
    answer = PostSkills(
        skills=[PostSkill(name=name, requirement=Requirement.REQUIRED) for name in names]
    )

    reading = validated_reading(answer, SkillMatcher(NAMES))

    assert reading.candidates == tuple(f"Skill{i}" for i in range(10))


def test_a_skill_name_only_matches_whole_and_exact() -> None:
    assert read(**{"Docker and more": "required"}).required == frozenset()


def post(*, required: tuple[int, ...] = (), nice: tuple[int, ...] = ()) -> Post:
    return Post("c", "t", "lever.co", None, "https://x", frozenset(required), frozenset(nice))


def test_required_counts_one_and_nice_to_have_half_and_a_post_counts_once_per_skill() -> None:
    posts = [post(required=(1,), nice=(2,)), post(nice=(1, 2)), post(required=(1,), nice=(1,))]

    assert required_counts(posts) == {1: 2}
    assert nice_counts(posts) == {2: 2, 1: 1}  # required wins in the third post
    assert skill_counts(posts) == {1: 2.5, 2: 1.0}


def test_the_demand_of_a_skill_orders_the_targets() -> None:
    targets = [TargetSkill(1, Level.INTERMEDIATE, 1), TargetSkill(2, Level.INTERMEDIATE, 2)]

    ordered = weighted_order(targets, {1: 0.5, 2: 1.0})

    assert [target.skill_id for target in ordered] == [2, 1]


def test_suggestions_are_the_unknown_skills_in_a_fifth_of_the_posts_most_asked_first() -> None:
    counts: dict[SkillKey, int] = {1: 50, 2: 20, 3: 19, 4: 80, CustomSkillRef(7): 30}

    found = market_suggestions(counts, counts, 100, known={4})

    assert found == [
        MarketSuggestion(1, 50, 50),
        MarketSuggestion(CustomSkillRef(7), 30, 30),
        MarketSuggestion(2, 20, 20),
    ]  # 19% is too rare, 4 is known


def test_suggestions_stop_at_five_and_need_posts() -> None:
    counts: dict[SkillKey, int] = {skill: 90 - skill for skill in range(1, 9)}

    assert [found.skill for found in market_suggestions(counts, counts, 100, known=())] == [
        1,
        2,
        3,
        4,
        5,
    ]
    assert market_suggestions(counts, counts, 0, known=()) == []


def test_suggestions_rank_by_demand_and_say_how_many_posts_mention_the_skill() -> None:
    demand: dict[SkillKey, float] = {1: 12.5, 2: 9.5, 3: 30.0}  # of 50 posts: 25%, 19%, 60%
    mentions: dict[SkillKey, int] = {1: 25, 2: 19, 3: 30}

    found = market_suggestions(demand, mentions, 50, known=())

    assert found == [MarketSuggestion(3, 30, 60), MarketSuggestion(1, 25, 25)]


def test_mention_counts_are_the_posts_listing_a_skill_as_required_or_nice() -> None:
    posts = [post(required=(1,), nice=(2,)), post(nice=(1, 2)), post(required=(1,), nice=(1,))]

    assert mention_counts(posts) == {1: 3, 2: 2}


def test_stored_candidates_too_long_or_blank_are_never_new_skills() -> None:
    posts = [
        Post("A", "t", "s", None, "u", candidates=("Zig", " ", "T" * 61)),
        Post("B", "t", "s", None, "u", candidates=(" zig ",)),
    ]

    found = new_skill_demand(posts)

    assert (found.demand, found.mentions) == ({NewSkill("Zig"): 2.0}, {NewSkill("Zig"): 2})


def test_a_new_name_weighs_like_a_skill_required_or_nice_once_per_post() -> None:
    posts = [
        Post("A", "t", "s", None, "u", candidates=("Zig",), nice_candidates=("zig", "Odin")),
        Post("B", "t", "s", None, "u", nice_candidates=("ODIN",)),
    ]

    found = new_skill_demand(posts)

    assert found.demand == {NewSkill("Zig"): 1.0, NewSkill("Odin"): 1.0}  # 1; 0.5 + 0.5
    assert found.mentions == {NewSkill("Zig"): 1, NewSkill("Odin"): 2}


def test_a_candidate_naming_a_known_skill_counts_as_that_skill_as_the_post_asked() -> None:
    posts = [
        Post(
            "A",
            "t",
            "s",
            None,
            "u",
            skills=frozenset({1}),
            candidates=("\uff32\uff25\uff24\uff29\uff33", "Zig"),
        ),
        Post("B", "t", "s", None, "u", nice=frozenset({1}), candidates=("redis",)),
        Post("C", "t", "s", None, "u", nice_candidates=("Redis", "Odin")),
    ]

    resolved = with_candidates_resolved(posts, {"redis": 1})

    assert [
        (post.skills, post.nice, post.candidates, post.nice_candidates) for post in resolved
    ] == [
        ({1}, frozenset(), ("Zig",), ()),
        ({1}, frozenset(), (), ()),  # required wins
        (frozenset(), {1}, (), ("Odin",)),  # nice to have stays nice to have
    ]
