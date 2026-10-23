"""The pages (ADR-0015).

Server-rendered: every page is built here from the same core functions the API
uses, and the browser receives finished HTML. Nothing here decides what an
operator may do — that is ``require_role``, exactly as for the API —
it only decides how the answer looks.

Two guards apply to every page and are easy to forget, so they are
structural rather than per-route:

  * ``web_operator`` — a page needs a signed-in operator, and renews an
    expired access token from the refresh cookie on the way through.
  * ``same_origin`` — every state-changing request must come from one of our
    own pages. Session cookies are sent by the browser automatically, so
    without this any other site could submit a form that acts as the
    signed-in operator.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from urllib.parse import quote, urlencode, urlparse

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import notices, projects
from ..access import (
    InvalidToken,
    NotAMember,
    NotPermitted,
    Operator,
    ProjectNotFound,
    require_role,
    role_allows,
)
from ..deps import get_authenticator, get_drive, get_extractor, get_merit, get_repository
from ..drive_sync import is_folder_problem, reconcile_project
from ..inspection.joint import (
    JOINT_STATUSES,
    PHOTO_TYPES,
    SHEET_INPUTS,
    joint_flags,
    natural_key,
    needs_attention,
    same_joint,
)
from ..inspection.review import review_queue
from ..inspection.timeline import short_time
from ..repository import Repository
from ..worker import processing
from . import session as sess

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


# ---------------------------------------------------------------------------
# Settings and seams
# ---------------------------------------------------------------------------


def public_base_url() -> str:
    """Where browsers reach this server; Google sends them back here."""
    return os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")


def password_login_enabled() -> bool:
    """Email-and-password sign-in, for test accounts only (spec decision 9)."""
    return os.environ.get("WEB_PASSWORD_LOGIN") == "1"


def get_sessions():
    """The Supabase session exchange. Overridden in tests with a fake."""
    return sess.SupabaseSessions.from_env()


def _secure_cookies() -> bool:
    return public_base_url().startswith("https://")


def _set_session(response, tokens: sess.Tokens) -> None:
    common = dict(httponly=True, samesite="lax", secure=_secure_cookies(), path="/")
    response.set_cookie(
        sess.ACCESS_COOKIE, tokens.access_token, max_age=tokens.expires_in, **common
    )
    response.set_cookie(
        sess.REFRESH_COOKIE, tokens.refresh_token, max_age=sess.SESSION_DAYS * 86400, **common
    )


def _clear_session(response) -> None:
    for name in (sess.ACCESS_COOKIE, sess.REFRESH_COOKIE):
        response.delete_cookie(name, path="/")


def _safe_next(value: str | None) -> str:
    """Only a path on this site. "//evil.example" is a URL, not a path."""
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return "/projects"


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------


class LoginRequired(Exception):
    def __init__(self, next_path: str):
        self.next_path = next_path


class PageNotFound(Exception):
    pass


class PageForbidden(Exception):
    def __init__(self, message: str):
        self.message = message


def web_operator(
    request: Request, authenticator=Depends(get_authenticator), sessions=Depends(get_sessions)
) -> Operator:
    """The signed-in operator, renewing an expired session on the way.

    New tokens are left on ``request.state`` for :func:`page` to write back,
    because a page returns its own response object.
    """
    access = request.cookies.get(sess.ACCESS_COOKIE)
    if access:
        try:
            return authenticator.authenticate(access)
        except InvalidToken:
            pass  # expired, most likely

    refresh = request.cookies.get(sess.REFRESH_COOKIE)
    if refresh:
        try:
            tokens = sessions.refresh(refresh)
            operator = authenticator.authenticate(tokens.access_token)
            request.state.new_session = tokens
            return operator
        except (sess.SignInFailed, InvalidToken):
            pass

    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    raise LoginRequired(path)


def same_origin(request: Request) -> None:
    """Refuse a state-changing request that did not come from our own pages.

    Browsers send ``Origin`` on every cross-site POST; ``Referer`` is the
    fallback. A request carrying neither is refused too — no page of ours
    produces one, and an attacker can sometimes arrange for both to be absent.
    """
    expected = urlparse(public_base_url()).netloc
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source or urlparse(source).netloc != expected:
        raise PageForbidden("This request did not come from this site.")


def require_page_role(repo: Repository, project_id: str, operator: Operator, minimum: str) -> str:
    """Role check for pages: the same rule as the API, shown as pages."""
    try:
        return require_role(repo, project_id, operator.id, minimum)
    except (NotAMember, ProjectNotFound):
        raise PageNotFound() from None
    except NotPermitted as e:
        raise PageForbidden(str(e)) from e


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

STATUS_LABELS = {
    "no_photos": "No photos",
    "found": "Found",
    "reading": "Reading",
    "read": "Read",
    "sheets_ready": "Sheets ready",
    "side_done": "One side done",
    "photo_replaced": "Photo replaced",
    "approved": "Approved",
    "upload_pending": "Upload pending",
    "upload_failed": "Upload failed",
    "uploaded": "Uploaded",
}
ROLE_LABELS = {
    "viewer": "Viewer",
    "editor": "Editor",
    "reviewer": "Reviewer",
    "admin": "Project admin",
}


def joint_url(project_id: str, short_number: str, **query) -> str:
    url = f"/projects/{project_id}/joints/{quote(short_number, safe='')}"
    query = {k: v for k, v in query.items() if v}
    return f"{url}?{urlencode(query)}" if query else url


def when(value) -> str:
    """A moment as the pages show it: "2026-10-19 14:05", in UTC."""
    if value is None:
        return ""
    text = value.isoformat() if hasattr(value, "isoformat") else str(value)
    return text[:16].replace("T", " ")


# The day a daily report covers. Any IANA zone works; these are the usual ones.
TIMEZONES = (
    ("Etc/GMT+5", "UTC−5 all year (Merit's dates)"),
    ("America/Chicago", "US Central (Houston)"),
    ("America/New_York", "US Eastern"),
    ("America/Sao_Paulo", "Brazil"),
    ("Europe/London", "UK"),
    ("Africa/Lagos", "West Africa"),
    ("Asia/Dubai", "Gulf"),
    ("Asia/Singapore", "Singapore"),
    ("Australia/Perth", "Western Australia"),
    ("UTC", "UTC"),
)


def zone_name(zone: str) -> str:
    """A time zone as people say it: "UTC−5", not "Etc/GMT+5"."""
    return dict(TIMEZONES).get(zone, zone)


# Every helper templates use, registered here beside the templates — never
# from whichever module happens to be imported first.
templates.env.globals.update(
    STATUS_LABELS=STATUS_LABELS,
    ROLE_LABELS=ROLE_LABELS,
    JOINT_STATUSES=JOINT_STATUSES,
    PHOTO_TYPES=PHOTO_TYPES,
    joint_url=joint_url,
    same_joint=same_joint,
    when=when,
    # A moment in the project's own day: "today 14:20", "yesterday 09:05".
    local_when=lambda at, zone: short_time(at, zone) if at else "",
    TIMEZONES=TIMEZONES,
    zone_name=zone_name,
    # What the sidebar offers follows the role, as the pages' own checks do.
    role_at_least=role_allows,
)


def _asset_version() -> str:
    """A fingerprint of the static files, appended to their URLs.

    Browsers cache stylesheets and scripts; without this, a deployment that
    changes them is invisible to anyone whose cache still holds the old ones.
    A content hash changes exactly when the files do.
    """
    import hashlib

    digest = hashlib.sha256()
    for f in sorted((Path(__file__).parent / "static").glob("*")):
        digest.update(f.read_bytes())
    return digest.hexdigest()[:12]


templates.env.globals["asset_version"] = _asset_version()


def page(request: Request, name: str, status_code: int = 200, **context):
    response = templates.TemplateResponse(request, name, context, status_code=status_code)
    new = getattr(request.state, "new_session", None)
    if new is not None:
        _set_session(response, new)
    return response


# ---------------------------------------------------------------------------
# Sign-in
# ---------------------------------------------------------------------------


@router.get("/")
def home():
    return RedirectResponse("/projects", status_code=303)


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str | None = None, error: str | None = None):
    return page(
        request,
        "login.html",
        next=_safe_next(next),
        error=error,
        password_login=password_login_enabled(),
    )


@router.get("/auth/google")
def sign_in_with_google(request: Request, next: str | None = None, sessions=Depends(get_sessions)):
    verifier = sess.new_verifier()
    callback = f"{public_base_url()}/auth/callback?next={quote(_safe_next(next))}"
    response = RedirectResponse(
        sessions.authorize_url("google", callback, sess.challenge_for(verifier)), status_code=303
    )
    response.set_cookie(
        sess.VERIFIER_COOKIE,
        verifier,
        max_age=600,
        httponly=True,
        samesite="lax",
        secure=_secure_cookies(),
        path="/auth",
    )
    return response


@router.get("/auth/callback")
def sign_in_callback(
    request: Request,
    code: str | None = None,
    next: str | None = None,
    error_description: str | None = None,
    sessions=Depends(get_sessions),
):
    verifier = request.cookies.get(sess.VERIFIER_COOKIE)
    failure = error_description or (
        None if code and verifier else "Sign-in did not complete. Please try again."
    )
    tokens = None
    if failure is None:
        try:
            tokens = sessions.exchange_code(code, verifier)
        except sess.SignInFailed as e:
            failure = f"Sign-in failed: {e}"
    if tokens is None:
        message = failure or "Sign-in did not complete. Please try again."
        response = RedirectResponse(f"/login?error={quote(message)}", status_code=303)
    else:
        response = RedirectResponse(_safe_next(next), status_code=303)
        _set_session(response, tokens)
    response.delete_cookie(sess.VERIFIER_COOKIE, path="/auth")
    return response


@router.post("/login")
def sign_in_with_password(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    next: str = Form("/projects"),
    sessions=Depends(get_sessions),
    _=Depends(same_origin),
):
    if not password_login_enabled():
        raise PageNotFound()
    try:
        tokens = sessions.password(email.strip(), password)
    except sess.SignInFailed as e:
        return page(
            request,
            "login.html",
            status_code=401,
            next=_safe_next(next),
            error=str(e),
            password_login=True,
            email=email,
        )
    response = RedirectResponse(_safe_next(next), status_code=303)
    _set_session(response, tokens)
    return response


@router.post("/logout")
def sign_out(request: Request, sessions=Depends(get_sessions), _=Depends(same_origin)):
    access = request.cookies.get(sess.ACCESS_COOKIE)
    if access:
        sessions.sign_out(access)
    response = RedirectResponse("/login", status_code=303)
    _clear_session(response)
    return response


# ---------------------------------------------------------------------------
# Projects and the dashboard
# ---------------------------------------------------------------------------


def _counts(rows) -> dict:
    counts = {status: 0 for status in JOINT_STATUSES}
    for row in rows:
        counts[row["status"]] += 1
    return counts


# A project's joints as one bar, furthest along first.
PROGRESS = (
    ("uploaded", ("uploaded",), "In Merit"),
    ("approved", ("approved", "upload_pending", "upload_failed"), "Approved"),
    ("ready", ("sheets_ready",), "Sheets ready"),
    ("replaced", ("photo_replaced",), "Photo replaced"),
    ("read", ("read", "reading"), "Being read"),
    ("photos", ("found",), "Photos in, not read"),
    ("waiting", ("no_photos",), "No photos yet"),
)


@router.get("/projects", response_class=HTMLResponse)
def projects_page(
    request: Request,
    show: str = "active",
    q: str | None = None,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
):
    """Every project you are in: the active ones, or the completed ones."""
    summaries = projects.project_summaries(repo, operator.id)
    for summary in summaries:
        summary["progress"] = [
            (key, label, sum(summary["counts"][status] for status in statuses))
            for key, statuses, label in PROGRESS
        ]
    active = [s for s in summaries if s["project"].completed_at is None]
    completed = [s for s in summaries if s["project"].completed_at is not None]
    show = "completed" if show == "completed" else "active"
    shown = completed if show == "completed" else active
    if q:
        needle = q.strip().lower()
        shown = [s for s in shown if needle in s["project"].name.lower()]
    return page(
        request,
        "projects.html",
        operator=operator,
        summaries=shown,
        active_count=len(active),
        completed_count=len(completed),
        show=show,
        q=q or "",
        system_admin=repo.is_system_admin(operator.id),
    )


# Filters beyond the statuses themselves.
ATTENTION = "attention"
# Changed in Drive, or refused by Merit, since this person last opened it.
CHANGED = "changed"


def _flags(r: dict) -> list:
    """``[(label, level, title)]``: the joint's chips in the table's Flags
    column. What is wrong is joint_flags', as on the joint page; this adds
    the person's own "changed since you looked", unless a flag says it."""
    out = [(f.label, f.level, f.title) for f in joint_flags(r)]
    notice = r.get("notice")
    if notice and notice["label"] not in {label for label, _, _ in out}:
        out.append(
            (
                notice["label"],
                "crit" if notice["warn"] else "info",
                "Since you last opened it: " + "; ".join(notice["sentences"]),
            )
        )
    return out


# What a joint's own trail records but is not a change to it.
NOT_A_CHANGE = ("joint.claimed", "joint.released")
BOX_TYPES, PIN_TYPES = SHEET_INPUTS["BOX"], SHEET_INPUTS["PIN"]


def _signed(latest: dict, types: tuple) -> str:
    """Who signed one side: the inspectors' initials on its photos."""
    names: list = []
    for t in types:
        initials = (latest[t].findings.get("signature") or "") if t in latest else ""
        if initials and initials not in names:
            names.append(initials)
    return ", ".join(names)


def _dashboard_rows(repo, project_id, operator, status, q):
    """``(rows, counts, all_rows)``: the rows the filter shows, the count of
    each status, and every row (for what needs doing)."""
    rows = review_queue(repo, project_id, operator.id)
    latest = repo.project_latest_extractions(project_id)
    changed = repo.joint_last_change(project_id, skip=NOT_A_CHANGE)
    marks = notices.by_joint(repo, operator.id, project_id)
    for r in rows:
        r["attention"] = needs_attention(r)
        types = latest.get(r["joint_id"], {})
        r["signed_box"], r["signed_pin"] = _signed(types, BOX_TYPES), _signed(types, PIN_TYPES)
        r["changed_at"] = changed.get(r["joint_id"])
        r["notice"] = marks.get(r["joint_id"])
        r["flags"] = _flags(r)
    every = sorted(rows, key=lambda r: natural_key(r["short_number"]))
    counts = _counts(rows)
    counts[ATTENTION] = sum(1 for r in rows if r["attention"])
    counts[CHANGED] = sum(1 for r in rows if r["notice"])
    if status == ATTENTION:
        rows = [r for r in rows if r["attention"]]
    elif status == CHANGED:
        rows = [r for r in rows if r["notice"]]
    elif status in JOINT_STATUSES:
        rows = [r for r in rows if r["status"] == status]
    if q:
        needle = q.strip().lower()
        rows = [
            r
            for r in rows
            if needle in r["short_number"].lower() or needle in (r["serial_number"] or "").lower()
        ]
    rows.sort(key=lambda r: natural_key(r["short_number"]))
    return rows, counts, every


# The piles of work a person clears, in the order they are shown: each with
# the statuses in it and what clearing it means.
NEEDS = (
    (
        "review",
        ("sheets_ready",),
        "to review",
        "Sheets ready: check the warnings against the photos, then approve.",
    ),
    (
        "replaced",
        ("photo_replaced",),
        "photo replaced",
        "Findings from the earlier photo: read it again, or keep them.",
    ),
    (
        "upload",
        ("approved",),
        "to upload",
        "Approved, not in Merit yet: they go on the next pass, or now.",
    ),
    (
        "failed",
        ("upload_failed", "upload_pending"),
        "upload failed",
        "An upload to Merit failed or never reported back: check Merit first.",
    ),
)


def _needs(repo, project_id, rows) -> list:
    """The piles of work with anything in them, each with its joints."""
    out = []
    for key, statuses, title, why in NEEDS:
        joints = [r["short_number"] for r in rows if r["status"] in statuses]
        if not joints:
            continue
        pile = {"key": key, "statuses": statuses, "title": title, "why": why, "joints": joints}
        if key == "failed":
            attempts = {a.joint_id: a for a in repo.project_merit_uploads(project_id)}
            first = next(r for r in rows if r["short_number"] == joints[0])
            attempt = attempts.get(first["joint_id"])
            if attempt is not None and attempt.error:
                pile["why"] = f"Merit refused {joints[0]}: {attempt.error}"
        out.append(pile)
    return out


def _known_filter(status):
    return status if status in (ATTENTION, CHANGED) or status in JOINT_STATUSES else None


def _processing(repo, project_id):
    run = processing.status(project_id)
    if run and run.get("by"):
        run["by_email"] = repo.emails_for([run["by"]]).get(run["by"])
    return run


@router.get("/projects/{project_id}", response_class=HTMLResponse)
def dashboard_page(
    request: Request,
    project_id: str,
    status: str | None = None,
    q: str | None = None,
    notice: str | None = None,
    error: str | None = None,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    merit_client=Depends(get_merit),
):
    role = require_page_role(repo, project_id, operator, "viewer")
    rows, counts, every = _dashboard_rows(repo, project_id, operator, status, q)
    project = repo.get_project(project_id)
    sync = repo.project_sync_status(project_id)
    return page(
        request,
        "dashboard.html",
        needs=_needs(repo, project_id, every),
        sync=sync,
        folder_problem=is_folder_problem(sync.error),
        can_review=role_allows(role, "reviewer"),
        merit_configured=merit_client is not None,
        operator=operator,
        project=project,
        role=role,
        rows=rows,
        counts=counts,
        total=sum(counts[s] for s in JOINT_STATUSES),
        status=_known_filter(status),
        q=q or "",
        can_edit=role_allows(role, "editor"),
        processing=_processing(repo, project_id),
        notice=notice,
        error=error,
    )


@router.get("/projects/{project_id}/joints-table", response_class=HTMLResponse)
def dashboard_table(
    request: Request,
    project_id: str,
    status: str | None = None,
    q: str | None = None,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
):
    """The table alone, for the dashboard's 30-second refresh."""
    role = require_page_role(repo, project_id, operator, "viewer")
    rows, _, _ = _dashboard_rows(repo, project_id, operator, status, q)
    return page(
        request,
        "_joints_table.html",
        project_id=project_id,
        project=repo.get_project(project_id),
        rows=rows,
        processing=_processing(repo, project_id),
        can_edit=role_allows(role, "editor"),
    )


@router.get("/notifications", response_class=HTMLResponse)
def notifications(
    request: Request,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
):
    """The bell's list, asked for by every page as it opens and each minute."""
    return page(request, "_notices.html", bell=notices.bell(repo, operator.id))


@router.post("/notifications/seen", response_class=HTMLResponse)
def notifications_seen(
    request: Request,
    upto: str | None = None,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    """Mark all seen, up to the newest entry the list showed: the list
    empties, and anything newer stays. History keeps every entry."""
    notices.mark_all_seen(repo, operator.id, upto)
    return page(request, "_notices.html", bell=notices.bell(repo, operator.id))


logger = logging.getLogger(__name__)

# Whole-folder walks a dashboard started in this process, by project: a
# project's first, or its first after it was pointed at another folder.
_WALKS: dict = {}
_WALKS_LOCK = threading.Lock()


def _walking(project_id: str) -> bool:
    with _WALKS_LOCK:
        walk = _WALKS.get(project_id)
        return walk is not None and walk.is_alive()


def _walk_in_background(repo: Repository, drive, project_id: str) -> None:
    """Walk the project's folder in a thread: a large project takes minutes,
    and the page answers now. One at a time, and the Drive check's own lock
    keeps it from racing a scheduled check."""

    def work():
        try:
            reconcile_project(repo, drive, project_id)
        except Exception:  # pragma: no cover - logged
            logger.exception("walking the Drive folder failed for %s", project_id)

    with _WALKS_LOCK:
        walk = _WALKS.get(project_id)
        if walk is not None and walk.is_alive():
            return
        walk = threading.Thread(target=work, name=f"drive-walk-{project_id}", daemon=True)
        _WALKS[project_id] = walk
    walk.start()


@router.post("/projects/{project_id}/drive-pass", response_class=HTMLResponse)
def drive_pass(
    request: Request,
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    """Asked by the dashboard as it is shown: check Drive for the project now.

    Usually the change stream: a few requests however large the project,
    and nothing read or paid for. Skipped when a check ran in the last
    minute, or is running. Answers with the header note and the failed-check
    banner as they stand afterwards, so the page stops saying a check failed
    the moment one works; the table refreshes itself.

    A project with no change token yet is walked whole instead, which can
    take minutes: that runs in the background, and the note says the folder
    is being read until it is done (the page asks again).
    """
    role = require_page_role(repo, project_id, operator, "viewer")
    project = repo.get_project(project_id)
    reading = False
    if drive is not None and project is not None and not project.completed_at:
        if _walking(project_id) or not repo.get_project_sync(project_id):
            _walk_in_background(repo, drive, project_id)
            reading = True
        else:
            reconcile_project(repo, drive, project_id, min_age_seconds=60)
    sync = repo.project_sync_status(project_id)
    return page(
        request,
        "_sync_parts.html",
        sync=sync,
        project=project,
        role=role,
        folder_problem=is_folder_problem(sync.error),
        reading=reading,
    )


@router.post("/projects/{project_id}/process")
def process_now(
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    extractor=Depends(get_extractor),
    _=Depends(same_origin),
):
    """Run the unattended pass for this project now, in the background."""
    require_page_role(repo, project_id, operator, "editor")
    project = repo.get_project(project_id)
    if project is not None and project.completed_at is not None:
        return RedirectResponse(
            f"/projects/{project_id}?error="
            + quote("This project is completed. Reopen it in Settings to process photos."),
            status_code=303,
        )
    try:
        processing.start(repo, drive, extractor, project_id, operator.id)
    except processing.AlreadyRunning:
        return RedirectResponse(
            f"/projects/{project_id}?notice="
            + quote("Already processing this project; the table updates as it goes."),
            status_code=303,
        )
    return RedirectResponse(
        f"/projects/{project_id}?notice="
        + quote(
            f"Processing started: new photos are being read (up to "
            f"{processing.MAX_EXTRACTIONS} this time) and sheets built. The table "
            f"updates as it goes."
        ),
        status_code=303,
    )
