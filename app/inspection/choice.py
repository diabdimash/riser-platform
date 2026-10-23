"""Two photos read as the same type: a person picks the one that counts.

Both were read, since a photo's type is only known once it has been. Which
one describes the joint is a judgement — a retake, a better angle, a mistake
in the folder — so the system never makes it: the joint is flagged and its
sheets for that type wait. The photo not chosen is set aside, not deleted: it
stays in Drive and on the record, and can be chosen instead later.
"""

from __future__ import annotations

from ..repository import Repository
from .joint import joint_for_editing
from .sheets import rebuild_if_complete


def choose_photo(
    repo: Repository,
    project_id: str,
    short_number: str,
    photo_id: str,
    operator_id: str,
    drive=None,
):
    """Make this photo the one of its type that counts; set the others aside.

    Then the sheets that can be built are, free: the findings are read
    already. Returns the photo chosen.
    """
    record = joint_for_editing(repo, project_id, short_number, operator_id)
    photo = record.photos.get(photo_id)
    if photo is None or not photo.type:
        raise ValueError("That is not one of this joint's photos with a type read.")
    others = [
        p
        for p in record.photos.values()
        if p.type == photo.type and p.id != photo.id and not p.set_aside
    ]
    if not others and not photo.set_aside:
        return photo  # it counts already, and nothing competes with it
    with repo.transaction():
        repo.set_photo_aside(photo.id, False)
        for other in others:
            repo.set_photo_aside(other.id, True)
        repo.add_audit(
            event="photo.chosen",
            actor="operator",
            project_id=project_id,
            joint_id=record.joint.id,
            operator_id=operator_id,
            detail={
                "photo_id": photo.id,
                "filename": photo.filename,
                "photo_type": photo.type,
                "set_aside": [o.filename for o in others],
            },
        )
    rebuild_if_complete(repo, record.joint, operator_id=operator_id, drive=drive)
    return photo
