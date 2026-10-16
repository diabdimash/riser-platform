"""The seam to the database.

Same shape as the vision-model seam in ``lib/vision.py`` and for the same
reason: the service layer should be exercisable without the real thing behind
it. There, the real adapter talks to the vision API and a fake returns canned text.
Here, the real adapter talks to Postgres and a fake keeps rows in dictionaries.

What lives behind this interface is *persistence only*. Decisions — which
sheets a joint should produce, whether findings are complete, what counts as a
change — belong in the domain layer, not here. A repository method that starts
making judgements is a sign the judgement is in the wrong place.

The records below are deliberately plain: they carry what the service needs to
make decisions, not every column in the schema. A row's full shape is the
schema's business.
"""

from __future__ import annotations

import copy
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Optional, Protocol


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Project:
    id: str
    name: str
    riser_model: str
    autonomy: str = "assisted"

    # Where the project's joint folders live, and where generated
    # spreadsheets are filed. The second is resolved on first use — a
    # subfolder of the first, so access is inherited rather than granted
    # separately (see the schema).
    drive_folder_id: Optional[str] = None
    output_drive_folder_id: Optional[str] = None

    # The Merit site this project's joints are uploaded to. Nothing is
    # uploaded until it is set.
    merit_site_id: Optional[str] = None


@dataclass(frozen=True)
class Joint:
    id: str
    project_id: str
    short_number: str
    serial_number: Optional[str] = None


@dataclass(frozen=True)
class Photo:
    id: str
    joint_id: str
    filename: Optional[str] = None
    drive_file_id: Optional[str] = None
    type: Optional[str] = None
    # Drive's content marker when last seen; what cached images are keyed on.
    drive_version: Optional[str] = None


@dataclass(frozen=True)
class ExtractionRecord:
    """One version of a photo's findings.

    ``source`` is 'vision_model' or 'operator'. Versions are assigned by the
    database, so this carries whatever came back rather than what was asked
    for.
    """
    id: str
    photo_id: str
    version: int
    source: str
    findings: dict
    photo_type: Optional[str] = None
    raw_response: Optional[str] = None
    operator_id: Optional[str] = None
    vision_model: Optional[str] = None
    created_at: Optional[datetime] = None
    # The Drive content this was read from (vision_model rows only).
    drive_version: Optional[str] = None


@dataclass(frozen=True)
class SheetRecord:
    id: str
    joint_id: str
    type: str
    content_hash: str
    built_from: list = field(default_factory=list)
    generated_by: str = "system"
    drive_file_id: Optional[str] = None
    # Approval is recorded on the sheet, not inferred from anything else. A
    # null approver on an approved sheet means the system approved it
    # (Autonomous, no warnings); an unapproved sheet has no approved_at.
    approved_at: Optional[datetime] = None
    approved_by: Optional[str] = None


@dataclass(frozen=True)
class MeritUpload:
    """One attempt to send a joint to Merit.

    Written *before* anything is sent, and moved on as the attempt proceeds:

      pending    recorded; Merit may or may not have been written to yet
      saved      Merit accepted the inspection
      failed     Merit refused or could not be reached; ``inspection_id``,
                 if set, names a blank inspection left behind in Merit
      abandoned  an operator overrode a pending attempt whose outcome was
                 never learned (a crash mid-upload)

    The record exists before the send so that a crash cannot leave Merit
    holding an inspection this system has no memory of making.
    """
    id: str
    joint_id: str
    status: str
    riser_id: str
    sheets: list
    inspection_id: Optional[str] = None
    payload: Optional[dict] = None
    error: Optional[str] = None
    uploaded_by: Optional[str] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


@dataclass(frozen=True)
class JointOverview:
    """One row of a project's dashboard: everything about a joint at a glance.

    Read in one query for the whole project. The dashboard refreshes every
    thirty seconds and a project can hold hundreds of joints; assembling this
    from per-joint reads would be thousands of round trips per refresh.
    """
    joint_id: str
    short_number: str
    serial_number: Optional[str]
    photos: int                 # photos on record, not removed
    photos_read: int            # of those, read at their current content
    photo_types: tuple          # types with findings, sorted
    edited: bool                # an operator has corrected something
    finding_count: int
    warning_count: int          # top-level and per-finding, as the gate counts
    max_condition: Optional[int]
    sheet_types: tuple          # current sheet types, sorted
    all_approved: bool          # every current sheet approved
    merit_status: Optional[str] # latest upload attempt, if any
    claimed_by: Optional[str]
    claimed_by_email: Optional[str] = None


class UploadInProgress(Exception):
    """Another upload of this joint is pending. Raised by the repository,
    which is the only place that can see it atomically."""


class Repository(Protocol):
    """Everything the service layer needs to persist or read back."""

    def transaction(self):
        """Group writes so they land together or not at all.

        This exists for the audit trail. ADR-0008 makes it the one thing in
        the database that cannot be rebuilt from Drive — so a change that
        happens without its audit entry is unrecoverable, and a crash between
        the two writes is enough to cause that. Inside a transaction the pair
        either both commit or both roll back.

        Re-entrant: a nested call joins the transaction already in progress
        rather than starting a second one, so a service function can be called
        from another without either having to know.
        """
        ...

    # -- projects and joints ------------------------------------------------

    def get_project(self, project_id: str) -> Optional[Project]:
        ...

    def get_or_create_joint(self, project_id: str, short_number: str) -> Joint:
        """Joints appear when their first photo does, so this is upsert-shaped.

        A joint may also be created ahead of time by loading a project's joint
        dictionary — in which case this finds the existing row and leaves its
        serial number alone.
        """
        ...

    def project_access(self, project_id: str, operator_id: str):
        """``(project, role)`` in one read; ``None`` if no such project.

        ``role`` is None when the operator is not a member. Every guarded
        request asks this first, so it is one round trip, not two.
        """
        ...

    def member_role(self, project_id: str, operator_id: str) -> Optional[str]:
        """This operator's role in this project, or None if not a member.

        The backend connects as the service role and therefore bypasses
        row-level security, so this is the only thing standing between one
        customer's inspection records and another's. See app/auth.py.
        """
        ...

    def add_member(self, project_id: str, operator_id: str, role: str) -> None:
        """Make the operator a member with this role, or change their role.

        The role is required: there is no safe default to fall back on, and
        a membership created without a decision about it is the kind of
        access nobody remembers granting.
        """
        ...

    def is_system_admin(self, operator_id: str) -> bool:
        ...

    def add_system_admin(self, operator_id: str) -> None:
        ...

    def projects_for(self, operator_id: str) -> list:
        """``[(Project, role)]`` — every active project this operator is in."""
        ...

    def joint_overview(self, project_id: str) -> list:
        """A :class:`JointOverview` per joint, ordered by short number."""
        ...

    def create_project(self, name: str, riser_model: str,
                       autonomy: str = "assisted",
                       drive_folder_id: Optional[str] = None,
                       output_drive_folder_id: Optional[str] = None,
                       merit_site_id: Optional[str] = None) -> Project:
        ...

    def emails_for(self, operator_ids: list) -> dict:
        """``{operator_id: email}`` for showing people by name, not id."""
        ...

    def operator_id_for_email(self, email: str) -> Optional[str]:
        """The Supabase auth user with this email, if there is one.

        Operators are created by Supabase Auth, not by this system; this is
        how an administrator names one without knowing their id.
        """
        ...

    def list_joints(self, project_id: str) -> list:
        """Every joint in the project, for the review queue."""
        ...

    def find_joint(self, project_id: str, short_number: str) -> Optional[Joint]:
        """The joint, if it exists. Never creates one.

        Reads must not create: a page asked about a joint that does not exist
        answers "not found" rather than leaving an empty joint behind.
        """
        ...

    def get_joint(self, joint_id: str) -> Optional[Joint]:
        ...

    def photos_for(self, joint_id: str) -> list:
        """The joint's photos still in Drive, oldest first."""
        ...

    # -- claims -------------------------------------------------------------

    def get_claim(self, joint_id: str):
        """The live claim on a joint, or None. Expired claims read as None."""
        ...

    def set_claim(self, joint_id: str, operator_id: str, hours: int = 8):
        """Claim a joint for an operator, replacing any expired claim.

        Returns the claim now in force — which may belong to somebody else, in
        which case the caller did not get it. Advisory, not a lock: two people
        working one joint is out of scope, and refusing outright would imply a
        conflict story this system does not have.
        """
        ...

    def release_claim(self, joint_id: str, operator_id: str) -> bool:
        """Give up a claim. False if it was not this operator's to release."""
        ...

    # -- photos and findings ------------------------------------------------

    def add_photo(
        self,
        joint_id: str,
        filename: Optional[str] = None,
        drive_file_id: Optional[str] = None,
    ) -> Photo:
        ...

    def add_extraction(
        self,
        photo_id: str,
        source: str,
        findings: dict,
        photo_type: Optional[str] = None,
        raw_response: Optional[str] = None,
        operator_id: Optional[str] = None,
        vision_model: Optional[str] = None,
        drive_version: Optional[str] = None,
    ) -> ExtractionRecord:
        """Append a version. Never updates an existing one — see ADR-0008.

        ``drive_version`` is the content marker of the file that was read, and
        is what takes a replaced photo back into the work queue.
        """
        ...

    # -- reconcile ----------------------------------------------------------

    def get_photo_by_drive_id(self, drive_file_id: str) -> Optional[Photo]:
        """The photo a Drive file corresponds to, if we have seen it.

        This is the lookup that makes the identity decision pay: a renamed
        file still finds its row, because the id did not change.
        """
        ...

    def set_photo_drive_state(
        self,
        photo_id: str,
        drive_version: Optional[str] = None,
        filename: Optional[str] = None,
        removed: bool = False,
    ) -> None:
        """Record what Drive now says about a photo we already know."""
        ...

    def set_project_sync(
        self,
        project_id: str,
        drive_change_token: Optional[str],
        error: Optional[str] = None,
    ) -> None:
        ...

    def list_active_projects(self) -> list:
        """Every project not archived. What the unattended pass iterates."""
        ...

    def audit_for_project(self, project_id: str) -> list:
        """The project's whole trail, oldest first. Feeds the off-site copy."""
        ...

    def get_project_sync(self, project_id: str) -> Optional[str]:
        """The Drive change token stored by the last reconcile, or None.

        None means the project has never been reconciled, which is what sends
        a pass down the full-walk path. Reading this through anything but the
        protocol is how a pass ends up walking every project every night.
        """
        ...

    def get_photo(self, photo_id: str) -> Optional[Photo]:
        ...

    def get_photo_drive_version(self, photo_id: str) -> Optional[str]:
        """The content checksum recorded for a photo when last seen in Drive.

        Comparing against this is what tells a replaced photo from an untouched
        one. If it reads as None for a photo that has one, every photo looks
        replaced and the vision model is paid to re-read all of them.
        """
        ...

    def approve_sheets(self, sheet_ids: list, approver_id: Optional[str] = None) -> int:
        """Mark exactly these sheets approved. Returns how many changed.

        By id, not "the joint's current sheets": the unattended pass can
        regenerate a joint while an operator is looking at it, and approving
        whatever is newest at that moment would approve sheets nobody saw.

        ``approver_id`` None means the system approved them unattended, which
        only happens in an Autonomous project for a joint with no warnings
        (ADR-0009). That distinction is recorded, not inferred.
        """
        ...

    # -- Merit --------------------------------------------------------------

    def set_project_merit_site(self, project_id: str, site_id: str) -> None:
        ...

    def set_joint_serial(self, joint_id: str, serial_number: str) -> None:
        """The manufacturer's serial — what Merit matches the joint on."""
        ...

    def merit_uploads_for(self, joint_id: str) -> list:
        """Every upload attempt for the joint, oldest first."""
        ...

    def start_merit_upload(self, joint_id: str, riser_id: str, sheets: list,
                           uploaded_by: Optional[str] = None) -> MeritUpload:
        """Record an attempt as pending, before anything is sent.

        Raises :class:`UploadInProgress` if one is already pending for the
        joint. Postgres enforces that with a partial unique index, so two
        operators pressing upload at once cannot both get through.
        """
        ...

    def set_merit_inspection(self, upload_id: str, inspection_id: str) -> None:
        """The id Merit assigned, recorded the moment it is known."""
        ...

    def finish_merit_upload(self, upload_id: str, status: str,
                            payload: Optional[dict] = None,
                            error: Optional[str] = None) -> None:
        """Move a pending attempt to saved, failed or abandoned."""
        ...

    def set_project_output_folder(self, project_id: str, folder_id: str) -> None:
        """Remember the output subfolder once it has been resolved.

        Stored rather than looked up each time so a rename cannot split
        output across two folders, and so the id survives the name.
        """
        ...

    def pending_extraction(self, project_id: str) -> list:
        """Photo ids in this project with no reading of their current content.

        The work queue, and deliberately a question about *state* rather than
        about recent events. A queue accumulated from reconcile results would
        lose any photo whose discovery pass crashed, or whose extraction failed
        after being dequeued — and nothing would ever mention it again, because
        an unchanged file produces no further change events.

        Asking what lacks findings has no such gap: a photo stays in the answer
        until it actually has some.

        "Current content" is the other half. A photo replaced on Drive keeps
        its id, so "has it ever been read" would answer yes forever and the
        old findings would stand. A photo is owed a reading until the vision
        model has read the Drive version it has now. An operator's edit does
        not count — it revises a reading, it is not one.
        """
        ...

    def latest_extractions(self, joint_id: str) -> dict:
        """``{photo_type: ExtractionRecord}`` — the current findings per angle.

        Only the highest version of each photo, and only photos whose type is
        known. A joint with two BOX photos keeps the most recently extracted
        one, which matches what the old application did.
        """
        ...

    # -- output -------------------------------------------------------------

    def add_sheet(
        self,
        joint_id: str,
        sheet_type: str,
        content_hash: str,
        built_from: list,
        generated_by: str = "system",
        generator_id: Optional[str] = None,
        drive_file_id: Optional[str] = None,
    ) -> SheetRecord:
        """Record a spreadsheet that was produced.

        ``drive_file_id`` is where it was filed, and is written only after the
        upload succeeds — a row claiming a file that does not exist is worse
        than a file nothing points at, because the audit trail repeats the
        claim (ADR-0011).
        """
        ...

    # -- reading the trail back ---------------------------------------------

    def extraction_history(self, joint_id: str) -> list:
        """Every version of every photo's findings, oldest first.

        The answer to "what did the model originally say, and who changed it"
        — not a summary of it. Nothing here is ever rewritten, so this is a
        complete account rather than a best effort.
        """
        ...

    def sheets_for(self, joint_id: str) -> list:
        ...

    def audit_for(self, joint_id: str) -> list:
        ...

    def add_audit(
        self,
        event: str,
        actor: str,
        project_id: Optional[str] = None,
        joint_id: Optional[str] = None,
        operator_id: Optional[str] = None,
        detail: Optional[dict] = None,
    ) -> None:
        """Record something that happened. Append-only; never fails silently
        in a way that loses the entry — see ADR-0008."""
        ...


# ---------------------------------------------------------------------------
# In-memory implementation
# ---------------------------------------------------------------------------

class InMemoryRepository:
    """Keeps everything in dictionaries. Used by the tests.

    Mirrors the behaviour the schema enforces — version numbering per photo,
    append-only extractions and audit entries — so a test that passes here is
    testing the same rules Postgres would apply. Where the two could drift,
    the schema is right and this is wrong.
    """

    def __init__(self):
        self.projects: dict = {}
        self.joints: dict = {}
        self.photos: dict = {}
        self.photo_versions: dict = {}   # photo_id -> drive_version
        self.removed_photos: set = set()
        self.extractions: list = []
        self.sheets: list = []
        self.audit: list = []
        self.sync: dict = {}             # project_id -> change token + status
        self.members: dict = {}          # (project_id, operator_id) -> role
        self.system_admins: set = set()
        self.claims: dict = {}           # joint_id -> claim
        self.merit_uploads: list = []
        self.operators: dict = {}        # email -> auth user id (test setup)
        self._in_transaction = False
        self._n = 0

    @contextmanager
    def transaction(self):
        """Snapshot everything, and restore it if the block raises.

        Deep copies rather than references: the point is to behave the way
        Postgres does, and a fake that says a rollback happened while leaving
        the change in place would let a test pass against behaviour production
        does not have. That has happened here before.
        """
        if self._in_transaction:
            yield                       # nested — the outer one owns the undo
            return

        snapshot = {
            name: copy.deepcopy(getattr(self, name))
            for name in ("projects", "joints", "photos", "photo_versions",
                         "removed_photos", "extractions", "sheets", "audit",
                         "sync", "members", "claims", "merit_uploads",
                         "system_admins")
        }
        counter = self._n
        self._in_transaction = True
        try:
            yield
        except Exception:
            for name, value in snapshot.items():
                setattr(self, name, value)
            self._n = counter
            raise
        finally:
            self._in_transaction = False

    def _id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}-{self._n}"

    def create_project(self, name: str, riser_model: str,
                       autonomy: str = "assisted",
                       drive_folder_id=None,
                       output_drive_folder_id=None,
                       merit_site_id=None) -> Project:
        p = Project(self._id("proj"), name, riser_model, autonomy,
                    drive_folder_id, output_drive_folder_id, merit_site_id)
        self.projects[p.id] = p
        return p

    # -- Repository ---------------------------------------------------------

    def get_project(self, project_id):
        return self.projects.get(project_id)

    def get_or_create_joint(self, project_id, short_number):
        for j in self.joints.values():
            if j.project_id == project_id and j.short_number == short_number:
                return j
        j = Joint(self._id("joint"), project_id, short_number)
        self.joints[j.id] = j
        return j

    _ROLES = ("viewer", "editor", "reviewer", "admin")

    def member_role(self, project_id, operator_id):
        return self.members.get((project_id, operator_id))

    def project_access(self, project_id, operator_id):
        project = self.projects.get(project_id)
        if project is None:
            return None
        return project, self.members.get((project_id, operator_id))

    def add_member(self, project_id, operator_id, role):
        if role not in self._ROLES:
            raise ValueError(f"invalid input value for enum project_role: {role!r}")
        self.members[(project_id, operator_id)] = role

    def is_system_admin(self, operator_id):
        return operator_id in self.system_admins

    def add_system_admin(self, operator_id):
        self.system_admins.add(operator_id)

    def projects_for(self, operator_id):
        out = [(self.projects[pid], role)
               for (pid, op), role in self.members.items()
               if op == operator_id and pid in self.projects]
        return sorted(out, key=lambda pr: pr[0].name)

    def joint_overview(self, project_id):
        emails = {op: email for email, op in self.operators.items()}
        read = {(e.photo_id, e.drive_version) for e in self.extractions
                if e.source == "vision_model"}
        rows = []
        for joint in sorted(self.list_joints(project_id),
                            key=lambda j: j.short_number):
            photos = [p for p in self.photos.values()
                      if p.joint_id == joint.id and p.id not in self.removed_photos]
            latest = self.latest_extractions(joint.id)
            conditions = [f.get("condition")
                          for rec in latest.values()
                          for f in (rec.findings.get("findings") or [])
                          if isinstance(f.get("condition"), int)]
            warnings = sum(
                len(rec.findings.get("warnings") or [])
                + sum(len(f.get("warnings") or [])
                      for f in (rec.findings.get("findings") or []))
                for rec in latest.values())
            current = {}
            for sheet in self.sheets:
                if sheet.joint_id == joint.id:
                    current[sheet.type] = sheet
            uploads = [u for u in self.merit_uploads if u.joint_id == joint.id]
            claim = self.get_claim(joint.id)
            rows.append(JointOverview(
                joint_id=joint.id,
                short_number=joint.short_number,
                serial_number=joint.serial_number,
                photos=len(photos),
                photos_read=sum(1 for p in photos
                                if (p.id, self.photo_versions.get(p.id)) in read),
                photo_types=tuple(sorted(latest)),
                edited=any(r.source == "operator" for r in latest.values()),
                finding_count=sum(len(r.findings.get("findings") or [])
                                  for r in latest.values()),
                warning_count=warnings,
                max_condition=max(conditions) if conditions else None,
                sheet_types=tuple(sorted(current)),
                all_approved=bool(current) and all(
                    s.approved_at is not None for s in current.values()),
                merit_status=uploads[-1].status if uploads else None,
                claimed_by=claim["operator_id"] if claim else None,
                claimed_by_email=emails.get(claim["operator_id"]) if claim else None,
            ))
        return rows

    def operator_id_for_email(self, email):
        return self.operators.get((email or "").strip().lower())

    def emails_for(self, operator_ids):
        wanted = set(operator_ids)
        return {op: email for email, op in self.operators.items() if op in wanted}

    def list_joints(self, project_id):
        return [j for j in self.joints.values() if j.project_id == project_id]

    def find_joint(self, project_id, short_number):
        for j in self.joints.values():
            if j.project_id == project_id and j.short_number == short_number:
                return j
        return None

    def get_joint(self, joint_id):
        return self.joints.get(joint_id)

    def photos_for(self, joint_id):
        return [replace(p, drive_version=self.photo_versions.get(p.id))
                for p in self.photos.values()
                if p.joint_id == joint_id and p.id not in self.removed_photos]

    # -- claims -------------------------------------------------------------

    def get_claim(self, joint_id):
        claim = self.claims.get(joint_id)
        if claim is None:
            return None
        if claim["expires_at"] <= datetime.now(timezone.utc):
            return None            # expired claims are not claims
        return claim

    def set_claim(self, joint_id, operator_id, hours=8):
        live = self.get_claim(joint_id)
        if live is not None and live["operator_id"] != operator_id:
            return live            # somebody else holds it
        claim = {
            "joint_id": joint_id,
            "operator_id": operator_id,
            "claimed_at": datetime.now(timezone.utc),
            "expires_at": datetime.now(timezone.utc) + timedelta(hours=hours),
        }
        self.claims[joint_id] = claim
        return claim

    def release_claim(self, joint_id, operator_id):
        live = self.get_claim(joint_id)
        if live is None or live["operator_id"] != operator_id:
            return False
        self.claims.pop(joint_id, None)
        return True

    def add_photo(self, joint_id, filename=None, drive_file_id=None):
        if drive_file_id is not None:
            for existing in self.photos.values():
                if existing.drive_file_id == drive_file_id:
                    return existing          # unique(drive_file_id)
        p = Photo(self._id("photo"), joint_id, filename, drive_file_id)
        self.photos[p.id] = p
        return p

    # Mirrors the photo_type enum in the schema. Without this the fake accepted
    # any string, and a spelling Postgres rejects for every RH photo passed
    # every test.
    _PHOTO_TYPES = frozenset({"BOX", "PIN", "RH BOX", "RH PIN"})

    def add_extraction(self, photo_id, source, findings, photo_type=None,
                       raw_response=None, operator_id=None, vision_model=None,
                       drive_version=None):
        if photo_type is not None and photo_type not in self._PHOTO_TYPES:
            raise ValueError(
                f"invalid input value for enum photo_type: {photo_type!r}")
        prior = [e for e in self.extractions if e.photo_id == photo_id]
        rec = ExtractionRecord(
            id=self._id("ext"),
            photo_id=photo_id,
            version=max((e.version for e in prior), default=0) + 1,
            source=source,
            # Deep-copied on the way in, because Postgres serialises JSONB on
            # write: once a row is stored, a caller mutating the dict it passed
            # cannot reach it. Storing the caller's object by reference would
            # let an edit reach back and rewrite history that is supposed to be
            # append-only — the fake would permit what the database forbids,
            # and tests would pass against behaviour production doesn't have.
            findings=copy.deepcopy(findings),
            photo_type=photo_type,
            raw_response=raw_response,
            operator_id=operator_id,
            vision_model=vision_model,
            created_at=datetime.now(timezone.utc),
            drive_version=drive_version,
        )
        self.extractions.append(rec)
        # The photo's type follows its latest reading, whoever made it: an
        # operator who says "this is the PIN photo" is correcting the record
        # as surely as one who corrects a condition.
        photo = self.photos[photo_id]
        if photo_type:
            self.photos[photo_id] = Photo(
                photo.id, photo.joint_id, photo.filename,
                photo.drive_file_id, photo_type,
            )
        return self._detach(rec)

    def latest_extractions(self, joint_id):
        # Mirrors the SQL: group by the photo's CURRENT type (not the type a
        # reading once had), skip removed photos, newest reading wins. Keying
        # on each reading's own type let a retyped photo appear under both
        # angles here and only one in Postgres.
        types = {p.id: p.type for p in self.photos.values()
                 if p.joint_id == joint_id and p.type
                 and p.id not in self.removed_photos}
        latest: dict = {}
        for order, rec in enumerate(self.extractions):
            ptype = types.get(rec.photo_id)
            if ptype is None:
                continue
            key = (rec.created_at, rec.version, order)
            held = latest.get(ptype)
            if held is None or key > held[0]:
                latest[ptype] = (key, rec)
        return {ptype: replace(self._detach(rec), photo_type=ptype)
                for ptype, (_, rec) in latest.items()}

    @staticmethod
    def _detach(rec: ExtractionRecord) -> ExtractionRecord:
        """Hand back a copy, so mutating what you read can't reach storage.

        The other half of the JSONB behaviour above: a real query deserialises
        into fresh objects, so nothing a caller does to a result touches the
        row it came from.
        """
        return replace(rec, findings=copy.deepcopy(rec.findings))

    # -- reconcile ----------------------------------------------------------

    def get_photo_by_drive_id(self, drive_file_id):
        for p in self.photos.values():
            if p.drive_file_id == drive_file_id:
                return p
        return None

    def set_photo_drive_state(self, photo_id, drive_version=None,
                              filename=None, removed=False):
        p = self.photos[photo_id]
        self.photos[photo_id] = replace(
            p, filename=filename if filename is not None else p.filename
        )
        self.photo_versions[photo_id] = (
            drive_version if drive_version is not None
            else self.photo_versions.get(photo_id)
        )
        if removed:
            self.removed_photos.add(photo_id)

    def list_active_projects(self):
        return list(self.projects.values())

    def audit_for_project(self, project_id):
        return [copy.deepcopy(e) for e in self.audit
                if e.get("project_id") == project_id]

    def get_project_sync(self, project_id):
        return (self.sync.get(project_id) or {}).get("drive_change_token")

    def get_photo(self, photo_id):
        return self.photos.get(photo_id)

    def get_photo_drive_version(self, photo_id):
        return self.photo_versions.get(photo_id)

    def approve_sheets(self, sheet_ids, approver_id=None):
        wanted, changed = set(sheet_ids), 0
        now = datetime.now(timezone.utc)
        for i, sheet in enumerate(self.sheets):
            if sheet.id in wanted and sheet.approved_at is None:
                self.sheets[i] = replace(sheet, approved_at=now,
                                         approved_by=approver_id)
                changed += 1
        return changed

    # -- Merit ----------------------------------------------------------------

    _UPLOAD_STATUSES = frozenset({"pending", "saved", "failed", "abandoned"})

    def set_project_merit_site(self, project_id, site_id):
        p = self.projects[project_id]
        self.projects[project_id] = replace(p, merit_site_id=site_id)

    def set_joint_serial(self, joint_id, serial_number):
        j = self.joints[joint_id]
        self.joints[joint_id] = replace(j, serial_number=serial_number)

    def merit_uploads_for(self, joint_id):
        return [copy.deepcopy(u) for u in self.merit_uploads
                if u.joint_id == joint_id]

    def start_merit_upload(self, joint_id, riser_id, sheets, uploaded_by=None):
        # Mirrors the partial unique index: one pending attempt per joint.
        if any(u.joint_id == joint_id and u.status == "pending"
               for u in self.merit_uploads):
            raise UploadInProgress(joint_id)
        u = MeritUpload(self._id("upload"), joint_id, "pending", riser_id,
                        copy.deepcopy(sheets), uploaded_by=uploaded_by,
                        started_at=datetime.now(timezone.utc))
        self.merit_uploads.append(u)
        return copy.deepcopy(u)

    def _replace_upload(self, upload_id, **changes):
        for i, u in enumerate(self.merit_uploads):
            if u.id == upload_id:
                self.merit_uploads[i] = replace(u, **changes)
                return
        raise KeyError(upload_id)

    def set_merit_inspection(self, upload_id, inspection_id):
        self._replace_upload(upload_id, inspection_id=inspection_id)

    def finish_merit_upload(self, upload_id, status, payload=None, error=None):
        if status not in self._UPLOAD_STATUSES or status == "pending":
            raise ValueError(
                f"invalid input value for enum merit_upload_status: {status!r}")
        self._replace_upload(upload_id, status=status,
                             payload=copy.deepcopy(payload), error=error,
                             finished_at=datetime.now(timezone.utc))

    def set_project_output_folder(self, project_id, folder_id):
        p = self.projects[project_id]
        self.projects[project_id] = replace(p, output_drive_folder_id=folder_id)

    def set_project_sync(self, project_id, drive_change_token, error=None):
        self.sync[project_id] = {
            "drive_change_token": drive_change_token,
            "error": error,
            "at": datetime.now(timezone.utc),
        }

    def pending_extraction(self, project_id):
        joint_ids = {j.id for j in self.joints.values() if j.project_id == project_id}
        read = {(e.photo_id, e.drive_version) for e in self.extractions
                if e.source == "vision_model"}
        return [
            p.id for p in self.photos.values()
            if p.joint_id in joint_ids
            and (p.id, self.photo_versions.get(p.id)) not in read
            and p.id not in self.removed_photos
        ]

    def add_sheet(self, joint_id, sheet_type, content_hash, built_from,
                  generated_by="system", generator_id=None,
                  drive_file_id=None):
        s = SheetRecord(self._id("sheet"), joint_id, sheet_type,
                        content_hash, list(built_from), generated_by,
                        drive_file_id)
        self.sheets.append(s)
        return s

    def extraction_history(self, joint_id):
        photo_ids = {p.id for p in self.photos.values() if p.joint_id == joint_id}
        rows = [e for e in self.extractions if e.photo_id in photo_ids]
        return [self._detach(e) for e in
                sorted(rows, key=lambda e: (e.photo_id, e.version))]

    def sheets_for(self, joint_id):
        return [copy.deepcopy(s) for s in self.sheets if s.joint_id == joint_id]

    def audit_for(self, joint_id):
        return [e for e in self.audit if e.get("joint_id") == joint_id]

    def add_audit(self, event, actor, project_id=None, joint_id=None,
                  operator_id=None, detail=None):
        self.audit.append({
            "event": event,
            "actor": actor,
            "project_id": project_id,
            "joint_id": joint_id,
            "operator_id": operator_id,
            "detail": detail or {},
            "occurred_at": datetime.now(timezone.utc),
        })
