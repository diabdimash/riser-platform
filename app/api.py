"""HTTP layer.

Thin by design: parse the request, call the service, shape the response. Any
logic that appears here is in the wrong place — the service layer is what gets
tested, scheduled, and eventually driven by the reconcile pass, and none of
those go through HTTP.

Dependencies (the repository, the vision extractor) arrive through FastAPI's
override mechanism so tests can substitute fakes without a database or an API
key.

Phase 1 scope: photos are uploaded directly and generated sheets are returned
in the response. There is deliberately no endpoint to fetch a sheet again
later — until Drive is wired up there is nowhere durable for one to live, and
regenerating it would produce different bytes that no longer match the recorded
hash (ADR-0011).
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


@app.post("/projects/{project_id}/joints/{short_number}/sheets")
def generate_sheets(
    project_id: str,
    short_number: str,
    repo: Repository = Depends(get_repository),
):
    """Build this joint's spreadsheets from the findings currently on record.

    Returns them as a zip. Partial success is normal and is not an error: one
    sheet failing never prevents the others (ADR-0003), so a response can carry
    files and problems at once. The problems travel in a header rather than the
    body because the body is the archive.
    """
    try:
        result = service.generate_sheets(repo, project_id, short_number)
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
    if result.errors:
        headers["X-Generation-Errors"] = " | ".join(result.errors)

    return StreamingResponse(buf, media_type="application/zip", headers=headers)
