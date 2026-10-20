"""Extraction: reading photos with the vision model.

The photo's type comes from what is painted on the joint, never from the
filename. Each extraction is a new version; nothing earlier is lost.
"""

from __future__ import annotations

from lib.extraction import extract_from_image

from ..access import ProjectNotFound
from ..repository import Repository
from .joint import JointNotFound, joint_for_editing, normalise_photo_type
from .serialization import extraction_to_dict
from .sheets import rebuild_if_complete


def open_upright(content: bytes):
    """A photo's bytes as an image, turned the way the camera held it.

    Phones store orientation as a tag rather than turning the pixels. Every
    path that reads or shows a photo goes through here, so the vision model
    and the operator always see the same photo the same way up.
    """
    import io

    from PIL import Image, ImageOps

    image = ImageOps.exif_transpose(Image.open(io.BytesIO(content)))
    image.load()
    return image


def read_photo(
    repo: Repository,
    drive,
    extractor,
    project_id: str,
    short_number: str,
    photo,
    operator_id: str | None = None,
    rotation: int = 0,
):
    """Read one Drive photo with the vision model and record what it said.

    The one way a photo in Drive is read — by the unattended pass, by
    "Read again", by "Read now" — so they cannot drift apart.

    The Drive version is taken *before* the download, never after: if the
    file is replaced in between, the bytes are newer than the version
    recorded, the next check sees the newer version, and the photo is read
    again. The other order would label old bytes with the new version and
    the stale reading would look current for good.
    """
    if not photo.drive_file_id:
        raise ValueError("This photo is not in Drive.")
    if rotation % 90:
        raise ValueError("Rotation must be a multiple of 90 degrees.")
    version = repo.get_photo_drive_version(photo.id)
    image = open_upright(drive.download(photo.drive_file_id))
    if rotation % 360:
        # The page rotates clockwise; Pillow counts counter-clockwise.
        image = image.rotate(-(rotation % 360), expand=True)
    return extract_photo(
        repo,
        extractor,
        project_id,
        short_number,
        image,
        filename=photo.filename,
        drive_file_id=photo.drive_file_id,
        drive_version=version,
        operator_id=operator_id,
    )


def extract_photo(
    repo: Repository,
    extractor,
    project_id: str,
    short_number: str,
    image,
    filename: str | None = None,
    drive_file_id: str | None = None,
    api_key: str = "",
    drive_version: str | None = None,
    operator_id: str | None = None,
):
    """Run the vision model on one photo and record what it said.

    ``operator_id`` is set when a person asked for the reading (re-reading a
    photo from the review page); unattended readings leave it None.

    Returns the stored :class:`ExtractionRecord`. The photo's type comes from
    the extraction rather than from the filename — the type is painted on the
    joint, and reading it off a filename is how photos end up on the wrong
    sheet.

    A photo whose extraction fails is still recorded, with the failure in the
    audit trail: knowing a photo was seen and could not be read is a different
    state from never having seen it, and the reconcile pass needs to tell them
    apart to avoid retrying forever.
    """
    project = repo.get_project(project_id)
    if project is None:
        raise ProjectNotFound(project_id)

    joint = repo.get_or_create_joint(project_id, short_number)
    photo = repo.add_photo(joint.id, filename=filename, drive_file_id=drive_file_id)

    # Outside the transaction on purpose: this is a slow network call, and
    # holding a database transaction open across it would pin a connection for
    # the length of a vision request.
    extraction = extract_from_image(image, api_key, project.riser_model, extractor=extractor)

    with repo.transaction():
        record = repo.add_extraction(
            photo_id=photo.id,
            source="vision_model",
            findings=extraction_to_dict(extraction),
            photo_type=normalise_photo_type(extraction.photo_type),
            raw_response=extraction.raw_json,
            vision_model=getattr(extractor, "model_id", None),
            drive_version=drive_version,
        )

        repo.add_audit(
            event="photo.extracted",
            actor="operator" if operator_id else "system",
            project_id=project_id,
            joint_id=joint.id,
            operator_id=operator_id,
            detail={
                "photo_id": photo.id,
                "filename": filename,
                "photo_type": record.photo_type,
                "finding_count": len(extraction.findings or []),
                "warnings": len(extraction.warnings or []),
            },
        )
    return record


def reread_photo(
    repo: Repository,
    drive,
    extractor,
    project_id: str,
    short_number: str,
    photo_id: str,
    operator_id: str,
    rotation: int = 0,
):
    """Have the vision model read one photo again, optionally turned first.

    The new reading becomes the current version; everything before it,
    corrections included, stays in the history and can be restored. Sheets
    are rebuilt when the joint has all four types.
    """
    joint = joint_for_editing(repo, project_id, short_number, operator_id).joint
    photo = repo.get_photo(photo_id)
    if photo is None or photo.joint_id != joint.id:
        raise JointNotFound(short_number)
    record = read_photo(
        repo,
        drive,
        extractor,
        project_id,
        short_number,
        photo,
        operator_id=operator_id,
        rotation=rotation,
    )
    return {
        "record": record,
        "generation": rebuild_if_complete(repo, joint, operator_id, drive),
    }


def read_new_photos(
    repo: Repository, drive, extractor, project_id: str, short_number: str, operator_id: str
) -> dict:
    """Read every photo of this joint not yet read at its current content,
    then rebuild the sheets if all four types are read."""
    return _read_joint(repo, drive, extractor, project_id, short_number, operator_id, every=False)


def read_all_photos(
    repo: Repository, drive, extractor, project_id: str, short_number: str, operator_id: str
) -> dict:
    """Read every photo of this joint again, then rebuild the sheets once.

    Each new reading becomes the current version, as Read again does for one
    photo; corrections stay in the history and can be restored.
    """
    return _read_joint(repo, drive, extractor, project_id, short_number, operator_id, every=True)


def _read_joint(repo, drive, extractor, project_id, short_number, operator_id, every: bool):
    joint = joint_for_editing(repo, project_id, short_number, operator_id).joint
    photos = {p.id: p for p in repo.photos_for(joint.id) if p.drive_file_id}
    if every:
        pending = list(photos)
    else:
        pending = [pid for pid in repo.pending_extraction(project_id) if pid in photos]
    read, failed = [], []
    for pid in pending:
        try:
            read.append(
                read_photo(
                    repo,
                    drive,
                    extractor,
                    project_id,
                    short_number,
                    photos[pid],
                    operator_id=operator_id,
                )
            )
        except Exception as e:
            failed.append(f"{photos[pid].filename}: {e}")
    generation = rebuild_if_complete(repo, joint, operator_id, drive) if read else None
    return {"read": read, "failed": failed, "generation": generation}
