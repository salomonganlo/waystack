"""The deletions of the hosted site, to carry over a restored backup (#262).

    uv run python scripts/deletion_records.py > deletions.jsonl   # often, kept off the server
    uv run python scripts/deletion_records.py --apply deletions.jsonl   # after a restore

It prints one line for each deletion of the last weeks: the person's ID at the sign-in service,
which is personal data, and when. `--apply` deletes those people again where the backup brought
them back; the running app then deletes them at the sign-in service. Applying twice is fine.
It works on the configured database (`DATABASE_URL`). `--apply` also needs the site's `APP_MODE` and
`SESSION_SECRET`: what these people used of their AI allowance stays with a fingerprint.
"""

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

# `app` is not an installed package, and a script's own folder is what lands on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pydantic import AwareDatetime, BaseModel, ValidationError  # noqa: E402
from sqlalchemy.exc import OperationalError, ProgrammingError  # noqa: E402
from sqlmodel import Session, col, select  # noqa: E402

from app.account_deletion import delete_again  # noqa: E402
from app.config import AppMode, Settings  # noqa: E402
from app.db import connect_args, new_engine  # noqa: E402
from app.kept_usage import Fingerprints  # noqa: E402
from app.models import AccountDeletion  # noqa: E402
from app.utc import UtcDatetime  # noqa: E402


class Line(BaseModel):
    """One deletion, as printed and read back."""

    issuer: str
    subject: str
    requested_at: UtcDatetime


class LineRead(Line):
    requested_at: AwareDatetime


def printed(session: Session) -> list[str]:
    records = session.exec(select(AccountDeletion).order_by(col(AccountDeletion.requested_at)))
    return [Line.model_validate(row, from_attributes=True).model_dump_json() for row in records]


def read(path: Path) -> list[LineRead]:
    """Every deletion of the file, or `ValueError` with the number of the first bad line."""
    found: list[LineRead] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            found.append(LineRead.model_validate_json(line))
        except ValidationError:
            raise ValueError(f"line {number} is not a deletion") from None
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="Print the deletions, or apply them again.")
    parser.add_argument("--apply", type=Path, metavar="FILE", help="what this command printed")
    file: Path | None = parser.parse_args().apply
    try:
        lines = read(file) if file else []
    except (OSError, ValueError) as error:
        print(f"Nothing was deleted: {error}", file=sys.stderr)
        return 1
    settings = Settings()
    if lines and not (settings.app_mode is AppMode.HOSTED and settings.session_secret):
        print(
            "Nothing was deleted: --apply needs the site's own settings, with APP_MODE=hosted and"
            " its SESSION_SECRET, or signing up again would give these people a new AI allowance.",
            file=sys.stderr,
        )
        return 1
    secret = settings.session_secret.get_secret_value() if settings.session_secret else ""
    args = connect_args(settings.database_url, settings.database_busy_timeout_seconds)
    engine = new_engine(settings.database_url, connect_args=args)
    try:
        with Session(engine) as session:
            if file is None:
                print("\n".join(printed(session)))
                return 0
            for line in lines:
                delete_again(
                    session,
                    line.issuer,
                    line.subject,
                    Fingerprints.from_secret(secret),
                    requested_at=line.requested_at,
                    now=datetime.now(UTC),
                )
    except (OperationalError, ProgrammingError):
        print(
            "The database did not answer, or is older than these records: check DATABASE_URL,"
            " and start the app once to bring the database up to date.",
            file=sys.stderr,
        )
        return 1
    finally:
        engine.dispose()
    print(f"{len(lines)} deletions applied. The running app removes them from the sign-in service.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
