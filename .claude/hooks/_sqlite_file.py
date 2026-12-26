"""Whether a command changes the developer's SQLite file, for guard_database (#255).

`waystack-dev.db`, with its `-wal`, `-shm` and `-journal` files, may be read and copied; nothing
else. A command that names it passes only when it is known to read.
`git clean -x` and `git stash --all` take it too, since it is gitignored.

Out of scope: the name in a variable, in a script file or built in code, and a whole folder that
holds the file (`rm -rf ..`).
"""

from __future__ import annotations

import ast
import re
from fnmatch import fnmatch
from pathlib import Path

from _docker import follow
from _shell import basename, positional, printed, standard_input

NAMES = ("waystack-dev.db", "waystack-dev.db-wal", "waystack-dev.db-shm")
FILE = re.compile(r"(?<![\w.-])waystack-dev\.db(?:-(?:wal|shm|journal))?(?!\.?[\w-])")
FILE_WORD = re.compile(rf"\S*{FILE.pattern}\S*")
GLOB = re.compile(r"[*?\[]")
READ_ONLY = re.compile(r"\bmode=ro\b|\bimmutable=1\b")

# They only read the files they name, besides the READERS of guard_database.
FILE_READERS = set(
    "lsof shasum md5 md5sum sha1sum sha256sum cksum xxd od hexdump strings nl tac realpath "
    "readlink basename dirname sqldiff".split()
)
COPIERS = {"cp", "rsync", "scp", "ditto", "install"}
# They change every file they name, so a glob that takes the file in counts too.
CHANGERS = set(
    "rm unlink shred trash mv truncate touch chmod chown gzip bzip2 xz zstd ln tee".split()
)
OUTPUT_OPTIONS = {"-o", "-O", "--output", "--output-document"}
IN_PLACE = re.compile(r"-[A-Za-z]*i.*|--in-place.*")

SQLITE_VALUE_OPTIONS = {
    "-cmd", "-init", "-separator", "-newline", "-nullvalue", "-mmap", "-lookaside", "-maxsize",
    "-pagecache", "-vfs",
}  # fmt: skip
SQL_TEXT = re.compile(r"'[^']*'")
SQL_CHANGES = re.compile(
    r"\b(?:insert|update|delete|drop|create|alter|replace\s+into|vacuum|reindex|attach)\b"
    r"|\bpragma\b[^;]*(?:=|checkpoint|optimize|vacuum)"
    # `pragma name(value)` sets it, unless the name is a question about its argument.
    r"|\bpragma\s+(?:\w+\.)?(?!(?:table_list|table_x?info|index_list|index_x?info"
    r"|foreign_key_list|foreign_key_check|integrity_check|quick_check)\b)\w+\s*\("
    r"|^\s*\.(?:restore|import|read|open|shell|system|load|archive|ar)\b",
    re.IGNORECASE | re.MULTILINE,
)
# The shell fills this in; `'$.name'` is a JSON path.
FILLED_IN = re.compile(r"\$[\w({@*]")
# How SQL on another database can still change the file it names.
SQL_REACHES = re.compile(
    r"\battach\b|\binto\b|^\s*\.(?:save|backup|open|clone|shell|system|output|once|log)\b",
    re.IGNORECASE | re.MULTILINE,
)

# In inline code: a string that is only a path to the file, next to a call that changes files.
CODE_PATH = re.compile(rf"(?:[^'\"\s]*/|file:)?{FILE.pattern}(?:\?\S*)?")
CODE_CHANGES = re.compile(
    r"\b(?:remove|unlink\w*|rename\w*|rmtree|rm\w*|move|copy\w*|write\w*|touch|truncate)\s*\("
    r"|\bopen\([^()\n]*,\s*(?:mode=)?['\"][^'\"]*[wax+]"
)
CODE_RUNS = re.compile(
    rf"\b(?:system|run|popen|call|check_\w+|exec\w*|spawn\w*)\(.*?{FILE.pattern}", re.IGNORECASE
)

GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}


def in_checkout(path: str, directory: Path | None) -> bool:
    """Whether a file at `path` is at the top of a checkout, or the guard cannot tell."""
    folder = follow(directory, path.rpartition("/")[0] or ("/" if path[:1] == "/" else "."))
    return folder is None or (folder / ".git").exists()


def names_file(word: str, directory: Path | None) -> bool:
    """Whether a word names the file, also through a glob or braces."""
    if FILE.search(word):
        return True
    pattern = re.sub(r"\{[^{}]*\}", "*", basename(word))
    return (
        GLOB.search(pattern) is not None
        and any(fnmatch(name, pattern) for name in NAMES)
        and in_checkout(word, directory)
    )


def find_changes(args: list[str], directory: Path | None, readers: set[str]) -> bool:
    """Whether a `find` that takes the file in deletes it or gives it to another command."""
    commands = [basename(after) for arg, after in zip(args, args[1:]) if re.match("-(exec|ok)", arg)]
    if "-delete" not in args and all(command in readers for command in commands):
        return False
    starts = args[: next((i for i, arg in enumerate(args) if arg.startswith("-")), len(args))]
    places = [follow(directory, start) for start in starts or ["."]]
    if not any(place is None or holds_checkout(place) for place in places):
        return any(map(FILE.search, args))
    patterns = [value for arg, value in zip(args, args[1:]) if re.match("-i?(name|path)", arg)]
    return any(fnmatch(name, basename(pattern)) for pattern in patterns for name in NAMES)


def holds_checkout(folder: Path) -> bool:
    """Whether the guard's own checkout or repository is in `folder`, or `folder` in a checkout."""
    own = Path(__file__).resolve()
    return own.is_relative_to(folder) or any(
        (parent / ".git").exists() for parent in (folder, *folder.parents)
    )


def copy_changes(args: list[str], directory: Path | None) -> bool:
    if "--remove-source-files" in args or "--delete" in args:
        return any(map(FILE.search, args))
    words = positional(args, {"-t", "--target-directory"})
    target = words[-1] if words else ""
    for arg, after in zip(args, [*args[1:], ""]):
        if arg in {"-t", "--target-directory"}:
            target = after
        elif arg.startswith("--target-directory="):
            target = arg.partition("=")[2]
    if FILE.search(target):
        return True
    # A backup copied into the folder of the file replaces it.
    folder = follow(directory, target)
    into = folder is not None and (folder / ".git").exists()
    return into and any(FILE.search(word) for word in words if word != target)


def sqlite_problem(args: list[str], piped: list[str]) -> str | None:
    words, fed, from_file = standard_input(args)
    operands = positional(words, SQLITE_VALUE_OPTIONS)
    # A variable before the file may hold options.
    at = next((i for i, word in enumerate(operands) if FILE_WORD.fullmatch(word)), 0)
    operands = operands[at:]
    target = operands[0] if operands else ""
    given = [after for arg, after in zip(words, words[1:]) if arg == "-cmd"]
    sql, unseen = "\n".join([*operands[1:], *given]), "-init" in words
    if not operands[1:]:  # it reads its standard input
        text = fed if fed is not None else printed(piped)
        sql += f"\n{text or ''}"
        unseen |= from_file or (bool(piped) and text is None)
    if "-readonly" in words or "--readonly" in words or READ_ONLY.search(target):
        return None
    if FILE.search(target):
        if unseen or FILLED_IN.search(sql):
            return "gives it SQL the guard cannot see"
        return "changes it" if SQL_CHANGES.search(SQL_TEXT.sub("''", sql)) else None
    named = FILE.search(sql) and SQL_REACHES.search(sql) and not READ_ONLY.search(sql)
    return "may change it" if named else None


def strings_of(code: str) -> list[str]:
    """The string literals of Python code, or what looks like one when it does not parse."""
    try:
        tree = ast.parse(code.strip())
    except (SyntaxError, ValueError):
        return re.findall(r"['\"]([^'\"\n]*)['\"]", code)
    constants = (node.value for node in ast.walk(tree) if isinstance(node, ast.Constant))
    return [value for value in constants if isinstance(value, str)]


def code_changes(code: str) -> bool:
    """Whether inline code changes the file. Code that only mentions it in a text passes."""
    if CODE_RUNS.search(code) and ("sqlite3" not in code or SQL_CHANGES.search(code)):
        return True
    if READ_ONLY.search(code) or not any(map(CODE_PATH.fullmatch, strings_of(code))):
        return False
    return bool(CODE_CHANGES.search(code) or SQL_CHANGES.search(code))


def git_problem(args: list[str]) -> str | None:
    """Why a git command takes the ignored files, this one included."""
    words = positional(args, GIT_VALUE_OPTIONS)
    sub = words[0] if words else ""
    rest = args[args.index(sub) + 1 :] if sub else []
    flags = "".join(arg[1:] for arg in rest if re.fullmatch(r"-[A-Za-z]+", arg))
    if sub == "clean":
        bundles = [arg[1:].partition("e")[0] for arg in rest if re.match(r"-[A-Za-z]", arg)]
        letters = set("".join(bundles))
        if letters & {"x", "X"} and "n" not in letters and "--dry-run" not in rest:
            return "`git clean` with -x or -X deletes it with the other ignored files"
    if sub == "stash" and (not rest or rest[0].startswith("-") or rest[0] in {"push", "save"}):
        if "--all" in rest or "a" in flags.partition("m")[0]:
            return "`git stash --all` moves it into the stash with the other ignored files"
    return None


def file_problem(
    words: list[str],
    piped: list[str],
    directory: Path | None,
    *,
    readers: set[str],
    reads: bool,
    from_xargs: bool,
    code: str,
) -> str | None:
    """Why the command could change the file, or None. `reads` tells that the command only reads
    or prints what it names, `from_xargs` that it also gets the words piped into it, and `code`
    is the inline Python it runs."""
    head, args = basename(words[0]), standard_input(words)[0][1:]
    readers = (readers - CHANGERS) | FILE_READERS
    if head == "git":
        return git_problem(args)
    if head == "find":
        return f"`{head}` changes it" if find_changes(args, directory, readers) else None
    if head == "sqlite3":
        problem = sqlite_problem(words[1:], piped)
        return f"`{head}` {problem}" if problem else None
    if code:
        return f"the code `{head}` runs changes it" if code_changes(code) else None
    named = [*args, *(piped[1:] if from_xargs else [])]
    if head in COPIERS:
        return f"`{head}` replaces it" if copy_changes(named, directory) else None
    if head in CHANGERS:
        hit = any(names_file(word, directory) for word in named)
        return f"`{head}` changes it" if hit else None
    if not any(map(FILE.search, named)):
        return None
    if head == "sed" and any(map(IN_PLACE.fullmatch, args)):
        return "`sed -i` changes it"
    if any(arg in OUTPUT_OPTIONS and FILE.search(after) for arg, after in zip(args, args[1:])):
        return f"`{head}` writes to it"
    if head == "tar" and args and re.fullmatch(r"-?[a-z]*[ct][a-z]*", args[0]):
        return None
    if reads or head in readers:
        return None
    return f"`{head}` is not a command the guard knows to only read it"
