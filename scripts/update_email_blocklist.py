"""Replace the temporary-email list with a newer copy that you downloaded and looked at:

    uv run python scripts/update_email_blocklist.py PATH

It downloads nothing. The file replaces the list only when every check passes: one lower-case
ASCII domain a line, sorted, none repeated, a plausible change in size, and no domain that
would refuse an everyday email provider. Source: app/data/disposable_email_blocklist.md.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from pathlib import Path

# `app` is not an installed package, and a script's own folder is what lands on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.domain.email_domains import BLOCKLIST_PATH, with_parents  # noqa: E402

LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
# At least two labels; the last one starts with a letter, so an IP address is no domain.
DOMAIN = re.compile(rf"(?=.{{1,253}}\Z)(?:{LABEL}\.)+(?=[a-z]){LABEL}")
# The new list's size as a share of the current one: outside it, the file is probably cut
# short or another list.
SMALLEST, LARGEST = 0.8, 1.5
SHOWN = 20  # problems printed

EVERYDAY_PROVIDERS = (
    "aol.com",
    "bluewin.ch",
    "comcast.net",
    "duck.com",
    "fastmail.com",
    "free.fr",
    "gmail.com",
    "gmx.com",
    "gmx.de",
    "gmx.net",
    "googlemail.com",
    "hey.com",
    "hotmail.co.uk",
    "hotmail.com",
    "hotmail.fr",
    "icloud.com",
    "laposte.net",
    "libero.it",
    "live.com",
    "mac.com",
    "mail.com",
    "mail.ru",
    "mailbox.org",
    "me.com",
    "msn.com",
    "naver.com",
    "orange.fr",
    "outlook.com",
    "outlook.fr",
    "pm.me",
    "posteo.de",
    "privaterelay.appleid.com",
    "proton.me",
    "protonmail.com",
    "qq.com",
    "rediffmail.com",
    "seznam.cz",
    "sfr.fr",
    "t-online.de",
    "tuta.com",
    "uol.com.br",
    "users.noreply.github.com",
    "wanadoo.fr",
    "web.de",
    "wp.pl",
    "yahoo.co.in",
    "yahoo.co.uk",
    "yahoo.com",
    "yahoo.com.br",
    "yahoo.fr",
    "yandex.ru",
    "ymail.com",
    "zoho.com",
    "163.com",
)


def problems(new: bytes, current: bytes) -> list[str]:
    """Why `new` must not replace `current`; empty when it may."""
    try:
        text = new.decode("ascii")
    except UnicodeDecodeError as error:
        return [f"not ASCII (byte {error.start})"]

    found = []
    if text and not text.endswith("\n"):
        found.append("does not end with a line break")
    lines = text.removesuffix("\n").split("\n") if text else []
    previous = ""
    for number, line in enumerate(lines, start=1):
        if not DOMAIN.fullmatch(line):
            found.append(f"line {number}: not a lower-case ASCII domain: {line[:80]!r}")
        elif line == previous:
            found.append(f"line {number}: repeated: {line}")
        elif line < previous:
            found.append(f"line {number}: out of order: {line}")
        previous = line

    before = len(current.splitlines())
    if not SMALLEST * before <= len(lines) <= LARGEST * before:
        found.append(f"{len(lines)} domains, now {before}: too large a change")

    listed = set(lines)
    found += [
        f"{domain} would refuse the everyday provider {provider}"
        for provider in EVERYDAY_PROVIDERS
        for domain in with_parents(provider)
        if domain in listed
    ]
    return found


def main(argv: list[str], blocklist: Path = BLOCKLIST_PATH) -> int:
    parser = argparse.ArgumentParser(description="Replace the temporary-email list.")
    parser.add_argument("path", type=Path, help="the new list, already downloaded")
    path = parser.parse_args(argv).path
    try:
        new = path.read_bytes()
    except OSError as error:
        print(f"email list: cannot read the new list: {error}", file=sys.stderr)
        return 1

    if found := problems(new, blocklist.read_bytes()):
        for problem in found[:SHOWN]:
            print(f"email list: {problem}", file=sys.stderr)
        if len(found) > SHOWN:
            print(f"email list: and {len(found) - SHOWN} more", file=sys.stderr)
        print("The list was not changed.", file=sys.stderr)
        return 1

    # Written beside the list, then swapped in: an interrupted run leaves the old list whole.
    partial = blocklist.with_suffix(".new")
    partial.write_bytes(new)
    os.replace(partial, blocklist)
    print(f"Replaced {blocklist.name}: {len(new.splitlines())} domains")
    print(f"SHA-256 {hashlib.sha256(new).hexdigest()}")
    print(f"Now put these, the commit and the date in {blocklist.with_suffix('.md').name}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
