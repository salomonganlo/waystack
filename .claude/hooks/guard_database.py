#!/usr/bin/env python3
"""PreToolUse guard on Bash: agent work never touches the developer's database (D34).

Blocks an alembic (upgrade, downgrade, stamp, revision, merge), seed, migrate or app-run
command whose effective DATABASE_URL is unset or names `waystack-dev.db` (or the old
`waystack.db`). The URL is the inline `VAR=x` / `env VAR=x` of the command, else an
earlier `export` in the same command, else the session's environment; `uv run --env-file`
counts as unset unless the URL is inline, and `env -i` and `sudo` (without `-E`,
`--preserve-env`, or a `--preserve-env=LIST` naming it) drop the session's. Only real
command words are inspected: quoted text and heredoc bodies (commit messages, PR bodies)
are data, while these are read as commands: `bash -c "..."` (also `-lc`, `-ec`…), `eval`,
`$(...)` and backticks outside single quotes, `<(...)` and `>(...)` outside quotes, an
`echo`/`printf` piped into a shell, a heredoc or here-string fed to a shell (also
`bash -s args`, `sudo -s`, `sudo -i`) or to a `cat` piped into one, the string of
`env -S`, and the command behind a wrapper (`timeout`, `nohup`, `nice`, `time`,
`caffeinate`, `xargs`, `env`, `exec`, `command`, `sudo`) or a reserved word (`if`, `do`,
`{`, `!`…). Out of scope: a file or a download piped into a shell (`cat x.sh | bash`,
`curl … | sh`), since the hook cannot see what they send. Read-only commands, pytest (its
tests use temporary files), `command -v` and `make -n` (also bundled, `-nB`) pass. Input
the guard cannot read or a command it cannot parse (it crashes) is blocked.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from dataclasses import dataclass, field

VAR = "DATABASE_URL"
FORBIDDEN = ("waystack-dev.db", "waystack.db")
ALEMBIC_WRITES = {"upgrade", "downgrade", "stamp", "revision", "merge"}
ALEMBIC_VALUE_OPTIONS = {"-c", "--config", "-n", "--name", "-x"}
UV_VALUE_OPTIONS = {
    "--env-file", "--with", "--with-editable", "--with-requirements", "--python", "-p",
    "--directory", "--project", "--group", "--extra", "--package", "--no-group",
}  # fmt: skip
MAKE_TARGETS = {"dev", "run", "seed", "setup", "migrate"}
DRY_RUN = {"--dry-run", "--just-print", "--recon"}
MAKE_VALUE_FLAGS = set("CEfIjlOoW")  # in a bundle, the rest of the word is their value
SHELLS = {"bash", "sh", "zsh", "dash"}
SHELL_VALUE_OPTIONS = {"-o", "-O"}
PRINTERS = {"echo", "printf"}
RESERVED_WORDS = ("{", "}", "!", "if", "then", "else", "elif", "fi", "do", "done", "while", "until")
SUDO_VALUE_OPTIONS = {
    "-u", "--user", "-g", "--group", "-C", "--close-from", "-D", "--chdir", "-p", "--prompt",
    "-r", "--role", "-t", "--type", "-U", "--other-user", "-T", "--command-timeout",
}  # fmt: skip
# Commands that run the command after them: (options that take a value, operands before it).
WRAPPERS: dict[str, tuple[set[str], int]] = {
    "env": ({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}, 0),
    "timeout": ({"-s", "--signal", "-k", "--kill-after"}, 1),
    "nohup": (set(), 0),
    "nice": ({"-n", "--adjustment"}, 0),
    "time": (set(), 0),
    "caffeinate": ({"-t", "-w"}, 0),
    "xargs": ({"-I", "-J", "-L", "-n", "-P", "-R", "-S", "-s", "-d", "-E", "-a"}, 0),
    "exec": ({"-a"}, 0),
    "command": (set(), 0),
    "sudo": (SUDO_VALUE_OPTIONS, 0),
    # Reserved words of a compound command (`if x; then y; fi`): the command after them runs.
    **dict.fromkeys(RESERVED_WORDS, (set[str](), 0)),
}
SEPARATORS = set(";&|\n()")
HEREDOC = re.compile(r"(?<!<)<<-?\s*(['\"]?)(\w+)\1")
PROCESS = {"<(", ">("}  # process substitution, a command like `$(...)` outside quotes
HEREDOC_MARK = "\x01"
HEREDOC_WORD = re.compile(rf"{HEREDOC_MARK}([0-9a-f]*){HEREDOC_MARK}")
PLACEHOLDER_MARK = "\x00"  # never in a command typed in a terminal
PLACEHOLDER = re.compile(rf"{PLACEHOLDER_MARK}(\d+){PLACEHOLDER_MARK}")
SHELL_C = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
SHELL_S = re.compile(r"-[A-Za-z]*s[A-Za-z]*")  # read the script from stdin
SUDO_SHELL = {"-s", "--shell", "-i", "--login"}
ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)


def block(reason: str) -> None:
    print(
        f"Blocked by guard_database: {reason}. Agent work uses the agent database: prefix the "
        f"command with {VAR}=sqlite:///<checkout>/waystack-agent.db (waystack-dev.db is the "
        "developer's).",
        file=sys.stderr,
    )
    sys.exit(2)


def basename(word: str) -> str:
    """The command name of a word given as a path: `/bin/echo` is `echo`."""
    return word.rsplit("/", 1)[-1]


def fold_heredocs(cmd: str) -> str:
    """The command with each heredoc (its `<<EOF`, body and delimiter line) folded into one
    word that carries the body, so that only a shell reading it runs the body."""
    kept: list[str] = []
    opened: tuple[int, re.Match[str], list[str]] | None = None
    for line in cmd.split("\n"):
        if opened is None:
            kept.append(line)
            match = HEREDOC.search(line)
            opened = (len(kept) - 1, match, []) if match else None
        elif line.strip() != opened[1].group(2):
            opened[2].append(line)
        else:
            fold(kept, *opened)
            opened = None
    if opened is not None:
        fold(kept, *opened)
    return "\n".join(kept)


def fold(lines: list[str], index: int, heredoc: re.Match[str], body: list[str]) -> None:
    """Replace the `<<EOF` of `lines[index]` with a word that carries `body`."""
    word = f"{HEREDOC_MARK}{'\n'.join(body).encode().hex()}{HEREDOC_MARK}"
    line = lines[index]
    lines[index] = f"{line[: heredoc.start()]} {word} {line[heredoc.end() :]}"


def heredoc_body(word: str) -> str | None:
    """The body a word made by `fold_heredocs` carries, or None for any other word."""
    match = HEREDOC_WORD.fullmatch(word)
    return bytes.fromhex(match[1]).decode() if match else None


def substitution_end(text: str, start: int) -> int:
    """Index of the `)` or backtick that closes the substitution opened at `start`."""
    if text[start] == "`":
        end = start + 1
        while end < len(text) and text[end] != "`":
            end += 2 if text[end] == "\\" else 1
        return end
    depth, quote, end = 1, None, start + 2
    while end < len(text):
        char = text[end]
        if char == "\\" and quote != "'":
            end += 1
        elif quote:
            quote = None if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char in "()":
            depth += 1 if char == "(" else -1
            if depth == 0:
                return end
        end += 1
    return end


def substitutions(text: str) -> tuple[str, list[str]]:
    """`text` with each `$(...)` and backtick substitution outside single quotes, and each
    `<(...)` and `>(...)` outside quotes, replaced by a placeholder and its comments (a `#`
    that starts a word) dropped, and the commands the substitutions run."""
    out: list[str] = []
    inner: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(text):
        char = text[i]
        if char == "\\" and quote != "'":
            out.append(text[i : i + 2])
            i += 2
            continue
        if quote == "'":
            quote = None if char == "'" else quote
        elif char == "'" and quote is None:
            quote = "'"
        elif char == '"':
            quote = None if quote else '"'
        elif char == "#" and quote is None and (i == 0 or text[i - 1] in " \t\n;&|("):
            stop = text.find("\n", i)  # a comment: dropped, its newline kept
            i = len(text) if stop < 0 else stop
            continue
        elif (
            char == "`"
            or text.startswith("$(", i)
            or (quote is None and text[i : i + 2] in PROCESS)
        ):
            end = substitution_end(text, i)
            inner.append(text[i + (1 if char == "`" else 2) : end])
            out.append(f"{PLACEHOLDER_MARK}{len(inner) - 1}{PLACEHOLDER_MARK}")
            i = end + 1
            continue
        out.append(char)
        i += 1
    return "".join(out), inner


def segments(text: str) -> list[tuple[str, list[str]]]:
    """The simple commands of `text`, each with the operator before it (`|`, `&&`, or "" for
    the first); operators outside quotes separate them."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|\n()<>")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""  # `substitutions` already dropped the comments; `a#b` is a word
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = text.split()
    out: list[tuple[str, list[str]]] = [("", [])]
    for token in tokens:
        if set(token) <= SEPARATORS:
            out.append((token, []))
        else:
            out[-1][1].append(token)
    return [(operator, toks) for operator, toks in out if toks]


@dataclass
class Prefix:
    """What comes before the real command: assignments, `export`, wrappers like `timeout`."""

    assigned: dict[str, str] = field(default_factory=dict[str, str])
    exported: bool = False
    cleared: bool = False  # `env -i`: the session's environment is not inherited

    def url(self, session: str) -> str:
        return self.assigned.get(VAR, "" if self.cleared else session)


def unwrap(toks: list[str]) -> tuple[Prefix, list[str]]:
    """Leading assignments, `export` and wrapper commands off; returns (prefix, command)."""
    prefix = Prefix(exported=bool(toks) and toks[0] == "export")
    toks = toks[1:] if prefix.exported else toks
    while toks:
        match = ASSIGNMENT.match(toks[0])
        if match:
            prefix.assigned[match.group(1)] = match.group(2)
            toks = toks[1:]
            continue
        head = basename(toks[0])
        if head not in WRAPPERS:
            break
        value_options, operands = WRAPPERS[head]
        args, i, split = toks[1:], 0, []
        while i < len(args) and args[i].startswith("-"):
            if args[i] == "--":
                i += 1
                break
            if head == "env":
                prefix.cleared |= args[i] in {"-", "-i", "--ignore-environment"}
                value = split_string(args[i : i + 2])
                if value is not None:
                    split += shlex.split(value)
            i += 2 if args[i] in value_options else 1
        options = args[:i]
        if head == "command" and {"-v", "-V"} & set(options):
            return prefix, []  # `command -v x` only looks `x` up
        toks = split + args[i + operands :]
        if head == "sudo":
            if not sudo_keeps_url(options):
                prefix.cleared = True  # sudo resets the environment unless told to keep it
                prefix.assigned.pop(VAR, None)
            if SUDO_SHELL & set(options) and not standard_input(toks)[0]:
                toks = ["sh", *toks]  # `sudo -s` with no command is a shell reading stdin
    return prefix, toks


def sudo_keeps_url(options: list[str]) -> bool:
    """Whether sudo keeps the session's DATABASE_URL: `-E` or `--preserve-env` keep every
    variable, `--preserve-env=LIST` only those listed."""
    for option in options:
        if option in {"-E", "--preserve-env"}:
            return True
        if option.startswith("--preserve-env=") and VAR in option.split("=", 1)[1].split(","):
            return True
    return False


def split_string(args: list[str]) -> str | None:
    """The string `env -S` (or `--split-string`) splits into words, when `args` starts with it."""
    option = args[0]
    if option in {"-S", "--split-string"}:
        return args[1] if len(args) > 1 else ""
    for start in ("--split-string=", "-S"):
        if option.startswith(start):
            return option.removeprefix(start)
    return None


def positional(args: list[str], value_options: set[str]) -> list[str]:
    """`args` without options and the values the options take."""
    words: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in value_options:
            skip = True
        elif not arg.startswith("-"):
            words.append(arg)
    return words


def strip_uv_run(toks: list[str]) -> tuple[list[str], bool]:
    """`uv run [options]` off; returns (the command, whether `--env-file` was given)."""
    if toks[:2] != ["uv", "run"]:
        return toks, False
    rest, env_file, i = toks[2:], False, 0
    while i < len(rest) and rest[i].startswith("-"):
        option = rest[i]
        env_file = env_file or option == "--env-file" or option.startswith("--env-file=")
        i += 2 if option in UV_VALUE_OPTIONS else 1
    return rest[i:], env_file


def python_target(args: list[str]) -> tuple[str, list[str], bool] | None:
    """(module or script, the arguments after it, whether it is a module) of a python call."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-c":
            return None
        if args[i] == "-m" and i + 1 < len(args):
            return args[i + 1], args[i + 2 :], True
        i += 1
    return (args[i], args[i + 1 :], False) if i < len(args) else None


def dry_run(make_args: list[str]) -> bool:
    """Whether make only prints: `-n` alone or bundled (`-nB`), or a long dry-run option."""
    for arg in make_args:
        if arg in DRY_RUN:
            return True
        if arg.startswith("-") and not arg.startswith("--"):
            for flag in arg[1:]:
                if flag == "n":
                    return True
                if flag in MAKE_VALUE_FLAGS:
                    break
    return False


def touches_database(toks: list[str]) -> tuple[str, bool] | None:
    """(what the command is, whether `uv run --env-file` was given) when it writes a database."""
    toks, env_file = strip_uv_run(toks)
    if not toks:
        return None
    head, rest = basename(toks[0]), toks[1:]
    if head.startswith("python"):
        target = python_target(rest)
        if target is None:
            return None
        name = basename(target[0]).rsplit(".", 1)
        stem = name[-1] if target[2] else name[0]
        if stem in {"seed_demo", "migrate"}:
            return stem, env_file
        head, rest = stem, target[1]
    if head == "alembic":
        words = positional(rest, ALEMBIC_VALUE_OPTIONS)
        return (f"alembic {words[0]}", env_file) if words and words[0] in ALEMBIC_WRITES else None
    if head == "fastapi":
        words = positional(rest, set())
        return (f"fastapi {words[0]}", env_file) if words and words[0] in {"dev", "run"} else None
    if head == "uvicorn":
        return "uvicorn", env_file
    if head == "make" and not dry_run(rest):
        hit = [word for word in positional(rest, set()) if word in MAKE_TARGETS]
        return (f"make {hit[0]}", env_file) if hit else None
    return None


def standard_input(args: list[str]) -> tuple[list[str], str | None, bool]:
    """`args` without heredocs, redirections (`2>&1`, `> out.txt`, `&>log`…) and their
    targets; the text a heredoc or a here-string (`<<< "..."`) feeds the standard input;
    and whether a redirection reads it from a file (`< script.sh`)."""
    words: list[str] = []
    fed: str | None = None
    from_file = False
    i = 0
    while i < len(args):
        body = heredoc_body(args[i])
        if body is not None:
            fed, i = body, i + 1
            continue
        if set(args[i]) & set("<>") and set(args[i]) <= set("<>&|"):
            if words and words[-1].isdigit():
                words.pop()  # the file descriptor of `2>`
            if args[i] == "<<<":
                fed = args[i + 1] if i + 1 < len(args) else ""
            else:
                from_file |= "<" in args[i]
            i += 2
            continue
        words.append(args[i])
        i += 1
    return words, fed, from_file


def printed(producer: list[str]) -> str | None:
    """What a command piped into a shell sends it, when the hook can see it: the words of an
    `echo` or `printf`, or the heredoc or here-string a `cat` with no file prints."""
    if not producer:
        return None
    head = basename(producer[0])
    if head in PRINTERS:
        return " ".join(positional(producer[1:], set())).replace("\\n", "\n")
    if head == "cat":
        words, fed, _ = standard_input(producer[1:])
        return None if positional(words, set()) else fed
    return None


def shell_script(args: list[str], piped: list[str]) -> str | None:
    """The command string a shell runs: the first operand after a `-c` flag (`-lc`, `-ec`…),
    else, when it reads its standard input (no script file, or `-s` whose operands are only
    arguments), a heredoc's body, a here-string, or what the command piped into it prints."""
    args, fed, from_file = standard_input(args)
    for i, arg in enumerate(args):
        if SHELL_C.fullmatch(arg):
            operands = [word for word in args[i + 1 :] if not word.startswith("-")]
            return operands[0] if operands else None
    reads_stdin = any(SHELL_S.fullmatch(arg) for arg in args)
    if not reads_stdin and positional(args, SHELL_VALUE_OPTIONS):
        return None  # a script file
    if fed is not None:
        return fed
    return None if from_file else printed(piped)


def check(cmd: str, url: str) -> None:
    text, inner = substitutions(fold_heredocs(cmd))
    producer: list[str] = []
    for operator, toks in segments(text):
        for token in toks:
            for index in PLACEHOLDER.findall(token):
                check(inner[int(index)], url)
        # Put the substitutions back: a nested `bash -c` or `eval` finds them itself.
        toks = [PLACEHOLDER.sub(lambda m: f"$({inner[int(m[1])]})", token) for token in toks]
        prefix, rest = unwrap(toks)
        piped, producer = (producer if operator in {"|", "|&"} else []), rest
        if prefix.exported and not rest:
            url = prefix.assigned.get(VAR, url)
            continue
        if not rest:
            continue
        head = basename(rest[0])
        if head in SHELLS:
            script = shell_script(rest[1:], piped)
            if script is not None:
                check(script, prefix.url(url))
            continue
        if head == "eval":
            check(" ".join(rest[1:]), prefix.url(url))
            continue
        found = touches_database(rest)
        if found is None:
            continue
        what, env_file = found
        effective = prefix.url("" if env_file else url)
        if not effective:
            block(f"`{what}` with {VAR} unset would use the developer's database")
        if any(name in effective for name in FORBIDDEN):
            block(f"`{what}` is aimed at the developer's database")


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)
    try:
        if data.get("tool_name") != "Bash":
            sys.exit(0)
        check((data.get("tool_input") or {}).get("command", ""), os.environ.get(VAR, ""))
    except Exception as error:  # a guard that crashes must not let the command through
        print(
            f"Blocked by guard_database: it could not parse the command ({error!r}). Rerun it "
            f"with an explicit agent {VAR}, or report the command.",
            file=sys.stderr,
        )
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
