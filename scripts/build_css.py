#!/usr/bin/env python3
"""Compile the Tailwind stylesheet with the standalone Tailwind CLI (no Node, no npm).

    uv run python scripts/build_css.py           # one minified build
    uv run python scripts/build_css.py --watch   # rebuild on template changes (dev)

The `tailwindcss` command comes from the `pytailwindcss` dev dependency, which downloads
the official standalone binary (SHA-256 checked) on first use. The output is committed.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAILWIND_VERSION = "v4.3.5"
INPUT = ROOT / "app" / "styles" / "app.css"
OUTPUT = ROOT / "app" / "static" / "css" / "app.css"


def build(output: Path = OUTPUT, *, watch: bool = False) -> None:
    # Prefer the binary of the running virtualenv, so it works without `uv run` on PATH.
    tailwindcss = shutil.which("tailwindcss", path=Path(sys.executable).parent) or shutil.which(
        "tailwindcss"
    )
    if tailwindcss is None:
        sys.exit("tailwindcss not found: run `uv sync` (it is a dev dependency).")
    command = [tailwindcss, "-i", str(INPUT), "-o", str(output), "--minify"]
    if watch:
        command.append("--watch")
    env = os.environ | {"TAILWINDCSS_VERSION": TAILWIND_VERSION}
    subprocess.run(command, check=True, cwd=ROOT, env=env)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--watch", action="store_true", help="rebuild when templates change")
    parser.add_argument("--output", type=Path, default=OUTPUT, help="where to write the CSS")
    args = parser.parse_args()
    build(args.output, watch=args.watch)


if __name__ == "__main__":
    main()
