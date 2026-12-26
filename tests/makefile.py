"""Run the project's `make` targets in a test, with the output they give on a terminal."""

import os
import subprocess

from app.config import PROJECT_ROOT

SET_BY_MAKE = {"MAKELEVEL", "MAKEFLAGS", "MFLAGS"}
"""What a `make` above the tests hands down (`make test-postgres`, as in CI): with these an
inner `make` prints "Entering directory" lines, and takes the outer one's options."""


def make(*args: str) -> subprocess.CompletedProcess[str]:
    env = {name: value for name, value in os.environ.items() if name not in SET_BY_MAKE}
    return subprocess.run(
        ["make", *args], cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, check=False
    )


def commands_of(*targets: str) -> list[str]:
    """The commands the targets would run, in order (`make -n`)."""
    result = make("-n", *targets)
    result.check_returncode()
    return [line for line in result.stdout.splitlines() if line.strip()]
