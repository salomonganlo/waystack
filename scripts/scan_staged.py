#!/usr/bin/env python3
"""pre-commit: block secrets and personal data before they become permanent.

The same as `check_leaks.py --staged`. It keeps its own name because `core.hooksPath` can
point every worktree at one checkout's hooks: a pre-commit hook and the scripts it calls
may then come from different branches.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_leaks  # noqa: E402


def main(root: Path = ROOT) -> int:
    return check_leaks.main(["--staged"], root=root)


if __name__ == "__main__":
    raise SystemExit(main())
