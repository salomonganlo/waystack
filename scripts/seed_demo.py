"""Reset the local database to the demo data: `uv run python scripts/seed_demo.py --yes`."""

import sys

from app.seed import main

if __name__ == "__main__":
    sys.exit(main())
