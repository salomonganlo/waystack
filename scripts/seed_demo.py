"""Reset the local database to the demo data: `uv run python scripts/seed_demo.py --yes`."""

import sys
from pathlib import Path

# `app` is not an installed package, and a script's own folder is what lands on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.seed import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
