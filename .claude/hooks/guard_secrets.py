#!/usr/bin/env python3
"""PreToolUse guard: no secrets in the repo, the logs or the chat.

README rule: "Never keep a secret. No keys, tokens or .env values in your
repo, your logs or the data your service stores."
Exit 2 blocks the tool call and shows the reason to Claude. Input the guard cannot read, and
a crash, block too; `onFailure: "block"` in settings.json covers a hook that cannot start.

A real env file is `.env` or `.env.<name>` in any folder, in any case; `.env.example`,
`.env.sample` and `.env.template` are templates and stay readable. The files under
`trials/logto/.local/` (the secrets and backups of the Logto trial) are guarded the same way.

Blocked for Bash (parsed by `_shell.py`, so nested shells, `eval`, substitutions, wrappers and
pipes into a shell are read as commands):
- a real env file as an operand of a command that shows, copies, moves, sources or sends files,
  also through a glob, braces, a variable set in the same command, `find -exec`, `xargs` or
  `$(ls ...)`; any redirection from or to one;
- inline code (`python -c`, `node -e`, a heredoc or a pipe into an interpreter, awk) with a
  string that names one;
- a recursive grep of the whole project for something key-like (`grep -r API_KEY .`), unless it
  excludes env files or prints only file names or counts;
- a dump of the environment, the expansion of a secret variable, and any key-shaped text.
Text is not a command: commit, PR and issue text, heredoc bodies written to files, and search
patterns pass. Read, Grep and the editing tools are checked by path (and Grep by glob).

Out of scope, since the hook reads only the command and runs nothing:
- a script file, make target or program that opens the env file itself, with or without its name
  as an argument (`python script.py .env`, `docker compose config`), and code piped from a file;
- names built at run time (`'.e' + 'nv'` in code, `while read f`, functions' arguments, symlinks),
  a filter that does not spell the name (`ls -A | grep env | xargs cat`), and commands after a
  quoted `"<<WORD"` that a later line `WORD` seems to close;
- copies of a whole folder (`cp -r . x`, `tar czf x .`), `find . -type f -exec cat {} +`, and a
  recursive grep of a subfolder (other than `trials`) or for text that is not key-like;
- a recursive grep of the whole project that excludes env files but not `.local`.
A string that is only the file's name is blocked in inline code even when nothing opens it.
"""

from __future__ import annotations

import json
import os
import re
import sys
from fnmatch import fnmatch
from pathlib import Path
from typing import NoReturn

PROJECT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
sys.path[:0] = [str(Path(__file__).resolve().parent), str(PROJECT / "scripts")]
from _leaks import SECRET_PATTERNS
from _shell import (
    HEREDOC_WORD,
    PIPE,
    WRAPPERS,
    Prefix,
    basename,
    fold_heredocs,
    heredoc_body,
    nested_script,
    positional,
    printed,
    restore,
    segments,
    standard_input,
    strip_uv_run,
    substitutions,
    unwrap,
)

FIXTURE_DIRS = ("tests/fixtures/",)

ENV_NAME = re.compile(r"\.env(?:[.~$].*)?", re.IGNORECASE)
ENV_TEMPLATE = re.compile(r"\.env\.(?:example|sample|template)", re.IGNORECASE)
ENV_MENTION = re.compile(r"\.env(?!\.(?:example|sample|template)\b)(?!\w)", re.IGNORECASE)
# What a glob is tried against, since the hook does not look at the disk.
REAL_NAMES = (".env", ".env.local", ".env.production", ".env.development", ".env.test")

SECRETS_MENTION = re.compile(rf"{ENV_MENTION.pattern}|(?<!~/)(?<!HOME/)\.local/|logto/\.local", re.IGNORECASE)

SECRET_NAME = r"[A-Za-z0-9_]*(?:API_KEY|TOKEN|SECRET|PASSWORD)\b"
SECRET_VARIABLE = re.compile(rf"\$\{{?{SECRET_NAME}")
KEY_SEARCH = re.compile(  # a search pattern that a line of an env file would match
    r"api.?key|secret|token|passw|credential|\bsk-|lsv2|aiza|^(?:\.[*+]?|\^|\$)?$", re.IGNORECASE
)

SHELL_NAMES = {"bash", "sh", "zsh", "dash", "ksh", "mksh", "ash", "rbash", "fish", "su"}
MORE_WRAPPERS: dict[str, tuple[set[str], int]] = WRAPPERS | {
    "busybox": (set(), 0),
    "toybox": (set(), 0),
    "doas": ({"-u", "-C"}, 0),
    "stdbuf": ({"-i", "-o", "-e"}, 0),
    "ionice": ({"-c", "-n"}, 0),
    "setsid": (set(), 0),
    "unbuffer": (set(), 0),
    "builtin": (set(), 0),
    "noglob": (set(), 0),
    "coproc": (set(), 0),
    "function": (set(), 1),
}
RUN_THEIR_WORDS = {"trap", "watch", "parallel"}
# Commands that run another one somewhere else, after options and operands of their own.
RELAYS = {"docker", "docker-compose", "podman", "kubectl", "ssh", "npx", "uvx", "poetry", "pipenv"}
READERS = set(
    "cat tac less more head tail bat batcat nl strings xxd od hexdump hd rev fold fmt pr column "
    "sort uniq cut paste comm join diff cmp sdiff colordiff vimdiff split csplit expand unexpand "
    "iconv base64 base32 openssl gpg vi vim nvim view nano emacs ed ex pygmentize source . "
    "cp mv ln rsync scp install ditto dd tee sponge tar zip gzip bzip2 xz zstd zcat cpio "
    "curl wget nc".split()
)
EXCLUDES = ("--exclude", "--exclude-dir", "--exclude-from", "--ignore", "--env-file")
GREPS = {"grep", "egrep", "fgrep", "zgrep", "rgrep", "ggrep", "ag", "ack"}
AWKS = {"awk", "gawk", "mawk", "nawk"}
SEDS = {"sed", "gsed"}
SED_FILE = re.compile(r"(?:^|[\s;{}\d$/])[rRwW]\s+(\S+)")
INTERPRETER = re.compile(
    r"(?:python|pypy|ipython|node|nodejs|deno|bun|perl|ruby|php|osascript|lua|Rscript)[\d.]*"
)
CODE_FLAG = re.compile(r"-[A-Za-z0-9]*[ceEmpr]|--eval|--print")
# In these a backtick quotes a string or a command; in Python it is only ever text.
BACKTICKS = re.compile(r"(?:node|nodejs|deno|bun|perl|ruby|php)[\d.]*")
# A string given to a call that runs a command: `os.system("...")`, `run(["sh", "-c", "..."])`.
RUN_CALL = re.compile(
    r"(?:system|open|run|call|output|exec\w*|spawn\w*)\b\s*\(?([^()\n]*)", re.IGNORECASE
)
LOADS_ENV_FILE = re.compile(r"\b(?:dotenv_values|load_dotenv)\b")
GIT_GLOBAL_VALUES = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
GIT_READERS = {
    "show", "cat-file", "diff", "difftool", "blame", "annotate", "archive", "hash-object", "stash",
}  # fmt: skip
GIT_NAMES_ONLY = {"--stat", "--shortstat", "--numstat", "--name-only", "--name-status", "--quiet"}
GIT_VALUES = {"-S", "-G", "-m", "-L", "--grep", "--author", "--format"}
FILE_VALUES = {"-F", "--file", "--field", "--body-file", "--notes-file", "--input"}
# Commands whose quoted text and quoted heredocs are data.
DATA_COMMANDS = GREPS | {"git", "gh", "echo", "printf", "cat", "tee", "rg"}

# Characters that mean something to the shell only outside quotes are moved to a private-use
# range inside quotes, so that the lexer cannot take `";"` or `""` for an operator.
MASKED = {char: chr(0xE100 + ord(char)) for char in ";&|\n()<>$"}
EMPTY = "\ue000"
UNMASKED = {ord(masked): char for char, masked in MASKED.items()} | {ord(EMPTY): ""}


def block(reason: str) -> NoReturn:
    print(
        f"Blocked by guard_secrets: {reason}. Secrets live only in .env (gitignored) "
        "and are read by the app through pydantic-settings; use .env.example for names.",
        file=sys.stderr,
    )
    sys.exit(2)


# --- Names of env files ---------------------------------------------------------------------


def is_env_name(name: str, *, dotglob: bool = False) -> bool:
    """Whether a file name (or a glob, tried on the usual names) is a real env file. A shell
    glob matches a leading dot only when it spells it; `find` and `--include` need `dotglob`."""
    if set(name) & set("*?["):
        return (dotglob or name.startswith(".")) and any(
            fnmatch(real, name.lower()) for real in REAL_NAMES
        )
    return bool(ENV_NAME.fullmatch(name)) and not ENV_TEMPLATE.fullmatch(name)


def in_trial_secrets(path: str, *, whole: bool = True) -> bool:
    """Whether a path is the `.local` folder of the Logto trial or in it: after `logto/`, or
    relative, as from inside the trial. `~/.local` and `/x/.local` are other folders. Any part
    may be a glob. A path that starts with `.*` counts only as a `whole` word: in a piece of a
    word it is far more often a regex."""
    before: list[str] = []
    for part in path.lower().lstrip("<>+ ").split("/"):  # macOS ignores the case
        if part.startswith(".") and part not in {".", ".."} and fnmatch(".local", part):
            named = [name for name in before if name not in {".", ".."}]
            if not named:
                return whole or part.startswith(".l")
            if named[-1] == "logto":
                return True
            # `*/.local`, `trials/*/.local`
            return fnmatch("logto", named[-1]) and (not named[:-1] or fnmatch("trials", named[-2]))
        before.append(part)
    return False


def expand_braces(word: str) -> list[str]:
    """`a{b,c}` as `ab` and `ac`."""
    match = re.search(r"\{([^{}]*,[^{}]*)\}", word)
    if not match:
        return [word]
    return [
        expanded
        for choice in match[1].split(",")
        for expanded in expand_braces(word[: match.start()] + choice + word[match.end() :])
    ]


def may_be_protected(word: str, *, dotglob: bool = False) -> bool:
    """Whether a word of a command may name a protected file, a real env file or a secret of the
    Logto trial: a path, `HEAD:path`, `@path`, `--file=path`, `-Tpath`, or `$(a command that
    lists one)`. It is wide on purpose, so a yes may only ever block: what a search leaves out
    is for `leaves_out_env_files` and `leaves_out_trial_secrets`."""
    if re.match(r"https?://", word):
        return False
    text, inner = substitutions(word)
    if any(lists_env(command) for command in inner):
        return True
    text = re.sub(r"\$\{\w+:?[-=+]([^{}]*)\}", r"\1", text)  # `${F:-.env}`
    return any(
        is_env_name(basename(part).lstrip("<>+ ").rstrip(), dotglob=dotglob)
        or in_trial_secrets(part, whole=part == word)
        for expanded in expand_braces(text)
        for part in (*re.split(r"[=@:,]", expanded), re.sub(r"^-\w", "", expanded))
    )


def leaves_out_env_files(exclusions: list[str]) -> bool:
    """Whether the file globs a search excludes leave out every real env file, whatever its
    name: `.env*`, or `.env` with `.env.*`. It is narrow on purpose, since a yes lets a search
    of the whole project through: a glob for a folder, or for some of the files, is not enough."""
    globs = [
        glob.removeprefix("**/") for exclusion in exclusions for glob in expand_braces(exclusion)
    ]
    return all(any(fnmatch(name, glob) for glob in globs) for name in (*REAL_NAMES, ".env.x-1"))


def leaves_out_trial_secrets(exclusions: list[str]) -> bool:
    """Whether the folder globs a search excludes leave out the Logto trial's `.local`."""
    return any(
        fnmatch(".local", glob.removeprefix("**/").rstrip("/"))
        for exclusion in exclusions
        for glob in expand_braces(exclusion)
    )


def lists_env(command: str) -> bool:
    """Whether the output of `command` is likely to hold the name of a real env file."""
    text, inner = substitutions(fold_heredocs(command))
    return pipeline_lists_env(
        [[restore(unmask(tok), inner) for tok in toks] for _, toks in segments(mask(text))]
    )


def pipeline_lists_env(commands: list[list[str]]) -> bool:
    listed = False
    for words in commands:
        head = basename(words[0]) if words else ""
        if head in GREPS or head == "rg":
            search = Search(head, words[1:])
            if any(is_env_name(re.sub(r"[\\^$()]", "", pattern)) for pattern in search.patterns):
                listed = not search.flags & {"v", "--invert-match"}
        elif head == "find":
            listed |= find_names_env(words[1:])
        else:
            listed |= any(may_be_protected(word) for word in words[1:])
    return listed


# --- Commands that read files ---------------------------------------------------------------


class Search:
    """The arguments of a grep or ripgrep call: patterns, files, globs and flags."""

    NUMERIC = {"m", "A", "B", "C", "--max-count", "--context", "--after-context",
               "--before-context", "--max-depth"}  # fmt: skip
    LONG = NUMERIC | {
        "--regexp", "--file", "--include", "--exclude", "--exclude-dir", "--exclude-from",
        "--glob", "--iglob", "--type", "--type-not", "--replace", "--sort", "--ignore-file",
    }  # fmt: skip

    def __init__(self, head: str, args: list[str]) -> None:
        self.ripgrep = head == "rg"
        self.patterns: list[str] = []
        self.pattern_files: list[str] = []
        self.files: list[str] = []
        self.included: list[str] = []
        self.excluded: list[str] = []
        self.excluded_folders: list[str] = []  # they leave no file of the searched folder out
        self.flags: set[str] = set()
        self.unrestricted = 0  # how many `-u` ripgrep got
        short = set("efmABC") | set("gtTrjME" if self.ripgrep else "dD")
        i = 0
        while i < len(args):
            arg, i = args[i], i + 1
            if arg == "--":
                self.files += args[i:]
                break
            if arg.startswith("--"):
                name, has_value, value = arg.partition("=")
                if name not in self.LONG:
                    self.flags.add(name)
                    self.unrestricted += name == "--unrestricted"
                    continue
            elif arg.startswith("-") and len(arg) > 1:
                at = next((j for j, char in enumerate(arg) if j and char in short), len(arg))
                self.flags |= set(arg[1:at])
                self.unrestricted += arg[1:at].count("u")
                if at == len(arg):
                    continue
                name, value = arg[at], arg[at + 1 :]
                has_value = value
            else:
                self.files.append(arg)
                continue
            if not has_value and i < len(args):
                if name in self.NUMERIC and not args[i].isdigit():
                    continue  # BSD grep's `-C` takes its number only when attached
                value, i = args[i], i + 1
            self.option(name, value)
        if not self.patterns and not self.pattern_files and "--files" not in self.flags:
            self.patterns, self.files = self.files[:1], self.files[1:]

    def option(self, name: str, value: str) -> None:
        if name in {"e", "--regexp"}:
            self.patterns.append(value)
        elif name in {"f", "--file"}:
            self.pattern_files.append(value)
        elif name in {"g", "--glob", "--iglob", "--include"}:
            (self.excluded if value.startswith("!") else self.included).append(value.lstrip("!"))
        elif name == "--exclude":
            self.excluded.append(value)
        elif name == "--exclude-dir":
            self.excluded_folders.append(value)
        elif name == "d" and value == "recurse":
            self.flags.add("r")

    def recursive(self) -> bool:
        """Whether it walks folders and takes in hidden, gitignored files such as an env file."""
        if not self.ripgrep:
            return bool(self.flags & {"r", "R", "--recursive", "--dereference-recursive"})
        ignored = self.unrestricted or any(flag.startswith("--no-ignore") for flag in self.flags)
        hidden = self.unrestricted > 1 or self.flags & {".", "--hidden"}
        return bool(ignored and hidden)

    def prints_lines(self) -> bool:
        names_only = {"l", "c", "q", "--files-with-matches", "--files-without-match", "--count",
                      "--quiet", "--silent", "--files"}  # fmt: skip
        return not self.flags & (names_only | (set() if self.ripgrep else {"L"}))


def searches_env(head: str, args: list[str]) -> bool:
    search = Search(head, args)
    if any(may_be_protected(word) for word in search.files + search.pattern_files):
        return True
    included = [glob for glob in search.included if may_be_protected(glob, dotglob=True)]
    if any("env" in glob.lower() for glob in included):
        return True
    if not (search.recursive() or head == "rgrep") or not search.prints_lines():
        return False
    keys = any(KEY_SEARCH.search(pattern) for pattern in search.patterns)
    # ripgrep has one option for both: `-g '!.local'`.
    folders = search.excluded if search.ripgrep else search.excluded_folders
    if keys and any(map(holds_trial, search.files)) and not leaves_out_trial_secrets(folders):
        return True
    if search.included and not included:
        return False
    # With `-g '!.env*' -g '*'` the last glob wins and takes the env files in again.
    if not included and leaves_out_env_files(search.excluded):
        return False
    return keys and any(holds_project(folder) for folder in search.files or ["."])


def holds_trial(folder: str) -> bool:
    """Whether a folder is `trials` or `trials/logto`, which hold the trial's secrets."""
    return re.search(r"(?:^|/)trials(?:/logto)?/*$", folder, re.IGNORECASE) is not None


def holds_project(folder: str) -> bool:
    """Whether a folder is the project (or the current folder) or one above it."""
    if folder.startswith(("$PWD", "$HOME", "$(pwd", "$(git rev-parse", "~")):
        return True
    if folder.startswith("/"):
        return PROJECT.resolve().is_relative_to(Path(folder).resolve())
    return os.path.normpath(folder).split("/")[0] in {".", ".."}


def find_names_env(args: list[str]) -> bool:
    """Whether a `find` selects env files by name, or starts from one."""
    for i, arg in enumerate(args):
        if arg in {"-name", "-iname", "-path", "-ipath", "-wholename"} and i + 1 < len(args):
            negated = i > 0 and args[i - 1] in {"!", "-not"}
            if not negated and may_be_protected(args[i + 1], dotglob=True):
                return True
    starts = next((i for i, arg in enumerate(args) if arg.startswith("-")), len(args))
    return any(may_be_protected(arg) for arg in args[:starts])


def find_commands(args: list[str]) -> list[list[str]]:
    """The commands `find` runs, with an env file's name for `{}` when it selects them."""
    found = find_names_env(args)
    commands: list[list[str]] = []
    for i, arg in enumerate(args):
        if arg in {"-exec", "-execdir", "-ok", "-okdir"}:
            command = args[i + 1 :]
            stop = next((j for j, word in enumerate(command) if word in {";", "+"}), len(command))
            commands.append(
                [word.replace("{}", ".env") if found else word for word in command[:stop]]
            )
    return commands


def script_operands(args: list[str], values: set[str], explicit: re.Pattern[str]) -> list[str]:
    """The files of an awk or sed call: its first operand is the script, unless an option is."""
    words = positional(args, values)
    return words if any(explicit.match(arg) for arg in args) else words[1:]


def git_reads_env(args: list[str]) -> bool:
    while args and args[0].startswith("-"):
        args = args[2 if args[0] in GIT_GLOBAL_VALUES else 1 :]
    if not args:
        return False
    command, args = args[0], args[1:]
    if command == "grep":
        return searches_env("git grep", args)
    if option_reads_env(args, FILE_VALUES | {"-f"}):
        return True
    patch = {"-p", "-u", "--patch"} & set(args)
    if not patch and (command == "log" or GIT_NAMES_ONLY & set(args)):
        return False
    return command in GIT_READERS | {"log"} and any(
        may_be_protected(word) for word in positional(args, GIT_VALUES)
    )


def option_reads_env(args: list[str], options: set[str]) -> bool:
    """Whether an option that takes a file (`-F x`, `--body-file=x`) is given an env file."""
    return any(
        (arg in options and i + 1 < len(args) and may_be_protected(args[i + 1]))
        or (arg.partition("=")[0] in options and may_be_protected(arg))
        for i, arg in enumerate(args)
    )


def files_of(head: str, args: list[str]) -> list[str]:
    """The arguments of a reader without the ones that leave files out."""
    skipped = {*EXCLUDES, "-x"} if head in {"diff", "zip"} else set(EXCLUDES)
    return [
        arg
        for i, arg in enumerate(args)
        if arg.partition("=")[0] not in skipped and not (i and args[i - 1] in skipped)
    ]


def reads_env(words: list[str]) -> bool:
    """Whether a simple command, wrappers off, shows or copies a real env file."""
    head, args = basename(words[0]), words[1:]
    if may_be_protected(words[0]) or (head in {"cd", "pushd"} and any(map(in_trial_secrets, args))):
        return True
    if head in GREPS or head == "rg":
        return searches_env(head, args)
    if head in AWKS:
        files = script_operands(args, {"-F", "-v", "-f"}, re.compile("-f|--file"))
        return any(map(may_be_protected, files)) or option_reads_env(args, {"-f", "--file"})
    if head in SEDS:
        explicit = re.compile(r"-[A-Za-z]*[ef]|--expression|--file")
        files = script_operands(args, {"-e", "-f", "--expression", "--file"}, explicit)
        files += [match[1] for arg in args for match in SED_FILE.finditer(arg)]
        return any(map(may_be_protected, files)) or option_reads_env(args, {"-f", "--file"})
    if head in {"jq", "yq"}:  # `.env` is a filter there, unless it comes after one
        return any(map(may_be_protected, script_operands(args, {"-f"}, re.compile("-f|--from-file"))))
    if head == "git":
        return git_reads_env(args)
    if head == "gh":
        if args[:1] in (["gist"], ["secret"], ["variable"]):
            return any(map(may_be_protected, args))
        return option_reads_env(args, FILE_VALUES)
    if head == "dotenv":
        return bool({"list", "get"} & set(args))
    if head in SHELL_NAMES or INTERPRETER.fullmatch(head):
        operands = positional(args, {"-o", "-O", "--env-file"})
        inline = any(CODE_FLAG.fullmatch(arg) for arg in args)
        return any(map(may_be_protected, operands if inline else operands[:1]))
    # An unknown command word (`$(echo cat)`) may be a reader.
    return (head in READERS or "$" in words[0]) and any(map(may_be_protected, files_of(head, args)))


# --- Inline code ----------------------------------------------------------------------------


def strings_of(code: str, quotes: str) -> list[str]:
    """The text between two quotes of any kind. The lookahead lets matches overlap, so an
    apostrophe in the code cannot shift the pairs."""
    return re.findall(rf"(?=[{quotes}]([^{quotes}\n]*)[{quotes}])", code)


def check_code(head: str, code: str, variables: dict[str, str]) -> None:
    """Block code with a string that names an env file, or that runs a command reading one."""
    code = HEREDOC_WORD.sub(lambda match: heredoc_body(match[0]) or "", code)
    backticks = BACKTICKS.fullmatch(head) is not None
    strings = strings_of(code, "'\"`" if backticks else "'\"")
    # `".*"` is a regex far more often than a glob, so a glob must spell the name.
    if LOADS_ENV_FILE.search(code) or any(
        (".env" in text.lower() or SECRETS_MENTION.search(text)) and may_be_protected(text)
        for text in strings
    ):
        block("this inline code opens a .env file or a secret of the Logto trial (or names one)")
    run = [text for call in RUN_CALL.findall(code) for text in strings_of(call, "'\"")]
    if backticks:
        run += strings_of(code, "`")
    for text in run:
        if " " in text.strip():
            check(text, variables)


def inline_code(words: list[str], fed: str | None, piped: list[str]) -> list[str]:
    """The code an interpreter runs, as far as the command shows it."""
    head, args = basename(words[0]), words[1:]
    if head in AWKS:
        return args
    if not INTERPRETER.fullmatch(head):
        return []
    inline = any(CODE_FLAG.fullmatch(arg) for arg in args)
    from_stdin = "-" in args or not (inline or positional(args, {"--env-file"}))
    code = (fed if fed is not None else printed(piped)) if from_stdin else None
    return [*args, code] if code else args


# --- The walk over a command ----------------------------------------------------------------


def mask(text: str) -> str:
    """`text` with its quoted or escaped operators and `$` in the private-use range, line
    continuations joined, and a space between an operator and the redirection after it."""
    out: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(text):
        char, after = text[i], text[i + 1 : i + 2]
        i += 1
        if char == "\\" and quote != "'":
            i += 1
            if after == "$" and quote:
                out.append(MASKED["$"])
            elif after != "\n":
                out.append(char + MASKED.get(after, after))
        elif quote:
            if char == quote:
                quote = None
            elif char != "$" or quote == "'":
                char = MASKED.get(char, char)
            out.append(char)
        elif char == "$" and after and after in "'\"":
            continue  # `$'...'`
        elif char in "'\"":
            if after == char:
                out.append(char + EMPTY + char)
                i += 1
            else:
                quote = char
                out.append(char)
        else:
            out.append(" " if char in "<>" and out and out[-1] in tuple(";|()\n") else "")
            out.append(char)
    return "".join(out)


def unmask(text: str) -> str:
    return text.translate(UNMASKED)


def substitute(token: str, variables: dict[str, str]) -> list[str]:
    """`token` (still masked) with the variables the command itself set; a token that is only a
    variable gives one word per word of its value."""
    replaced = re.sub(
        r"\$(?:(\w+)|\{(\w+)\})",
        lambda match: variables.get(match[1] or match[2], match[0]),
        token,
    )
    whole = replaced != token and re.fullmatch(r"\$(?:\w+|\{\w+\})", token)
    return replaced.split() if whole else [replaced]


def peel(words: list[str]) -> tuple[Prefix, list[str]]:
    """Every wrapper off, `uv run` included: (what they set, the command)."""
    merged = Prefix()
    while True:
        prefix, rest = unwrap(words, wrappers=MORE_WRAPPERS)
        merged.assigned |= prefix.assigned
        merged.exported |= prefix.exported
        rest, _ = strip_uv_run(rest)
        if rest == words or not rest:
            return merged, rest
        words = rest


def dumps_environment(words: list[str], prefix: Prefix, rest: list[str]) -> bool:
    wrappers = {basename(word) for word in words[: len(words) - len(rest)]}
    if not rest:
        if "command" in wrappers and {"-v", "-V"} & set(words):
            return False
        return "env" in wrappers or (prefix.exported and not prefix.assigned)
    head, args = basename(rest[0]), rest[1:]
    if prefix.exported:
        return rest == ["-p"]
    if head == "printenv":
        return not args or any(re.fullmatch(SECRET_NAME, arg) for arg in args)
    if head in {"declare", "typeset"}:
        return all(re.fullmatch(r"-[a-z]*[px][a-z]*", arg) for arg in args)
    return rest == ["set"]


def check_heredocs(folded: str, variables: dict[str, str]) -> None:
    """Block what the shell itself runs or expands in the heredocs of a folded command."""
    for match in HEREDOC_WORD.finditer(folded):
        body = heredoc_body(match[0]) or ""
        if match[1]:  # an unquoted delimiter; quotes and `#` mean nothing in the body
            if re.search(rf"(?<!\\){SECRET_VARIABLE.pattern}", body):
                block("this command expands a secret variable")
            for command in substitutions(re.sub(r"['\"#]", " ", body))[1]:
                check(command, variables)
        if match[2]:  # perhaps no heredoc at all: the lines after it are commands
            check(body, variables)


def check(cmd: str, variables: dict[str, str]) -> None:
    """Block `cmd` when a command in it reads an env file, dumps the environment or expands a
    secret. `variables` holds what the command set so far; nested commands share it."""
    folded = fold_heredocs(cmd)
    check_heredocs(folded, variables)
    text, inner = substitutions(folded)
    try:
        commands = segments(mask(text), strict=True)
    except ValueError:
        if SECRETS_MENTION.search(cmd):
            block("this command names a .env file (or the Logto trial's .local folder) and its quotes cannot be parsed")
        commands = segments(mask(text))
    pipeline: list[list[str]] = []
    for operator, tokens in commands:
        if not PIPE.search(operator):
            pipeline = []
        if any(SECRET_VARIABLE.search(token) for token in tokens):
            block("this command expands a secret variable")
        words = [
            restore(word, inner) for token in tokens for word in substitute(token, variables)
        ]
        pipeline.append(check_simple(words, pipeline, variables))
    for command in inner:  # last, so that they see the variables
        check(command, variables)


def check_simple(
    masked: list[str], pipeline: list[list[str]], variables: dict[str, str]
) -> list[str]:
    """Check one simple command, given the ones piped into it; returns it without wrappers."""
    for operator, target in zip(masked, masked[1:]):
        if set(operator) & set("<>") and set(operator) <= set("<>&|") and operator != "<<<":
            if may_be_protected(unmask(target)):
                block("this command redirects a .env file or a secret of the Logto trial")
    kept, fed, _ = standard_input(masked)
    words = [unmask(word) for word in kept]
    fed = None if fed is None else unmask(fed)
    prefix, rest = peel(words)
    variables |= prefix.assigned
    if dumps_environment(words, prefix, rest):
        block("this command dumps the environment")
    # The same command with its heredoc and redirections, as the parser of nested shells wants it.
    command = peel([unmask(word) for word in masked])[1]
    head = basename(rest[0]) if rest else ""
    if head not in DATA_COMMANDS and SECRET_VARIABLE.search("\n".join([*words, fed or ""])):
        block("this command expands a secret variable")
    if not rest:
        return command
    if head == "for" and rest[2:3] == ["in"]:
        variables[rest[1]] = " ".join(rest[3:])
    if "xargs" in map(basename, words[: len(words) - len(rest)]):
        if option_reads_env(words, {"-a", "--arg-file"}):
            block("this command reads a .env file")
        if pipeline_lists_env(pipeline) or any(map(may_be_protected, (fed or "").split())):
            rest = [*rest, ".env"]
    if reads_env(rest):
        block("this command reads a .env file or trials/logto/.local (a search of the "
              "whole project needs --exclude='.env*', for ripgrep -g '!.env*'; one of trials/ "
              "needs --exclude-dir=.local, for ripgrep -g '!.local')")  # fmt: skip
    piped = pipeline[-1] if pipeline else []
    for code in inline_code(rest, fed, piped):
        check_code(head, code, variables)
    if head == "find":
        for found in find_commands(rest[1:]):
            check_simple(found, [], variables)
    if head in RELAYS:
        check_relayed(rest[1:], fed, variables)
    if head in RUN_THEIR_WORDS:
        check(" ".join(positional(rest[1:], {"-n", "-j"})), variables)
    if head in SHELL_NAMES:
        command = ["sh", *command[1:]]
    script = nested_script(command, piped) if command else None
    if script is not None:
        check(script, variables)
    return command


def check_relayed(args: list[str], fed: str | None, variables: dict[str, str]) -> None:
    """Check the command a `docker exec` or `ssh` runs: it starts at the first word that is a
    command the guard knows, or is one quoted word; a heredoc may be its script."""
    for i, arg in enumerate(args):
        name = basename(arg)
        if name in READERS | DATA_COMMANDS | AWKS | SEDS | SHELL_NAMES | {"env", "printenv"} or (
            INTERPRETER.fullmatch(name)
        ):
            check_simple(args[i:], [], variables)
            break
        if " " in arg:
            check(arg, variables)
    if fed is not None:
        check(fed, variables)


# --- The tools ------------------------------------------------------------------------------


def check_bash(cmd: str) -> None:
    for name, pattern in SECRET_PATTERNS.items():
        if pattern.search(cmd):
            block(f"the command contains a {name}")
    check(cmd, {})


def rel(path: str) -> str:
    try:
        return str(Path(path).resolve().relative_to(PROJECT.resolve()))
    except ValueError:
        return path


def check_file(tool: str, tool_input: dict[str, object]) -> None:
    """Block a file tool on an env file (also through a symlink), and a key in new content."""
    given = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
    path = rel(given) if given else ""
    if any(is_env_name(basename(name)) or in_trial_secrets(name) for name in (given, path)):
        action = "reading" if tool == "Read" else "writing"
        block(f"{action} {path} — the agent never opens real env files or the Logto trial's secrets; ask the user to")
    if path.startswith(FIXTURE_DIRS):
        return
    edits = tool_input.get("edits")
    changes = [tool_input, *(edits if isinstance(edits, list) else [])]
    content = "\n".join(
        str(change[field])
        for change in changes
        if isinstance(change, dict)
        for field in ("content", "new_string", "new_source")
        if change.get(field)
    )
    for name, pattern in SECRET_PATTERNS.items():
        if pattern.search(content):
            block(f"the new content of {path or 'the file'} contains a {name}")


def check_grep(tool_input: dict[str, object]) -> None:
    """Block the Grep tool on an env file. It skips gitignored files unless pointed at them."""
    path, glob = str(tool_input.get("path") or ""), str(tool_input.get("glob") or "")
    if path and any(
        is_env_name(basename(name)) or in_trial_secrets(name) for name in (path, rel(path))
    ):
        block(f"searching {rel(path)}")
    if re.search(r"env|\.local", glob, re.IGNORECASE) and not glob.startswith("!") and may_be_protected(glob, dotglob=True):
        block("this search's glob takes in .env files or the Logto trial's secrets")


def main() -> None:
    try:
        data = json.load(sys.stdin)
        tool, tool_input = data["tool_name"], data["tool_input"]
        if tool == "Bash":
            check_bash(tool_input["command"])
        elif tool == "Grep":
            check_grep(tool_input)
        else:
            check_file(tool, tool_input)
    except Exception as error:  # a guard that crashes must not let the call through
        print(
            f"Blocked by guard_secrets: it could not check this call ({type(error).__name__}). "
            "Write the command more simply, or report it.",
            file=sys.stderr,
        )
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
