"""Administration from a terminal: ``python -m app.admin <command>``.

The things that have no endpoint, on purpose — creating the schema, creating
a project, deciding who may see it. None of these should be reachable by an
operator's token. They run with the server's own credentials, on a machine
that has them: a developer's, or the host's shell.

    python -m app.admin migrate
    python -m app.admin create-project --name "Rig A" --model HMF --drive-folder <id>
    python -m app.admin add-member --project <id> --email someone@example.com --role editor
    python -m app.admin grant-system-admin --email someone@example.com
    python -m app.admin token --email someone@example.com
    python -m app.admin check-login --email someone@example.com
    python -m app.admin google-login            (testing only, ADR-0013)
    python -m app.admin check-drive --folder <id>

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
    from .adapters.postgres import PostgresRepository

    return PostgresRepository.from_env()


# ---------------------------------------------------------------------------


def cmd_migrate(args) -> int:
    from .adapters.postgres import migrate

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("DATABASE_URL is not set.", file=sys.stderr)
        return 1
    applied = migrate(dsn, MIGRATIONS)
    print("Applied: " + ", ".join(applied) if applied else "Up to date.")
    return 0


def cmd_create_project(args) -> int:
    from .projects import record_project

    project = record_project(
        _repo(), args.name, args.model, args.drive_folder, args.autonomy, None, via="admin"
    )
    print(project.id)
    return 0


def cmd_add_member(args) -> int:
    repo = _repo()
    if repo.get_project(args.project) is None:
        print(f"No project {args.project}.", file=sys.stderr)
        return 1
    operator_id = repo.operator_id_for_email(args.email)
    if operator_id is None:
        print(
            f"No Supabase user with email {args.email}. Create the user in "
            f"Supabase (Authentication -> Users) first.",
            file=sys.stderr,
        )
        return 1
    from .projects import record_role

    previous = repo.member_role(args.project, operator_id)
    record_role(repo, args.project, operator_id, args.role, previous, None, args.email, via="admin")
    print(f"{args.email} ({operator_id}) is now {args.role} on project {args.project}.")
    return 0


def cmd_grant_system_admin(args) -> int:
    repo = _repo()
    operator_id = repo.operator_id_for_email(args.email)
    if operator_id is None:
        print(f"No Supabase user with email {args.email}.", file=sys.stderr)
        return 1
    with repo.transaction():
        repo.add_system_admin(operator_id)
        repo.add_audit(
            event="system_admin.granted",
            actor="system",
            detail={"operator_id": operator_id, "email": args.email, "via": "admin"},
        )
    print(f"{args.email} is now a system admin.")
    return 0


def _sign_in(email: str) -> str | None:
    """Email-and-password sign-in; returns an access token or None.

    The password is read from the terminal and sent only to Supabase.
    """
    import requests

    url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_PUBLISHABLE_KEY")
    if not url or not key:
        print("SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY must be set.", file=sys.stderr)
        return None
    password = getpass.getpass(f"Supabase password for {email}: ")
    r = requests.post(
        f"{url}/auth/v1/token?grant_type=password",
        headers={"apikey": key},
        json={"email": email, "password": password},
        timeout=30,
    )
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
    from .access import InvalidToken
    from .adapters.supabase_auth import SupabaseAuthenticator

    token = _sign_in(args.email)
    if token is None:
        return 1
    try:
        operator = SupabaseAuthenticator.from_env().authenticate(token)
    except InvalidToken as e:
        print(f"Signed in, but the server would refuse the token: {e}", file=sys.stderr)
        return 1
    print(f"OK - the server accepts you as {operator.email} (id {operator.id}).")
    return 0


def cmd_google_login(args) -> int:
    """Approve, once, the system acting as a Google account in Drive.

    Testing only (ADR-0013): opens Google's consent page in a browser, and
    saves the resulting refresh token where GOOGLE_USER_TOKEN_FILE points.
    That file is a credential for the whole of the account's Drive, so it is
    refused anywhere inside the repository.
    """
    from google_auth_oauthlib.flow import InstalledAppFlow

    from .adapters.google_drive import SCOPES

    client_file = args.client_file or os.environ.get("GOOGLE_OAUTH_CLIENT_FILE")
    out = args.out or os.environ.get("GOOGLE_USER_TOKEN_FILE")
    if not client_file or not out:
        print(
            "Set GOOGLE_OAUTH_CLIENT_FILE and GOOGLE_USER_TOKEN_FILE "
            "(or pass --client-file and --out).",
            file=sys.stderr,
        )
        return 1

    repo_root = MIGRATIONS.parent.parent
    out_path = pathlib.Path(out).resolve()
    if repo_root == out_path or repo_root in out_path.parents:
        print(
            f"Refusing to write a Google credential inside the repository "
            f"({out_path}). Keep it in a secrets folder outside it.",
            file=sys.stderr,
        )
        return 1

    flow = InstalledAppFlow.from_client_secrets_file(client_file, SCOPES)
    # offline + consent: without both, Google may omit the refresh token, and
    # the saved file would stop working within the hour.
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    if not creds.refresh_token:
        print("Google returned no refresh token; nothing saved.", file=sys.stderr)
        return 1
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(creds.to_json(), encoding="utf-8")
    print("Saved. The system can now act in Drive as the account you approved.")
    return 0


def cmd_reconcile(args) -> int:
    """The project's Drive check, now, as the five-minute job runs it.

    Drive and the database only: no photo is read and nothing is uploaded,
    so it is safe for trying out what a move or a rename in Drive does.
    """
    from .adapters.google_drive import GoogleDrive
    from .drive_sync import reconcile_project

    repo = _repo()
    project = None
    try:
        project = repo.get_project(args.project)
    except Exception:
        pass  # not an id: try it as a name
    if project is None:
        project = next((p for p in repo.list_active_projects() if p.name == args.project), None)
    if project is None:
        print(f"No active project {args.project}.", file=sys.stderr)
        return 1
    r = reconcile_project(repo, GoogleDrive.from_env(), project.id)
    if r.skipped:
        print("Another Drive check has the project right now; try again in a moment.")
        return 0
    if r.error:
        print(f"{project.name}: {r.error}", file=sys.stderr)
        return 1
    print(
        f"{project.name}: {'full walk' if r.full_sync else 'changes'}; "
        f"{r.joints_discovered} joint(s) new, {r.joints_renamed} renamed; photos: "
        f"{r.photos_discovered} new, {r.photos_moved} moved, {r.photos_replaced} replaced, "
        f"{r.photos_removed} removed, {r.photos_restored} back."
    )
    return 0


def cmd_check_drive(args) -> int:
    """Show what the system can see in a folder, before it becomes a project.

    Prints folder and file names only: enough to tell "these are my joints"
    from "the folder is invisible to the configured identity", which Drive
    reports as an empty folder rather than an error.
    """
    from .adapters.google_drive import GoogleDrive

    drive = GoogleDrive.from_env()
    children = drive.list_children(args.folder)
    joints = sorted(c.name for c in children if c.is_folder and not c.name.startswith(("_", ".")))
    if not children:
        print(
            "Nothing visible. Either the folder is empty, or the configured "
            "Drive identity cannot see it (check sharing, and "
            "GOOGLE_SHARED_DRIVE_ID).",
            file=sys.stderr,
        )
        return 1
    print(f"{len(joints)} joint folder(s): {', '.join(joints) or '-'}")
    for name in joints[:5]:
        folder = next(c for c in children if c.is_folder and c.name == name)
        images = [f for f in drive.list_children(folder.id) if f.is_image]
        print(f"  {name}: {len(images)} photo(s)")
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
    p.add_argument(
        "--drive-folder", required=True, help="Drive folder id holding the project's joint folders"
    )
    p.add_argument("--autonomy", default="assisted", choices=["assisted", "autonomous"])

    p = sub.add_parser("add-member", help="give an operator a role in a project")
    p.add_argument("--project", required=True)
    p.add_argument("--email", required=True)
    p.add_argument("--role", required=True, choices=["viewer", "editor", "reviewer", "admin"])

    p = sub.add_parser(
        "grant-system-admin", help="let someone create projects and appoint their admins"
    )
    p.add_argument("--email", required=True)

    p = sub.add_parser("token", help="print an access token for trying the API")
    p.add_argument("--email", required=True)

    p = sub.add_parser("check-login", help="sign in and check the server accepts the token")
    p.add_argument("--email", required=True)

    p = sub.add_parser(
        "google-login", help="testing only: let the system act as a Google account in Drive"
    )
    p.add_argument("--client-file", help="OAuth client JSON from Google Cloud")
    p.add_argument("--out", help="where to save the token, outside the repository")

    p = sub.add_parser("check-drive", help="list what the system sees in a folder")
    p.add_argument("--folder", required=True)

    p = sub.add_parser(
        "reconcile", help="check one project's Drive folder now; reads no photos, costs nothing"
    )
    p.add_argument("--project", required=True, help="project id, or its exact name")

    args = parser.parse_args(argv)
    return {
        "migrate": cmd_migrate,
        "create-project": cmd_create_project,
        "add-member": cmd_add_member,
        "grant-system-admin": cmd_grant_system_admin,
        "token": cmd_token,
        "check-login": cmd_check_login,
        "google-login": cmd_google_login,
        "check-drive": cmd_check_drive,
        "reconcile": cmd_reconcile,
    }[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
