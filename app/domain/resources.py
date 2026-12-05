"""Fallback resources: what a step shows until search finds better ones, and when it fails.

Every skill of the skill graph has a hand-written link to its official documentation;
a custom skill, being unknown, gets a web search for its documentation.
"""

from dataclasses import dataclass
from urllib.parse import urlencode

from app.domain.gap import CustomSkillRef, SkillKey


@dataclass(frozen=True, slots=True)
class Resource:
    """A link to learning material for a step."""

    title: str
    url: str


SEARCH_URL = "https://duckduckgo.com/"

OFFICIAL_DOCS: dict[int, str] = {
    1: "https://www.php.net/manual/en/",
    4: "https://laravel.com/docs",
    5: "https://dev.mysql.com/doc/",
    7: "https://developer.mozilla.org/en-US/docs/Web/JavaScript",
    9: "https://react.dev/learn",
    10: "https://vuejs.org/guide/introduction.html",
    12: "https://www.mongodb.com/docs/",
    13: "https://docs.docker.com/get-started/",
    14: "https://www.postgresql.org/docs/current/",
    17: "https://docs.aws.amazon.com/",
    19: "https://redis.io/docs/latest/",
    21: "https://developer.mozilla.org/en-US/docs/Web/HTML",
    22: "https://developer.mozilla.org/en-US/docs/Web/CSS",
    23: "https://api.jquery.com/",
    24: "https://getbootstrap.com/docs/",
    26: "https://www.typescriptlang.org/docs/",
    33: "https://nodejs.org/docs/latest/api/",
    41: "https://reactnative.dev/docs/getting-started",
    42: "https://docs.flutter.dev/",
    49: "https://expressjs.com/en/guide/routing.html",
    52: "https://go.dev/doc/",
    53: "https://developer.wordpress.org/",
    56: "https://dev.java/learn/",
    57: "https://docs.djangoproject.com/en/stable/",
    58: "https://flask.palletsprojects.com/",
    60: "https://www.pmi.org/learning/library",
    68: "https://learn.microsoft.com/en-us/sql/sql-server/",
    70: "https://graphql.org/learn/",
    71: "https://microservices.io/patterns/microservices.html",
    72: "https://www.jenkins.io/doc/",
    74: "https://learning.postman.com/docs/",
    75: "https://docs.python.org/3/tutorial/",
    78: "https://m3.material.io/foundations",
    80: "https://docs.spring.io/spring-boot/",
    88: "https://kubernetes.io/docs/home/",
    90: "https://en.cppreference.com/w/",
    91: "https://learn.microsoft.com/en-us/dotnet/csharp/",
    92: "https://www.sqltutorial.org/",
    93: "https://docs.oracle.com/en/database/",
    95: "https://docs.aws.amazon.com/lambda/",
    96: "https://docs.aws.amazon.com/s3/",
    97: "https://www.gnu.org/software/bash/manual/",
    103: "https://learn.microsoft.com/en-us/azure/",
    104: "https://learn.microsoft.com/en-us/dotnet/framework/",
    110: "https://developer.android.com/docs",
    111: "https://developer.apple.com/documentation/",
    113: "https://nextjs.org/docs",
    118: "https://help.figma.com/",
    124: "https://kotlinlang.org/docs/home.html",
    129: "https://tailwindcss.com/docs",
    130: "https://learn.microsoft.com/en-us/power-bi/",
    133: "https://cloud.google.com/docs",
    134: "https://grafana.com/docs/grafana/latest/",
    139: "https://firebase.google.com/docs",
    150: "https://www.selenium.dev/documentation/",
    152: "https://developer.hashicorp.com/terraform/docs",
    156: "https://learn.microsoft.com/en-us/dotnet/core/",
    163: "https://docs.nestjs.com/",
    167: "https://numpy.org/doc/stable/",
    173: "https://pandas.pydata.org/docs/",
    177: "https://roadmap.sh/devops",
    179: "https://www.databricks.com/glossary/data-engineering",
    181: "https://angular.dev/overview",
    186: "https://dart.dev/guides",
    204: "https://www.kernel.org/doc/html/latest/admin-guide/",
    221: "https://developer.mozilla.org/en-US/docs/Web/API",
    225: "https://support.atlassian.com/jira-software-cloud/",
    231: "https://agilemanifesto.org/",
    232: "https://scrumguides.org/",
    233: "https://git-scm.com/doc",
    238: "https://www.rabbitmq.com/docs",
    256: "https://www.json.org/json-en.html",
    277: "https://sqlite.org/docs.html",
    315: "https://learn.microsoft.com/en-us/training/paths/data-analytics-microsoft/",
    377: "https://developer.mozilla.org/en-US/docs/Glossary/REST",
    378: "https://docs.cypress.io/",
    385: "https://scikit-learn.org/stable/user_guide.html",
    386: "https://www.istqb.org/certifications/certified-tester-foundation-level",
    388: "https://web.dev/learn/pwa/",
    414: "https://martinfowler.com/articles/practical-test-pyramid.html",
    430: "https://fastapi.tiangolo.com/tutorial/",
    452: "https://jestjs.io/docs/getting-started",
    454: "https://help.tableau.com/current/guides/get-started-tutorial/en-us/",
    505: "https://www.mongodb.com/resources/basics/databases/nosql-explained",
    521: "https://playwright.dev/docs/intro",
    558: "https://platform.openai.com/docs/",
    559: "https://docs.anthropic.com/en/docs/build-with-claude/prompt-engineering/overview",
    612: "https://python.langchain.com/docs/",
    743: "https://learn.microsoft.com/en-us/microsoft-365/",
    749: "https://learn.microsoft.com/en-us/power-platform/",
    1159: "https://vite.dev/guide/",
    1183: "https://docs.github.com/en/actions",
    1203: "https://jwt.io/introduction",
    1226: "https://docs.github.com/en/copilot",
    1285: "https://docs.gitlab.com/",
    1319: "https://python.langchain.com/docs/tutorials/rag/",
    1336: "https://developers.google.com/machine-learning/crash-course",
    1491: "https://learn.microsoft.com/en-us/azure/devops/",
    1574: "https://huyenchip.com/2025/01/07/agents.html",
    1628: "https://docs.anthropic.com/en/docs/claude-code/overview",
}
"""Graph skill id → its official documentation (or the closest authoritative guide)."""


def fallback_resources(skill: SkillKey, name: str) -> tuple[Resource, ...]:
    """The resources a step gets without search: official docs, or a search link."""
    if isinstance(skill, CustomSkillRef):
        query = urlencode({"q": f"{name} official documentation"})
        return (Resource(f"Search: {name} documentation", f"{SEARCH_URL}?{query}"),)
    return (Resource(f"{name} official documentation", OFFICIAL_DOCS[skill]),)
