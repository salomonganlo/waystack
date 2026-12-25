"""What the paid AI and search calls cost, by kind: `uv run python scripts/ai_spending.py`.

It reads the ledger of the configured database (`DATABASE_URL`) and changes nothing. A call
under way counts at its highest cost.
"""

import sys
from pathlib import Path

# `app` is not an installed package, and a script's own folder is what lands on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy.exc import OperationalError, ProgrammingError  # noqa: E402
from sqlmodel import create_engine  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import connect_args  # noqa: E402
from app.domain.budget import Period  # noqa: E402
from app.ledger import Ledger, spending_report  # noqa: E402


def main() -> int:
    settings = Settings()
    args = connect_args(settings.database_url, settings.database_busy_timeout_seconds)
    engine = create_engine(settings.database_url, connect_args=args)
    ledger = Ledger(engine, settings.budget)
    try:
        reports = [spending_report(ledger, period) for period in Period]
    except (OperationalError, ProgrammingError):
        print(
            "The database did not answer, or has no ledger yet: check DATABASE_URL, and start"
            " the app once to bring the database up to date.",
            file=sys.stderr,
        )
        return 1
    finally:
        engine.dispose()
    print("\n\n".join(reports))
    return 0


if __name__ == "__main__":
    sys.exit(main())
