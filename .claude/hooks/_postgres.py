"""Which Postgres databases an agent may use, for guard_database (ADR 0004, #258).

An allowlist: the local Waystack server (a loopback host, port 54329) and the databases
`waystack_agent`, `waystack_scratch`, `waystack_test`, `waystack_scratch_<suffix>` and
`waystack_test_<suffix>`. Other products run Postgres on this machine, on other ports. These
functions only read text: they return why a command is refused, or None.
"""

from __future__ import annotations

import getopt
import re
from dataclasses import dataclass

from _shell import standard_input

PORT = "54329"
CONTAINER_PORT = "5432"  # the same server, seen from inside its container
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# libpq reads these even when the address names a host: they lead to another server.
REDIRECTS = ("PGHOSTADDR", "PGSERVICE")
VARIABLES = ("PGHOST", "PGPORT", "PGDATABASE", *REDIRECTS)

NAME = re.compile(r"waystack_(?:agent|(?:scratch|test)(?:_[a-z0-9_]+)?)")
TEST_NAME = re.compile(r"waystack_test(?:_[a-z0-9_]+)?")  # what the tests may empty
# No query, no percent-encoding, no `$`: each could change the host or the name.
URL = re.compile(
    r"(?:postgres|postgresql|postgresql\+psycopg)://"
    r"(?:[A-Za-z0-9_.~!*+=:-]+@)?"
    r"(?P<host>[a-z0-9.]+|\[::1\])(?::(?P<port>[0-9]+))?/(?P<name>[a-z0-9_]+)"
)

ADDRESS = re.compile(r"\bpostgres(?:ql)?(?:\+\w+)?://[^\s'\"`)>;]*", re.IGNORECASE)


def allowed_url(url: str, ports: set[str], names: re.Pattern[str] = NAME) -> bool:
    match = URL.fullmatch(url)
    return (
        match is not None
        and match["host"].strip("[]") in LOOPBACK
        and (match["port"] or "") in ports
        and names.fullmatch(match["name"]) is not None
    )


def address_problem(text: str, *, container: bool) -> str | None:
    """Why a program may not get `text`: a Postgres address in it is not allowed."""
    ports = {CONTAINER_PORT, ""} if container else {PORT}
    if all(allowed_url(address, ports) for address in ADDRESS.findall(text)):
        return None
    return "is given an address that is not a local agent, scratch or test database"


def redirect_problem(env: dict[str, str]) -> str | None:
    found = [name for name in REDIRECTS if env.get(name)]
    return f"has {found[0]} set, which can lead to another server" if found else None


def url_problem(
    url: str, env: dict[str, str], *, tests: bool = False, container: bool = False
) -> str | None:
    """Why the app, or the `tests` with their own variable, may not use this address (any that
    is not SQLite)."""
    ports = {CONTAINER_PORT, ""} if container else {PORT}
    if not allowed_url(url, ports, TEST_NAME if tests else NAME):
        allowed = "test database" if tests else "agent, scratch or test database"
        return f"is aimed at an address that is not a local {allowed}"
    return redirect_problem(env)


@dataclass(frozen=True)
class Client:
    """The options of a Postgres client tool, as `getopt` specifications."""

    short: str
    long: str
    takes_url: bool = True  # -d, and the first operand of psql and pg_dump, may be an address


CONNECTION_SHORT = "h:p:U:wWV"
CONNECTION_LONG = "host= port= username= no-password password version help"
CLIENTS = {
    "psql": Client(
        "aAbc:d:eEf:F:HlL:no:P:qR:sStT:v:xXz01",
        "echo-all no-align command= dbname= echo-queries echo-errors echo-hidden file= "
        "field-separator= field-separator-zero html list log-file= no-readline "
        "single-transaction output= pset= quiet record-separator= record-separator-zero "
        "single-step single-line tuples-only table-attr= set= variable= expanded no-psqlrc csv",
    ),
    "pg_dump": Client(
        "abBcCd:e:E:f:F:j:n:N:Op:RsS:t:T:vxZ:",
        "data-only blobs no-blobs large-objects no-large-objects clean create dbname= extension= "
        "encoding= file= format= jobs= schema= exclude-schema= no-owner schema-only superuser= "
        "table= exclude-table= exclude-table-data= verbose no-privileges no-acl compress= "
        "column-inserts inserts if-exists no-comments section= lock-wait-timeout= "
        "no-tablespaces rows-per-insert= on-conflict-do-nothing quote-all-identifiers no-sync "
        "strict-names disable-triggers",
    ),
    "pg_restore": Client(
        "acCd:ef:F:I:j:lL:n:N:OP:RsS:t:T:vxX:1",
        "data-only clean create dbname= exit-on-error file= format= index= jobs= list use-list= "
        "schema= exclude-schema= no-owner function= schema-only superuser= table= trigger= "
        "verbose no-privileges no-acl single-transaction if-exists no-comments section= "
        "disable-triggers no-tablespaces strict-names",
    ),
    "pgcli": Client("d:u:lv", "dbname= user= list less-chatty no-warn auto-vertical-output"),
    # No -d: it means --debug or --dbname, depending on the version.
    "pgbench": Client(
        "b:c:CD:f:F:iI:j:lL:M:nNP:qrR:s:St:T:v",
        "initialize init-steps= fillfactor= no-vacuum quiet scale= foreign-keys builtin= file= "
        "skip-some-updates select-only client= connect define= jobs= log latency-limit= "
        "protocol= progress= report-per-command rate= time= transactions= vacuum-all",
    ),
    # No -a: it works on every database of the server.
    "vacuumdb": Client(
        "d:efFj:qt:vzZ",
        "dbname= echo full freeze jobs= quiet table= verbose analyze analyze-only "
        "analyze-in-stages",
    ),
    "reindexdb": Client(
        "d:ei:j:qsS:t:v",
        "dbname= echo index= jobs= quiet system schema= table= verbose concurrently",
    ),
    "clusterdb": Client("d:eqt:v", "dbname= echo quiet table= verbose"),
    "createdb": Client(
        "eO:D:T:E:l:",
        "echo owner= tablespace= template= strategy= encoding= locale= lc-collate= lc-ctype= "
        "icu-locale= locale-provider= maintenance-db=",
        takes_url=False,
    ),
    "dropdb": Client("eif", "echo interactive if-exists force maintenance-db=", takes_url=False),
}
WHOLE_SERVER = {"createuser", "dropuser", "pg_dumpall"}
SYSTEM_DATABASES = {"postgres", "template0", "template1"}
INFORMATION = {"--version", "-V", "--help", "-?"}
CONNECT = re.compile(r"\\c(?:onnect)?(?![a-z])")
COMMENT = re.compile(r"/\*.*?\*/|--[^\n]*", re.DOTALL)
DATABASE_STATEMENT = re.compile(r"\b(?:create|drop|alter)\s+database\b([^;]*)", re.IGNORECASE)
DATABASE_NAME = re.compile(
    r"(?:^\s*(?:if\s+exists\s+)?|\brename\s+to\s+|\btemplate\s*=?\s*)\"?([^\s\"=]+)",
    re.IGNORECASE,
)


def is_client(name: str) -> bool:
    return name in CLIENTS or name in WHOLE_SERVER


def mentions_client(text: str) -> bool:
    """Whether a client's name is a word of `text`, with or without a path (`psql-test` is not)."""
    return any(is_client(word) for word in re.findall(r"(?<![\w.-])\w+(?![\w.-])", text))


def sql_problem(sql: str) -> str | None:
    """Why SQL given on the command line leaves the database the client was given."""
    if "\\!" in sql:
        return "runs a shell command with \\!"
    if CONNECT.search(sql):
        return "changes database with \\connect"
    # With and without the comments: a `--` inside a string is none.
    for text in (sql, COMMENT.sub(" ", sql)):
        for statement in DATABASE_STATEMENT.findall(text):
            for name in DATABASE_NAME.findall(statement):
                if name not in {"template0", "template1"} and not NAME.fullmatch(name):
                    return "creates, drops, copies or renames another database"
    return None


def client_problem(
    tool: str, args: list[str], text: str, env: dict[str, str], *, container: bool
) -> str | None:
    """Why an agent may not run this Postgres client, given the literal `text` of its whole
    pipeline (its own SQL and what is piped into it) and the variables it sees. Every host,
    port and database it names must be allowed, not only the one that wins. In Waystack's own
    `container` the server is the local one by default."""
    args, _, _ = standard_input(args)
    if len(args) == 1 and args[0] in INFORMATION:
        return None
    if tool in WHOLE_SERVER:
        return "acts on the whole server, the developer's database included"
    client = CLIENTS[tool]
    try:
        options, operands = getopt.gnu_getopt(
            args, CONNECTION_SHORT + client.short, f"{CONNECTION_LONG} {client.long}".split()
        )
    except getopt.GetoptError as error:
        return f"has an option the guard cannot read ({error.msg})"

    def given(*names: str) -> list[str]:
        return [value for name, value in options if name in names]

    databases = given("-d", "--dbname")
    if tool == "pg_restore":  # its operand is the archive
        if not databases:
            return None  # it prints the archive and connects to nothing
        if any(name in {"-C", "--create"} for name, _ in options):
            return "uses --create, which writes to the database named in the archive"
    else:
        databases += operands[:1]
    allowed_hosts = LOOPBACK | {""} if container else LOOPBACK
    allowed_ports = {CONTAINER_PORT, ""} if container else {PORT}
    names = [
        name for name in databases if not (client.takes_url and allowed_url(name, allowed_ports))
    ]
    if not databases:
        lists = tool == "psql" and any(name in {"-l", "--list"} for name, _ in options)
        names = ["waystack_agent" if lists else env.get("PGDATABASE", "")]
    if not all(NAME.fullmatch(name) for name in names):
        return "does not name an agent, scratch or test database"
    hosts, ports = given("-h", "--host"), given("-p", "--port")
    if names:  # an address names its own host and port
        hosts = hosts or [env.get("PGHOST", "")]
        ports = ports or [env.get("PGPORT", "")]
    if not set(hosts) <= allowed_hosts or not set(ports) <= allowed_ports:
        return "does not name the local Waystack server"
    if tool in {"createdb", "dropdb"}:
        others = given("-T", "--template", "--maintenance-db")
        if not all(name in SYSTEM_DATABASES or NAME.fullmatch(name) for name in others):
            return "uses another database as its template or maintenance database"
    return (sql_problem(text) if tool in {"psql", "pgcli"} else None) or redirect_problem(env)
