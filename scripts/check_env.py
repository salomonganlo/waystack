"""Check the environment before starting the app: `uv run python scripts/check_env.py`."""

import sys
from pathlib import Path

# `app` is not an installed package, and a script's own folder is what lands on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.envcheck import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
