"""Start the database the app is about to use: `uv run python scripts/start_database.py`.

Part of `make dev` and `make setup`. Only the local Postgres of compose.postgres.yaml needs
starting; a SQLite file or a server of your own does not.
"""

import shutil
import subprocess
import sys
from pathlib import Path

# `app` is not an installed package, and a script's own folder is what lands on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy.engine import make_url  # noqa: E402

from app.config import PROJECT_ROOT, Settings  # noqa: E402
from app.db import LOCAL_POSTGRES_PORT, USE_SQLITE, earlier_file_notice, not_plainly_local  # noqa: E402


def main() -> int:
    settings = Settings()
    if notice := earlier_file_notice(settings):
        print(notice)
    url = make_url(settings.database_url)
    if (
        url.get_backend_name() != "postgresql"
        or url.port != LOCAL_POSTGRES_PORT
        or not_plainly_local(url)
    ):
        return 0
    if shutil.which("docker") is None:
        problem = "Waystack keeps its data in Postgres, which runs in Docker: Docker is not installed."
    elif subprocess.run(["make", "db"], cwd=PROJECT_ROOT, check=False).returncode:
        problem = "The local Postgres did not start: is Docker running?"
    else:
        return 0
    print(problem, USE_SQLITE, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
