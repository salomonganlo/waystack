"""The deletions of the hosted site, to carry over a restored backup (#262).

    uv run python scripts/deletion_records.py --save FILE   # often, then moved off the server
    uv run python scripts/deletion_records.py --apply FILE   # after a restore: shows what it would do
    uv run python scripts/deletion_records.py --apply FILE --yes   # does it

`--save` writes every deletion of the last weeks: the person's ID at the sign-in service, which is
personal data, and when. FILE is replaced only once the new one is complete. `--apply` deletes
those people again where the backup brought them back; the running app then deletes them at the
sign-in service. Applying twice is fine. It works on the configured database (`DATABASE_URL`);
`--apply` also needs the site's `APP_MODE`, `SESSION_SECRET` (what these people used of their AI
allowance stays with a fingerprint) and `OIDC_ISSUER`.
"""

import argparse
import os
import sys
import tempfile
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

# `app` is not an installed package, and a script's own folder is what lands on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pydantic import AwareDatetime, BaseModel, Field, ValidationError  # noqa: E402
from sqlalchemy.exc import OperationalError, ProgrammingError  # noqa: E402
from sqlmodel import Session, col, select  # noqa: E402

from app.account_deletion import delete_again  # noqa: E402
from app.config import AppMode, Settings  # noqa: E402
from app.db import connect_args, new_engine  # noqa: E402
from app.kept_usage import Fingerprints  # noqa: E402
from app.models import Account, AccountDeletion  # noqa: E402
from app.utc import UtcDatetime  # noqa: E402

type NotBlank = Annotated[str, Field(pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")]
"""Without NUL, which Postgres cannot hold."""


class Header(BaseModel):
    """The first line. The number of deletions after it shows whether the file is complete."""

    waystack_deletions: Literal[1] = 1  # the version of the format
    saved_at: UtcDatetime
    count: int


class Saved(BaseModel):
    """One deletion."""

    issuer: NotBlank
    subject: NotBlank
    requested_at: AwareDatetime


class Unusable(Exception):
    """The file cannot be applied: nothing was deleted."""


def records(session: Session) -> list[Saved]:
    rows = session.exec(select(AccountDeletion).order_by(col(AccountDeletion.requested_at)))
    return [
        Saved(
            issuer=row.issuer,
            subject=row.subject,
            requested_at=row.requested_at.replace(tzinfo=UTC),
        )
        for row in rows
    ]


def save(path: Path, deletions: Sequence[Saved]) -> None:
    """Write the file under another name, readable by its owner only, and rename it at the end:
    whatever goes wrong before leaves the earlier file as it was."""
    lines: Iterable[BaseModel] = [
        Header(saved_at=datetime.now(UTC), count=len(deletions)),
        *deletions,
    ]
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.writelines(f"{line.model_dump_json()}\n" for line in lines)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def read(path: Path) -> list[Saved]:
    """Every deletion of a complete file, each person once, or `Unusable`."""
    first, *rest = path.read_text(encoding="utf-8").removesuffix("\n").split("\n")
    try:
        header = Header.model_validate_json(first)
    except ValidationError:
        raise Unusable("it is empty, or this script did not save it") from None
    if header.count != len(rest):
        raise Unusable(f"it is not complete: {len(rest)} of {header.count} deletions are there")
    found: dict[tuple[str, str], Saved] = {}
    for number, line in enumerate(rest, start=2):
        try:
            saved = Saved.model_validate_json(line)
        except ValidationError:
            raise Unusable(f"line {number} is not a deletion") from None
        found[saved.issuer, saved.subject] = saved
    return list(found.values())


def developer_of(session: Session, deletion: Saved) -> int | None:
    return session.exec(
        select(Account.developer_id).where(
            Account.issuer == deletion.issuer, Account.subject == deletion.subject
        )
    ).first()


def show(session: Session, deletions: Sequence[Saved]) -> None:
    """What `--yes` would do. It names Waystack's own IDs, not the sign-in service's."""
    back = [(found, d) for d in deletions if (found := developer_of(session, d)) is not None]
    for developer_id, deletion in back:
        print(f"developer {developer_id}, who deleted their account on {deletion.requested_at:%F}")
    print(
        f"Would delete {len(back)} of {len(deletions)} again; {len(deletions) - len(back)} are not"
        " in this database. Nothing was deleted: add --yes to do it."
    )


def apply(session: Session, deletions: Sequence[Saved], fingerprints: Fingerprints) -> None:
    deleted = sum(
        delete_again(
            session,
            deletion.issuer,
            deletion.subject,
            fingerprints,
            requested_at=deletion.requested_at,
            now=datetime.now(UTC),
        )
        for deletion in deletions
    )
    print(f"Deleted: {deleted}. Not found in this database: {len(deletions) - deleted}.")
    print("The running app now has all of them removed from the sign-in service.")


def warn_of_other_issuers(deletions: Sequence[Saved], issuer: str) -> None:
    if others := sum(deletion.issuer != issuer for deletion in deletions):
        print(
            f"{others} of them belong to another sign-in service than OIDC_ISSUER: the app never"
            " deletes them there. Do it by hand, and do not wait for their records to finish.",
            file=sys.stderr,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Save the deletions, or apply them again.")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--save", type=Path, metavar="FILE", help="where to write them")
    what.add_argument("--apply", type=Path, metavar="FILE", help="show what applying would do")
    parser.add_argument("--yes", action="store_true", help="with --apply: do it")
    options = parser.parse_args()
    if options.save and options.yes:
        parser.error("--yes goes with --apply")
    settings = Settings()
    secret, issuer = settings.session_secret, settings.oidc_issuer
    deletions: list[Saved] = []
    if options.apply:
        try:
            deletions = read(options.apply)
        except (OSError, UnicodeDecodeError, Unusable) as error:
            print(f"Nothing was deleted. The file cannot be used: {error}", file=sys.stderr)
            return 1
        if settings.app_mode is not AppMode.HOSTED or not secret or not issuer:
            print(
                "Nothing was deleted: --apply needs the site's own settings, with APP_MODE=hosted,"
                " SESSION_SECRET and OIDC_ISSUER. Without them, signing up again would give these"
                " people a new AI allowance.",
                file=sys.stderr,
            )
            return 1
    args = connect_args(settings.database_url, settings.database_busy_timeout_seconds)
    engine = new_engine(settings.database_url, connect_args=args)
    try:
        with Session(engine) as session:
            if options.save:
                found = records(session)
                save(options.save, found)
                print(f"{len(found)} deletions saved.")
            elif not options.yes:
                show(session, deletions)
            else:
                assert secret  # checked above
                apply(session, deletions, Fingerprints.from_secret(secret.get_secret_value()))
        if options.apply:
            warn_of_other_issuers(deletions, issuer or "")
    except (OperationalError, ProgrammingError):
        print(
            "The database did not answer, or is older than these records: check DATABASE_URL,"
            " and start the app once to bring the database up to date.",
            file=sys.stderr,
        )
        return 1
    except OSError as error:
        print(f"Nothing was saved, and an earlier file is as it was: {error}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
