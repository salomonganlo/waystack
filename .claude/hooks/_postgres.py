"""Which Postgres databases an agent may use, for guard_database (ADR 0004, #258).

An allowlist: the local Waystack server (a loopback host, port 54329) and the databases
`waystack_agent`, `waystack_scratch`, `waystack_test`, `waystack_scratch_<suffix>` and
`waystack_test_<suffix>`. Other products run Postgres on this machine, on other ports. These
functions only read text: they return why a command is refused, or None.
"""

from __future__ import annotations

import re

PORT = "54329"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# libpq reads these even when the address names a host: they lead to another server.
REDIRECTS = ("PGHOSTADDR", "PGSERVICE")
VARIABLES = ("PGHOST", "PGPORT", "PGDATABASE", *REDIRECTS)

NAME = re.compile(r"waystack_(?:agent|(?:scratch|test)(?:_[a-z0-9_]+)?)")
# No query, no percent-encoding, no `$`: each could change the host or the name.
URL = re.compile(
    r"(?:postgres|postgresql|postgresql\+psycopg)://"
    r"(?:[A-Za-z0-9_.~!*+=:-]+@)?"
    r"(?P<host>[a-z0-9.]+|\[::1\])(?::(?P<port>[0-9]+))?/(?P<name>[a-z0-9_]+)"
)


def allowed_url(url: str, ports: set[str]) -> bool:
    match = URL.fullmatch(url)
    return (
        match is not None
        and match["host"].strip("[]") in LOOPBACK
        and (match["port"] or "") in ports
        and NAME.fullmatch(match["name"]) is not None
    )


def redirect_problem(env: dict[str, str]) -> str | None:
    found = [name for name in REDIRECTS if env.get(name)]
    return f"has {found[0]} set, which can lead to another server" if found else None


def url_problem(url: str, env: dict[str, str]) -> str | None:
    """Why the app may not use this DATABASE_URL (any address that is not SQLite)."""
    if not allowed_url(url, {PORT}):
        return "is aimed at an address that is not a local agent, scratch or test database"
    return redirect_problem(env)
