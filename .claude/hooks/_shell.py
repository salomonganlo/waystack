"""Shell parsing shared by the PreToolUse guards (guard_database, guard_git, guard_secrets).

Splits a Bash tool command into the simple commands a shell would run, and tells text that is
data (quoted arguments, heredoc bodies) from text a nested shell runs. The parser only reads
the command: it never runs or expands anything.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field

UV_VALUE_OPTIONS = {
    "--env-file", "--with", "--with-editable", "--with-requirements", "--python", "-p",
    "--directory", "--project", "--group", "--extra", "--package", "--no-group",
}  # fmt: skip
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
    "stdbuf": ({"-i", "-o", "-e"}, 0),
    "xargs": ({"-I", "-J", "-L", "-n", "-P", "-R", "-S", "-s", "-d", "-E", "-a"}, 0),
    "exec": ({"-a"}, 0),
    "command": (set(), 0),
    "sudo": (SUDO_VALUE_OPTIONS, 0),
    # Reserved words of a compound command (`if x; then y; fi`): the command after them runs.
    **dict.fromkeys(RESERVED_WORDS, (set[str](), 0)),
}
WATCH_VALUE_OPTIONS = {"-n", "--interval", "-q", "--equexit", "-s", "--shotsdir"}
SEPARATORS = set(";&|\n()")
PIPE = re.compile(r"(?<!\|)\|(?!\|)")  # `|`, `|&`, `)|` or `|` and a newline, but not `||`
HEREDOC = re.compile(r"(?<!<)<<-?\s*(['\"]?)(\w+)\1")
CONTINUATION = re.compile(r"(?<!\\)((?:\\\\)*)\\\n")  # an odd number of backslashes, a newline
WORD_BREAKS = set(" \t\n;&|(")  # a `#` after one of these (or at the start) opens a comment
PROCESS = {"<(", ">("}  # process substitution, a command like `$(...)` outside quotes
HEREDOC_MARK = "\x01"
# The body in hex, after `x` when its delimiter is unquoted (the shell expands the body) and `u`
# when the delimiter line is missing (so the "heredoc" may be a `<<` inside quotes or arithmetic).
HEREDOC_WORD = re.compile(rf"{HEREDOC_MARK}(x?)(u?)([0-9a-f]*){HEREDOC_MARK}")
PLACEHOLDER_MARK = "\x00"  # never in a command typed in a terminal
PLACEHOLDER = re.compile(rf"{PLACEHOLDER_MARK}(\d+){PLACEHOLDER_MARK}")
SHELL_C = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
SHELL_S = re.compile(r"-[A-Za-z]*s[A-Za-z]*")  # read the script from stdin
SUDO_SHELL = re.compile(r"-[A-Za-z]*[is][A-Za-z]*|--shell|--login")
ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)


def basename(word: str) -> str:
    """The command name of a word given as a path: `/bin/echo` is `echo`."""
    return word.rsplit("/", 1)[-1]


def heredoc_start(line: str, open_quotes: list[str]) -> re.Match[str] | None:
    """The first `<<EOF` of `line` that opens a heredoc: not in quotes and not in a comment, but
    also inside a `"$(...)"`. `open_quotes` holds the quotes and brackets still open at the start
    of the line, the innermost last, and is brought up to the end of the line."""
    found: re.Match[str] | None = None
    i = 0
    while i < len(line):
        char, inside = line[i], open_quotes[-1] if open_quotes else ""
        i += 1
        if inside == "'":
            if char == "'":
                open_quotes.pop()
        elif char == "\\":
            i += 1
        elif char == inside[-1:] and inside:
            open_quotes.pop()
        elif inside == "$'":
            continue
        elif char in '"`':
            open_quotes.append(char)
        elif char == "$" and line.startswith("(", i):
            open_quotes.append(")")
            i += 1
        elif inside == '"':
            continue
        elif char == "'":
            open_quotes.append("$'" if line[: i - 1].endswith("$") else "'")
        elif char == "(":
            open_quotes.append(")")
        elif char == "#" and (i == 1 or line[i - 2] in WORD_BREAKS):
            break
        elif char == "<" and (match := HEREDOC.match(line, i - 1)):
            found = found or match
            i = match.end()
    return found


def fold_heredocs(cmd: str) -> str:
    """The command with each heredoc (its `<<EOF`, body and delimiter line) folded into one
    word that carries the body, so that only a shell reading it runs the body."""
    kept: list[str] = []
    opened: tuple[int, re.Match[str], list[str]] | None = None
    open_quotes: list[str] = []
    lines = cmd.split("\n")
    for number, line in enumerate(lines):
        if opened is None:
            before = open_quotes.copy()
            match = heredoc_start(line, open_quotes)
            while match and CONTINUATION.search(f"{line}\n") and lines[number + 1 :]:
                # The `<<EOF` line goes on: the body starts after its last continued line.
                line = f"{line[:-1]}{lines.pop(number + 1)}"
                open_quotes = before.copy()
                match = heredoc_start(line, open_quotes)
            kept.append(line)
            opened = (len(kept) - 1, match, []) if match else None
        elif line.strip() != opened[1].group(2):
            opened[2].append(line)
        else:
            fold(kept, *opened)
            opened = None
    if opened is not None:
        fold(kept, *opened, closed=False)
    return "\n".join(kept)


def fold(
    lines: list[str], index: int, heredoc: re.Match[str], body: list[str], *, closed: bool = True
) -> None:
    """Replace the `<<EOF` of `lines[index]` with a word that carries `body`."""
    text = "\n".join(body)
    if not heredoc[1]:
        text = CONTINUATION.sub(r"\1", text)
    flags = ("" if heredoc[1] else "x") + ("" if closed else "u")
    word = f"{HEREDOC_MARK}{flags}{text.encode().hex()}{HEREDOC_MARK}"
    line = lines[index]
    lines[index] = f"{line[: heredoc.start()]} {word} {line[heredoc.end() :]}"


def heredoc_body(word: str) -> str | None:
    """The body a word made by `fold_heredocs` carries, or None for any other word."""
    match = HEREDOC_WORD.fullmatch(word)
    return bytes.fromhex(match[3]).decode() if match else None


def join_lines(text: str) -> str:
    """`text` with its continued lines (a backslash before the newline) joined as a shell does:
    not inside single quotes, and not in a comment."""
    out: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(text):
        char = text[i]
        if char == "\\" and quote != "'":
            if text[i + 1 : i + 2] != "\n":
                out.append(text[i : i + 2])
            i += 2
            continue
        if quote:
            quote = None if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "#" and (not out or out[-1] in WORD_BREAKS):
            stop = text.find("\n", i)
            stop = len(text) if stop < 0 else stop
            out.append(text[i:stop])
            i = stop
            continue
        out.append(char)
        i += 1
    return "".join(out)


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
    """`text` ready for `segments`, and the commands its substitutions run. A placeholder stands
    for each `$(...)` and backtick substitution outside single quotes, and each `<(...)` and
    `>(...)` outside quotes. Comments (a `#` that starts a word) are dropped, continued lines
    joined, the file descriptor of a redirection (`2>`) dropped, and an operator before a
    redirection (`;>log`) kept apart from it."""
    text = join_lines(text)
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
        elif char == "#" and quote is None and (not out or out[-1] in WORD_BREAKS):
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
        elif char in "<>" and quote is None:
            word = len(out)
            while word and out[word - 1].isdigit():
                word -= 1
            if not word or out[word - 1] in WORD_BREAKS | set("<>"):
                del out[word:]
            if out and (out[-1] in ";|()\n" or out[-2:] == ["&", "&"]):
                out.append(" ")
        out.append(char)
        i += 1
    return "".join(out), inner


def segments(text: str, *, strict: bool = False) -> list[tuple[str, list[str]]]:
    """The simple commands of `text`, each with the operator before it (`|`, `&&`, or "" for
    the first); operators outside quotes separate them. Text the lexer cannot read (an unbalanced
    quote) is split on spaces, or raises ValueError when `strict`."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|\n()<>")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""  # `substitutions` already dropped the comments; `a#b` is a word
    try:
        tokens = list(lexer)
    except ValueError:
        if strict:
            raise
        tokens = text.split()
    out: list[tuple[str, list[str]]] = [("", [])]
    for token in tokens:
        if not token or not set(token) <= SEPARATORS:  # `''` is an argument
            out[-1][1].append(token)
        elif out[-1][1]:
            out.append((token, []))
        else:  # `(a) ; b`: one operator, `);`
            out[-1] = (out[-1][0] + token, [])
    return [(operator, toks) for operator, toks in out if toks]


@dataclass
class Prefix:
    """What comes before the real command: assignments, `export`, wrappers like `timeout`."""

    assigned: dict[str, str] = field(default_factory=dict[str, str])
    exported: bool = False
    cleared: bool = False  # `env -i`: the session's environment is not inherited

    def value(self, variable: str, session: str) -> str:
        """What the command sees in `variable`, given the session's value."""
        return self.assigned.get(variable, "" if self.cleared else session)


def takes_value(option: str, value_options: set[str]) -> bool:
    """Whether the word after `option` is its value: `-u`, or a bundle that ends with it (`-iu`)."""
    if option in value_options or not re.fullmatch(r"-[A-Za-z0-9]{2,}", option):
        return option in value_options
    valued = [f"-{letter}" in value_options for letter in option[1:]]
    return valued[-1] and not any(valued[:-1])


def unwrap(
    toks: list[str],
    variable: str = "",
    wrappers: dict[str, tuple[set[str], int]] = WRAPPERS,
) -> tuple[Prefix, list[str]]:
    """Leading assignments, `export` and wrapper commands off; returns (prefix, command).
    `variable` is the one the caller reads from the prefix: sudo drops it unless told to keep it."""
    prefix = Prefix(exported=bool(toks) and toks[0] == "export")
    toks = toks[1:] if prefix.exported else toks
    while toks:
        match = ASSIGNMENT.match(toks[0])
        if match:
            prefix.assigned[match.group(1)] = match.group(2)
            toks = toks[1:]
            continue
        head = basename(toks[0])
        if head not in wrappers:
            break
        value_options, operands = wrappers[head]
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
            i += 2 if takes_value(args[i], value_options) else 1
        options = args[:i]
        if head == "command" and {"-v", "-V"} & set(options):
            return prefix, []  # `command -v x` only looks `x` up
        toks = split + args[i + operands :]
        if head == "sudo":
            if not sudo_keeps(options, variable):
                prefix.cleared = True  # sudo resets the environment unless told to keep it
                prefix.assigned.pop(variable, None)
            if any(map(SUDO_SHELL.fullmatch, options)) and not standard_input(toks)[0]:
                toks = ["sh", *toks]  # `sudo -s` with no command is a shell reading stdin
    return prefix, toks


def sudo_keeps(options: list[str], variable: str) -> bool:
    """Whether sudo keeps the session's `variable`: `-E` or `--preserve-env` keep every
    variable, `--preserve-env=LIST` only those listed."""
    for option in options:
        if option in {"-E", "--preserve-env"}:
            return True
        if option.startswith("--preserve-env=") and variable in option.split("=", 1)[1].split(","):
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
            if args[i] == "<<<":
                fed = args[i + 1] if i + 1 < len(args) else ""
            else:
                from_file |= "<" in args[i]
            i += 2
            continue
        words.append(args[i])
        i += 1
    return words, fed, from_file


def input_last(command: list[str]) -> list[str]:
    """`command` without its redirections (`2>/dev/null make dev`), wherever they are, and with
    what they feed the standard input as its last words."""
    words, fed, from_file = standard_input(command)
    if fed is not None:
        return [*words, f"{HEREDOC_MARK}{fed.encode().hex()}{HEREDOC_MARK}"]
    return [*words, "<", "-"] if from_file and words else words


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


def reads_input(shell_args: list[str]) -> bool:
    """Whether a shell without `-c` runs its standard input: no script file, or `-s`."""
    words = standard_input(shell_args)[0]
    return any(map(SHELL_S.fullmatch, words)) or not positional(words, SHELL_VALUE_OPTIONS)


def shell_script(args: list[str], piped: list[str]) -> str | None:
    """The command string a shell runs: the first operand after a `-c` flag (`-lc`, `-ec`…),
    else, when it reads its standard input (no script file, or `-s` whose operands are only
    arguments), a heredoc's body, a here-string, or what the command piped into it prints."""
    args, fed, from_file = standard_input(args)
    for i, arg in enumerate(args):
        if SHELL_C.fullmatch(arg):
            operands = [word for word in args[i + 1 :] if not word.startswith("-")]
            return operands[0] if operands else None
    if not reads_input(args):
        return None  # a script file
    if fed is not None:
        return fed
    return None if from_file else printed(piped)


def nested_script(command: list[str], piped: list[str]) -> str | None:
    """The text `command` runs as shell commands: what a shell is given, or the words of `eval`
    and `watch`."""
    head = basename(command[0])
    if head in SHELLS:
        return shell_script(command[1:], piped)
    if head == "watch":
        i = 1
        while i < len(command) and command[i].startswith("-"):
            i += 2 if command[i] in WATCH_VALUE_OPTIONS else 1
        return " ".join(command[i:])
    return " ".join(command[1:]) if head == "eval" else None


def restore(token: str, inner: list[str]) -> str:
    """`token` with the substitutions back in place of the placeholders of `substitutions`,
    for a nested `bash -c` or `eval`, which finds them itself."""
    return PLACEHOLDER.sub(lambda match: f"$({inner[int(match[1])]})", token)
