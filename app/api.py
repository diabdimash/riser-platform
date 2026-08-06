"""HTTP layer.

Thin by design: parse the request, call the service, shape the response. Any
logic that appears here is in the wrong place — the service layer is what gets
tested, scheduled, and eventually driven by the reconcile pass, and none of
those go through HTTP.

All three dependencies — the repository, the vision extractor, and Drive —
arrive through FastAPI's override mechanism, so the tests exercise real request
handling with no database, no network and no API key.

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

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from PIL import Image

from lib.vision import ApiVisionExtractor, VisionExtractorError

from . import service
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
):
    """Accept one photo, run the vision model on it, and record the findings.

    The joint is created if this is its first photo. The photo's type comes
    from the extraction, not from the filename.
    """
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
):
    """Bring the database into agreement with Drive for one project.

    Cheap enough to call often: the first run on a project walks it, every run
    after that reads only what changed (ADR-0007). Discovers work; does not do
    it — extraction and generation are separate calls, so a reconcile can run
    on a schedule without committing to spend.
    """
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
):
    """Build this joint's spreadsheets from the findings currently on record.

    Returns them as a zip. Partial success is normal and is not an error: one
    sheet failing never prevents the others (ADR-0003), so a response can carry
    files and problems at once. The problems travel in a header rather than the
    body because the body is the archive.
    """
    try:
        result = service.generate_sheets(repo, project_id, short_number,
                                         drive=drive)
    except service.ProjectNotFound:
        raise HTTPException(404, f"No project {project_id!r}.")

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
