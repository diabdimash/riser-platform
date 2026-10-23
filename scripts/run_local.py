"""Run the web service on this machine, for development and testing.

    python scripts/run_local.py

Reads settings from ``.env`` and switches on email-and-password sign-in for
test accounts (spec decision 9) — never set in production, where sign-in is
Google only. Listens on localhost only.

Applies any database migration not yet applied first, and says which: the
code started next expects them, and a missing one fails on the first page
that needs it rather than here. Here only: a deployed service has several
processes starting at once, and migrates as a step of its own.
"""

import os
import pathlib
import sys

import uvicorn

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
os.environ.setdefault("WEB_PASSWORD_LOGIN", "1")


def migrate() -> None:
    from app.adapters.postgres import migrate as apply
    from app.admin import MIGRATIONS, load_local_env

    load_local_env()
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("  DATABASE_URL is not set in .env; not migrating.", flush=True)
        return
    applied = apply(dsn, MIGRATIONS)
    print(
        f"  Database migrated: {', '.join(applied)}" if applied else "  Database up to date.",
        flush=True,
    )


if __name__ == "__main__":
    migrate()
    # uvicorn announces 127.0.0.1; the pages live at localhost (see
    # PUBLIC_BASE_URL), and 127.0.0.1 now redirects there anyway.
    print("\n  Open http://localhost:8000 in your browser.\n", flush=True)
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, env_file=str(ROOT / ".env"))
