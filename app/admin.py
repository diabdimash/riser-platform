"""Administration from a terminal: ``python -m app.admin <command>``.

The things that have no endpoint, on purpose — creating the schema, creating
a project, deciding who may see it. None of these should be reachable by an
operator's token. They run with the server's own credentials, on a machine
that has them: a developer's, or the host's shell.

    python -m app.admin migrate
    python -m app.admin create-project --name "Rig A" --model HMF --drive-folder <id>
    python -m app.admin add-member --project <id> --email someone@example.com
    python -m app.admin token --email someone@example.com
    python -m app.admin check-login --email someone@example.com

Settings come from the environment, or from a ``.env`` file in the working
directory when one exists (local development only; nothing reads it in
production).
"""

from __future__ import annotations

import argparse
import getpass
import os
import pathlib
import sys
from typing import Optional

MIGRATIONS = pathlib.Path(__file__).resolve().parent.parent / "db" / "migrations"


def load_local_env() -> None:
    """Read ``.env`` if present. A no-op where there is none, i.e. hosted."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    # The working directory's .env, named explicitly: python-dotenv's own
    # search walks from the calling file and fails outright under stdin.
    load_dotenv(pathlib.Path.cwd() / ".env", override=False)


def _repo():
    from .postgres import PostgresRepository
    return PostgresRepository.from_env()


# ---------------------------------------------------------------------------

def cmd_migrate(args) -> int:
    from .postgres import migrate

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("DATABASE_URL is not set.", file=sys.stderr)
        return 1
    applied = migrate(dsn, MIGRATIONS)
    print("Applied: " + ", ".join(applied) if applied else "Up to date.")
    return 0


def cmd_create_project(args) -> int:
    from lib.riser_model import get_riser_model

    model = get_riser_model(args.model).name      # refuses unknown models
    repo = _repo()
    with repo.transaction():
        project = repo.create_project(args.name, model, autonomy=args.autonomy,
                                      drive_folder_id=args.drive_folder)
        repo.add_audit(event="project.created", actor="system",
                       project_id=project.id,
                       detail={"name": args.name, "riser_model": model,
                               "autonomy": args.autonomy,
                               "drive_folder_id": args.drive_folder,
                               "via": "admin"})
    print(project.id)
    return 0


def cmd_add_member(args) -> int:
    repo = _repo()
    if repo.get_project(args.project) is None:
        print(f"No project {args.project}.", file=sys.stderr)
        return 1
    operator_id = repo.operator_id_for_email(args.email)
    if operator_id is None:
        print(f"No Supabase user with email {args.email}. Create the user in "
              f"Supabase (Authentication -> Users) first.", file=sys.stderr)
        return 1
    with repo.transaction():
        repo.add_member(args.project, operator_id)
        repo.add_audit(event="project.member_added", actor="system",
                       project_id=args.project,
                       detail={"operator_id": operator_id,
                               "email": args.email, "via": "admin"})
    print(f"{args.email} ({operator_id}) can now see project {args.project}.")
    return 0


def _sign_in(email: str) -> Optional[str]:
    """Email-and-password sign-in; returns an access token or None.

    The password is read from the terminal and sent only to Supabase.
    """
    import requests

    url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_PUBLISHABLE_KEY")
    if not url or not key:
        print("SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY must be set.",
              file=sys.stderr)
        return None
    password = getpass.getpass(f"Supabase password for {email}: ")
    r = requests.post(f"{url}/auth/v1/token?grant_type=password",
                      headers={"apikey": key},
                      json={"email": email, "password": password},
                      timeout=30)
    if r.status_code != 200:
        print(f"Sign-in failed ({r.status_code}): {r.text[:300]}", file=sys.stderr)
        return None
    return r.json()["access_token"]


def cmd_token(args) -> int:
    """Print an access token, for trying the API by hand."""
    token = _sign_in(args.email)
    if token is None:
        return 1
    print(token)
    return 0


def cmd_check_login(args) -> int:
    """Sign in, then verify the token exactly as the server will.

    Prints who the server would take you to be — never the token.
    """
    from .auth import InvalidToken, SupabaseAuthenticator

    token = _sign_in(args.email)
    if token is None:
        return 1
    try:
        operator = SupabaseAuthenticator.from_env().authenticate(token)
    except InvalidToken as e:
        print(f"Signed in, but the server would refuse the token: {e}",
              file=sys.stderr)
        return 1
    print(f"OK - the server accepts you as {operator.email} (id {operator.id}).")
    return 0


# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    load_local_env()

    parser = argparse.ArgumentParser(prog="python -m app.admin")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("migrate", help="apply database migrations")

    p = sub.add_parser("create-project", help="register a project")
    p.add_argument("--name", required=True)
    p.add_argument("--model", required=True, help="riser model, e.g. HMF or FTH")
    p.add_argument("--drive-folder", required=True,
                   help="Drive folder id holding the project's joint folders")
    p.add_argument("--autonomy", default="assisted",
                   choices=["assisted", "autonomous"])

    p = sub.add_parser("add-member", help="let an operator see a project")
    p.add_argument("--project", required=True)
    p.add_argument("--email", required=True)

    p = sub.add_parser("token", help="print an access token for trying the API")
    p.add_argument("--email", required=True)

    p = sub.add_parser("check-login",
                       help="sign in and check the server accepts the token")
    p.add_argument("--email", required=True)

    args = parser.parse_args(argv)
    return {
        "migrate": cmd_migrate,
        "create-project": cmd_create_project,
        "add-member": cmd_add_member,
        "token": cmd_token,
        "check-login": cmd_check_login,
    }[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
