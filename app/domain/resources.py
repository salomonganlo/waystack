"""Fallback resources: what a step shows until search finds better ones, and when it fails.

Every skill of the skill graph has a hand-written link, official only when it is on the
domain of whoever owns the skill, and otherwise a guide labelled as such; a custom skill,
being unknown, gets a web search for its documentation.
"""

from dataclasses import dataclass
from urllib.parse import urlencode

from app.domain.gap import CustomSkillRef, SkillKey


@dataclass(frozen=True, slots=True)
class Resource:
    """A link to learning material for a step."""

    title: str
    url: str


@dataclass(frozen=True, slots=True)
class DocLink:
    """A skill's link: official documentation, or (`official=False`) a reputable guide."""

    url: str
    official: bool = True


SEARCH_URL = "https://duckduckgo.com/"

DOC_LINKS: dict[int, DocLink] = {
    1: DocLink("https://www.php.net/manual/en/"),
    4: DocLink("https://laravel.com/docs"),
    5: DocLink("https://dev.mysql.com/doc/"),
    7: DocLink("https://developer.mozilla.org/en-US/docs/Web/JavaScript", official=False),
    9: DocLink("https://react.dev/learn"),
    10: DocLink("https://vuejs.org/guide/introduction.html"),
    12: DocLink("https://www.mongodb.com/docs/"),
    13: DocLink("https://docs.docker.com/get-started/"),
    14: DocLink("https://www.postgresql.org/docs/current/"),
    17: DocLink("https://docs.aws.amazon.com/"),
    19: DocLink("https://redis.io/docs/latest/"),
    21: DocLink("https://developer.mozilla.org/en-US/docs/Web/HTML", official=False),
    22: DocLink("https://developer.mozilla.org/en-US/docs/Web/CSS", official=False),
    23: DocLink("https://api.jquery.com/"),
    24: DocLink("https://getbootstrap.com/docs/"),
    26: DocLink("https://www.typescriptlang.org/docs/"),
    33: DocLink("https://nodejs.org/docs/latest/api/"),
    41: DocLink("https://reactnative.dev/docs/getting-started"),
    42: DocLink("https://docs.flutter.dev/"),
    49: DocLink("https://expressjs.com/en/guide/routing.html"),
    52: DocLink("https://go.dev/doc/"),
    53: DocLink("https://developer.wordpress.org/"),
    56: DocLink("https://dev.java/learn/"),
    57: DocLink("https://docs.djangoproject.com/en/stable/"),
    58: DocLink("https://flask.palletsprojects.com/"),
    60: DocLink("https://www.atlassian.com/agile/project-management", official=False),
    68: DocLink("https://learn.microsoft.com/en-us/sql/sql-server/"),
    70: DocLink("https://graphql.org/learn/"),
    71: DocLink("https://microservices.io/patterns/microservices.html", official=False),
    72: DocLink("https://www.jenkins.io/doc/"),
    74: DocLink("https://learning.postman.com/docs/"),
    75: DocLink("https://docs.python.org/3/tutorial/"),
    78: DocLink("https://m3.material.io/foundations", official=False),
    80: DocLink("https://docs.spring.io/spring-boot/"),
    88: DocLink("https://kubernetes.io/docs/home/"),
    90: DocLink("https://en.cppreference.com/w/", official=False),
    91: DocLink("https://learn.microsoft.com/en-us/dotnet/csharp/"),
    92: DocLink("https://www.sqltutorial.org/", official=False),
    93: DocLink("https://docs.oracle.com/en/database/"),
    95: DocLink("https://docs.aws.amazon.com/lambda/"),
    96: DocLink("https://docs.aws.amazon.com/s3/"),
    97: DocLink("https://www.gnu.org/software/bash/manual/"),
    103: DocLink("https://learn.microsoft.com/en-us/azure/"),
    104: DocLink("https://learn.microsoft.com/en-us/dotnet/framework/"),
    110: DocLink("https://developer.android.com/docs"),
    111: DocLink("https://developer.apple.com/documentation/"),
    113: DocLink("https://nextjs.org/docs"),
    118: DocLink("https://help.figma.com/"),
    124: DocLink("https://kotlinlang.org/docs/home.html"),
    129: DocLink("https://tailwindcss.com/docs"),
    130: DocLink("https://learn.microsoft.com/en-us/power-bi/"),
    133: DocLink("https://cloud.google.com/docs"),
    134: DocLink("https://grafana.com/docs/grafana/latest/"),
    139: DocLink("https://firebase.google.com/docs"),
    150: DocLink("https://www.selenium.dev/documentation/"),
    152: DocLink("https://developer.hashicorp.com/terraform/docs"),
    156: DocLink("https://learn.microsoft.com/en-us/dotnet/core/"),
    163: DocLink("https://docs.nestjs.com/"),
    167: DocLink("https://numpy.org/doc/stable/"),
    173: DocLink("https://pandas.pydata.org/docs/"),
    177: DocLink("https://roadmap.sh/devops", official=False),
    179: DocLink("https://www.databricks.com/glossary/data-engineering", official=False),
    181: DocLink("https://angular.dev/overview"),
    186: DocLink("https://dart.dev/guides"),
    204: DocLink("https://www.kernel.org/doc/html/latest/admin-guide/"),
    221: DocLink("https://developer.mozilla.org/en-US/docs/Web/API", official=False),
    225: DocLink("https://support.atlassian.com/jira-software-cloud/"),
    231: DocLink("https://agilemanifesto.org/", official=False),
    232: DocLink("https://scrumguides.org/"),
    233: DocLink("https://git-scm.com/doc"),
    238: DocLink("https://www.rabbitmq.com/docs"),
    256: DocLink("https://www.json.org/json-en.html"),
    277: DocLink("https://sqlite.org/docs.html"),
    315: DocLink(
        "https://learn.microsoft.com/en-us/training/paths/data-analytics-microsoft/", official=False
    ),
    377: DocLink("https://developer.mozilla.org/en-US/docs/Glossary/REST", official=False),
    378: DocLink("https://docs.cypress.io/"),
    385: DocLink("https://scikit-learn.org/stable/user_guide.html", official=False),
    386: DocLink(
        "https://www.istqb.org/certifications/certified-tester-foundation-level", official=False
    ),
    388: DocLink("https://web.dev/learn/pwa/", official=False),
    414: DocLink("https://martinfowler.com/articles/practical-test-pyramid.html", official=False),
    430: DocLink("https://fastapi.tiangolo.com/tutorial/"),
    452: DocLink("https://jestjs.io/docs/getting-started"),
    454: DocLink(
        "https://help.tableau.com/current/guides/get-started-tutorial/en-us/get-started-tutorial-home.htm"
    ),
    505: DocLink(
        "https://www.mongodb.com/resources/basics/databases/nosql-explained", official=False
    ),
    521: DocLink("https://playwright.dev/docs/intro"),
    558: DocLink("https://platform.openai.com/docs/"),
    559: DocLink(
        "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview",
        official=False,
    ),
    612: DocLink("https://docs.langchain.com/oss/python/langchain/overview"),
    743: DocLink("https://learn.microsoft.com/en-us/microsoft-365/"),
    749: DocLink("https://learn.microsoft.com/en-us/power-platform/"),
    1159: DocLink("https://vite.dev/guide/"),
    1183: DocLink("https://docs.github.com/en/actions"),
    1203: DocLink("https://jwt.io/introduction", official=False),
    1226: DocLink("https://docs.github.com/en/copilot"),
    1285: DocLink("https://docs.gitlab.com/"),
    1319: DocLink("https://docs.langchain.com/oss/python/deepagents/rag", official=False),
    1336: DocLink("https://developers.google.com/machine-learning/crash-course", official=False),
    1491: DocLink("https://learn.microsoft.com/en-us/azure/devops/"),
    1574: DocLink("https://huyenchip.com/2025/01/07/agents.html", official=False),
    1628: DocLink("https://code.claude.com/docs/en/overview"),
}
"""Graph skill id → its documentation link, flagged when it is not the official docs."""


def fallback_resources(skill: SkillKey, name: str) -> tuple[Resource, ...]:
    """A step's resources without search: its docs link, labelled honestly, or a search link."""
    if isinstance(skill, CustomSkillRef):
        query = urlencode({"q": f"{name} official documentation"})
        return (Resource(f"Search: {name} documentation", f"{SEARCH_URL}?{query}"),)
    link = DOC_LINKS[skill]
    label = "official documentation" if link.official else "guide"
    return (Resource(f"{name} {label}", link.url),)
