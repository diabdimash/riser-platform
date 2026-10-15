"""HTTP layer.

Thin by design: parse the request, call the service, shape the response. Any
logic that appears here is in the wrong place — the service layer is what gets
tested, scheduled, and eventually driven by the reconcile pass, and none of
those go through HTTP.

Every dependency — the repository, the vision extractor, Drive, Merit and the
authenticator — arrives through FastAPI's override mechanism, so the tests
exercise real request handling with no database, no network and no API key.

EVERY project-scoped endpoint requires a signed-in operator AND a membership
check. Authentication alone is not enough: the backend connects as the service
role and bypasses row-level security, so a valid token would otherwise reach
any project in the database. ``tests/test_endpoint_guards.py`` asserts this for
every route, because the three endpoints written before sign-in existed were
silently unauthenticated until something went looking.

Generated sheets are filed into Drive and also returned in the response. Both,
deliberately: the response is what a caller can hash and record immediately,
and Drive is where the bytes live afterwards. They cannot be rebuilt — a
regenerated sheet differs byte-for-byte and no longer matches its recorded hash
(ADR-0011) — so the file that was filed is the only copy that will ever satisfy
the audit trail.
"""

from __future__ import annotations

import io
import os
import zipfile

from fastapi import Body, Depends, FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from PIL import Image

from lib.vision import ApiVisionExtractor, VisionExtractorError

from . import service, upload
from .auth import InvalidToken, Operator
from .reconcile import reconcile_project
from .repository import Repository

app = FastAPI(
    title="Riser inspection platform",
    version="0.1.0",
    description="Reads inspector shorthand off riser-joint photographs and "
                "produces the inspection spreadsheets.",
)


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------

def get_repository() -> Repository:
    """Overridden in tests; in production this yields the Postgres adapter."""
    from .postgres import PostgresRepository
    return PostgresRepository.from_env()


def get_extractor():
    """The vision-model seam. Overridden in tests with a fake.

    The API key is read here, at the edge, and never travels further than the
    adapter — which is the whole reason the system is hosted (ADR-0005).
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise HTTPException(503, "Vision model is not configured.")
    return ApiVisionExtractor(api_key)


def get_drive():
    """The Drive seam. Overridden in tests with an in-memory Drive."""
    from .google_drive import GoogleDrive
    return GoogleDrive.from_env()


def get_authenticator():
    """The identity seam. Overridden in tests with a fake."""
    from .auth import SupabaseAuthenticator
    return SupabaseAuthenticator.from_env()


def current_operator(
    authorization: str = Header(default=""),
    authenticator=Depends(get_authenticator),
) -> Operator:
    """The signed-in person, from the bearer token.

    Establishes *who* — never *what they may do*. Membership is checked per
    project inside the service layer, because the backend bypasses row-level
    security and a valid token says nothing about which projects its holder
    may see (ADR-0006).
    """
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Bearer token required.")
    try:
        return authenticator.authenticate(token)
    except InvalidToken:
        raise HTTPException(401, "Invalid or expired token.")


def _guard(exc: Exception):
    """Translate a service-layer refusal into a status code.

    A non-member gets 404, not 403: confirming that a project exists is itself
    information they have no claim to, and a distinct 403 would let anyone
    enumerate projects by watching which ids answer differently.
    """
    if isinstance(exc, service.NotPermitted):
        return HTTPException(403, str(exc))
    if isinstance(exc, service.NotAMember):
        return HTTPException(404, "No such project.")
    if isinstance(exc, service.ProjectNotFound):
        return HTTPException(404, "No such project.")
    return HTTPException(500, "Unexpected error.")


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/projects/{project_id}/joints/{short_number}/photos", status_code=201)
async def upload_photo(
    project_id: str,
    short_number: str,
    file: UploadFile = File(...),
    repo: Repository = Depends(get_repository),
    extractor=Depends(get_extractor),
    operator: Operator = Depends(current_operator),
):
    """Accept one photo, run the vision model on it, and record the findings.

    The joint is created if this is its first photo. The photo's type comes
    from the extraction, not from the filename.
    """
    try:
        service.require_role(repo, project_id, operator.id, "editor")
    except (service.AccessDenied, service.ProjectNotFound) as e:
        raise _guard(e)

    raw = await file.read()
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except Exception:
        raise HTTPException(400, "Could not read that file as an image.")

    try:
        record = service.extract_photo(
            repo, extractor, project_id, short_number, image,
            filename=file.filename,
        )
    except service.ProjectNotFound:
        raise HTTPException(404, f"No project {project_id!r}.")
    except VisionExtractorError as e:
        # The model answered with something unreadable. A 502 rather than a
        # 500: the failure is upstream, and retrying may well succeed.
        raise HTTPException(502, f"Vision model returned an unusable response: {e}")

    return {
        "photo_id": record.photo_id,
        "extraction_id": record.id,
        "version": record.version,
        "photo_type": record.photo_type,
        "finding_count": len(record.findings.get("findings") or []),
        "warnings": record.findings.get("warnings") or [],
    }


@app.post("/projects/{project_id}/reconcile")
def reconcile(
    project_id: str,
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    operator: Operator = Depends(current_operator),
):
    """Bring the database into agreement with Drive for one project.

    Cheap enough to call often: the first run on a project walks it, every run
    after that reads only what changed (ADR-0007). Discovers work; does not do
    it — extraction and generation are separate calls, so a reconcile can run
    on a schedule without committing to spend.
    """
    try:
        service.require_role(repo, project_id, operator.id, "editor")
    except (service.AccessDenied, service.ProjectNotFound) as e:
        raise _guard(e)

    result = reconcile_project(repo, drive, project_id)

    if result.error:
        # A folder never shared with the service account lands here. 502
        # rather than 500: the failure is on the far side of an integration,
        # and it is actionable — someone needs to share a folder.
        raise HTTPException(502, {"error": result.error})

    return {
        "full_sync": result.full_sync,
        "joints_discovered": result.joints_discovered,
        "photos_discovered": result.photos_discovered,
        "photos_replaced": result.photos_replaced,
        "photos_removed": result.photos_removed,
        "surfaced": len(result.surfaced),
        # The queue is a question about state, not about this run — a photo
        # missed by an earlier pass appears here even though nothing about it
        # changed just now.
        "pending_extraction": len(repo.pending_extraction(project_id)),
    }


@app.post("/projects/{project_id}/joints/{short_number}/sheets")
def generate_sheets(
    project_id: str,
    short_number: str,
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    operator: Operator = Depends(current_operator),
):
    """Build this joint's spreadsheets from the findings currently on record.

    Returns them as a zip. Partial success is normal and is not an error: one
    sheet failing never prevents the others (ADR-0003), so a response can carry
    files and problems at once. The problems travel in a header rather than the
    body because the body is the archive.
    """
    try:
        service.require_role(repo, project_id, operator.id, "editor")
        result = service.generate_sheets(repo, project_id, short_number,
                                         operator_id=operator.id, drive=drive)
    except (service.AccessDenied, service.ProjectNotFound) as e:
        raise _guard(e)

    if not result.written:
        # Nothing produced at all — that is a request that could not be
        # fulfilled, and the reasons are the whole response.
        raise HTTPException(422, {"errors": result.errors})

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for sheet in result.written:
            z.writestr(sheet.filename, sheet.content)
    buf.seek(0)

    headers = {
        "Content-Disposition": f'attachment; filename="{short_number}_sheets.zip"',
        # Hashes of what is in the archive, so a caller can record exactly what
        # it received without opening it (ADR-0011).
        "X-Sheet-Hashes": ",".join(
            f"{s.sheet_type}={s.content_hash}" for s in result.written
        ),
    }
    filed = [s for s in result.written if s.drive_file_id]
    if filed:
        headers["X-Sheet-Drive-Ids"] = ",".join(
            f"{s.sheet_type}={s.drive_file_id}" for s in filed
        )
    if result.errors:
        headers["X-Generation-Errors"] = " | ".join(result.errors)

    return StreamingResponse(buf, media_type="application/zip", headers=headers)


# ---------------------------------------------------------------------------
# Operator-facing endpoints
# ---------------------------------------------------------------------------

@app.get("/me")
def me(operator: Operator = Depends(current_operator)):
    return {"id": operator.id, "email": operator.email,
            "name": operator.display_name}


@app.get("/projects/{project_id}/queue")
def review_queue(
    project_id: str,
    repo: Repository = Depends(get_repository),
    operator: Operator = Depends(current_operator),
):
    """Every joint and where it has got to.

    Derived on read rather than stored: a status column would be a second
    source of truth, and this system has several writers including one that
    runs unattended.
    """
    try:
        return {"joints": service.review_queue(repo, project_id, operator.id)}
    except (service.AccessDenied, service.ProjectNotFound) as e:
        raise _guard(e)


@app.post("/projects/{project_id}/joints/{short_number}/claim")
def claim(
    project_id: str,
    short_number: str,
    repo: Repository = Depends(get_repository),
    operator: Operator = Depends(current_operator),
):
    """Advisory: says who is working this joint, does not stop anyone else.

    A refused claim is a 200 with ``granted: false`` rather than a conflict —
    the request succeeded, and the answer is that somebody else got there
    first. That is information, not an error.
    """
    try:
        result = service.claim_joint(repo, project_id, short_number, operator.id)
    except (service.AccessDenied, service.ProjectNotFound) as e:
        raise _guard(e)

    claim = result["claim"]
    return {
        "granted": result["granted"],
        "held_by": claim["operator_id"],
        "expires_at": claim["expires_at"].isoformat(),
    }


@app.delete("/projects/{project_id}/joints/{short_number}/claim")
def release(
    project_id: str,
    short_number: str,
    repo: Repository = Depends(get_repository),
    operator: Operator = Depends(current_operator),
):
    try:
        released = service.release_joint(repo, project_id, short_number, operator.id)
    except (service.AccessDenied, service.ProjectNotFound) as e:
        raise _guard(e)
    return {"released": released}


@app.put("/projects/{project_id}/joints/{short_number}/findings/{photo_type}")
def save_findings(
    project_id: str,
    short_number: str,
    photo_type: str,
    findings: dict = Body(...),
    repo: Repository = Depends(get_repository),
    operator: Operator = Depends(current_operator),
):
    """Record an operator's corrections.

    PUT, but it never overwrites: a new version is appended and the previous
    one — including whatever the vision model originally said — stays exactly
    as it was (ADR-0008).
    """
    try:
        revised = service.save_findings(
            repo, project_id, short_number, photo_type.upper(),
            findings, operator.id,
        )
    except (service.AccessDenied, service.ProjectNotFound) as e:
        raise _guard(e)
    except ValueError as e:
        raise HTTPException(422, str(e))

    return {
        "extraction_id": revised.id,
        "version": revised.version,
        "source": revised.source,
        "edited_by": revised.operator_id,
    }


@app.get("/projects/{project_id}/joints/{short_number}/history")
def joint_history(
    project_id: str,
    short_number: str,
    repo: Repository = Depends(get_repository),
    operator: Operator = Depends(current_operator),
):
    """How this joint's inspection record came to look the way it does.

    A read, not a reconstruction: findings are versioned rather than
    overwritten, so this reports what happened instead of inferring it
    (ADR-0008).
    """
    try:
        return service.joint_history(repo, project_id, short_number, operator.id)
    except (service.AccessDenied, service.ProjectNotFound) as e:
        raise _guard(e)


# ---------------------------------------------------------------------------
# The gate and Merit (ADR-0009, ADR-0012)
# ---------------------------------------------------------------------------

def get_merit():
    """The Merit seam. Overridden in tests with a fake.

    The system's own Merit account, read from the environment here and held
    nowhere else — operators never see or supply it.
    """
    from .merit import LiveMerit, MeritUnavailable
    try:
        return LiveMerit.from_env()
    except MeritUnavailable:
        raise HTTPException(503, "Merit is not configured.")


@app.put("/projects/{project_id}/merit-site")
def set_merit_site(
    project_id: str,
    site_id: str = Body(..., embed=True),
    repo: Repository = Depends(get_repository),
    operator: Operator = Depends(current_operator),
):
    try:
        upload.set_merit_site(repo, project_id, site_id, operator.id)
    except (service.AccessDenied, service.ProjectNotFound) as e:
        raise _guard(e)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"merit_site_id": site_id.strip()}


@app.put("/projects/{project_id}/serials")
def set_serials(
    project_id: str,
    serials: dict = Body(...),
    repo: Repository = Depends(get_repository),
    operator: Operator = Depends(current_operator),
):
    """Import the joint dictionary: ``{short number: serial number}``."""
    try:
        count = upload.set_serials(repo, project_id, serials, operator.id)
    except (service.AccessDenied, service.ProjectNotFound) as e:
        raise _guard(e)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"imported": count}


@app.post("/projects/{project_id}/joints/{short_number}/approve")
def approve(
    project_id: str,
    short_number: str,
    reviewed: dict = Body(...),
    repo: Repository = Depends(get_repository),
    operator: Operator = Depends(current_operator),
):
    """Accept a joint's sheets exactly as reviewed.

    The body maps each sheet type to the content hash the operator was
    looking at. 409 if any has changed since — the operator reviews again.
    """
    try:
        count = upload.approve_joint(repo, project_id, short_number,
                                     operator.id, reviewed)
    except (service.AccessDenied, service.ProjectNotFound) as e:
        raise _guard(e)
    except upload.ApprovalRefused as e:
        raise HTTPException(409, str(e))
    return {"approved": count}


@app.post("/projects/{project_id}/joints/{short_number}/merit-upload")
def upload_to_merit(
    project_id: str,
    short_number: str,
    force: bool = False,
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    operator: Operator = Depends(current_operator),
    merit=Depends(get_merit),
):
    """Send an approved joint to Merit now, rather than on the next pass.

    409 when the joint is not ready and nothing was sent. 502 when Merit was
    written to and the upload did not complete; the response names any
    inspection left behind, which the joint's history also records.
    """
    from lib.merit.client import MeritAPIError

    from .merit import MeritUnavailable

    try:
        record = upload.upload_joint(repo, drive, merit, project_id,
                                     short_number, operator_id=operator.id,
                                     force=force)
    except (service.AccessDenied, service.ProjectNotFound) as e:
        raise _guard(e)
    except upload.UploadRefused as e:
        raise HTTPException(409, str(e))
    except upload.UploadFailed as e:
        raise HTTPException(502, {"error": str(e), "upload_id": e.upload_id,
                                  "inspection_id": e.inspection_id})
    except (MeritAPIError, MeritUnavailable) as e:
        # Before anything was recorded: the riser lookup could not be made.
        raise HTTPException(503, f"Merit is unavailable: {e}")

    return {"upload_id": record.id, "status": record.status,
            "inspection_id": record.inspection_id,
            "riser_id": record.riser_id, "sheets": record.sheets}
