"""The repository in dictionaries, mirroring what the schema enforces."""

from __future__ import annotations

import copy
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from app.repository import (
    DailyReport,
    ExtractionRecord,
    Joint,
    JointOverview,
    MeritUpload,
    Photo,
    Project,
    ProjectSync,
    SheetRecord,
    UploadInProgress,
)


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
        self.photo_versions: dict = {}  # photo_id -> drive_version
        self.removed_photos: set = set()
        self.extractions: list = []
        self.sheets: list = []
        self.audit: list = []
        self.sync: dict = {}  # project_id -> change token + status
        self.members: dict = {}  # (project_id, operator_id) -> role
        self.configs: dict = {}  # project_id -> ProjectConfig
        self.reports: list = []  # DailyReport, oldest first
        self.vision_spend: list = []  # test mode's vision requests
        self.system_admins: set = set()
        self.claims: dict = {}  # joint_id -> claim
        self.merit_uploads: list = []
        self.operators: dict = {}  # email -> auth user id (test setup)
        self.member_since: dict = {}  # (project_id, operator_id) -> added_at
        self.joint_seen: dict = {}  # (operator_id, joint_id) -> (entry, at)
        self.notice_cleared: dict = {}  # operator_id -> entry
        self.drive_checks: set = set()  # projects a Drive check holds
        # Audit entries are numbered as Postgres numbers them: never reused,
        # even when a transaction that took a number rolls back.
        self._entries = 0
        self.loose_photos: dict = {}  # project_id -> names
        self._in_transaction = False
        self._n = 0
        self._last_now = datetime.min.replace(tzinfo=UTC)

    def _now(self) -> datetime:
        """Now, but never equal to the last one: the Windows clock can tick
        coarsely, and "after" comparisons between two writes in one test
        must not depend on it."""
        now = max(datetime.now(UTC), self._last_now + timedelta(microseconds=1))
        self._last_now = now
        return now

    @contextmanager
    def transaction(self):
        """Snapshot everything, and restore it if the block raises.

        Deep copies rather than references: the point is to behave the way
        Postgres does, and a fake that says a rollback happened while leaving
        the change in place would let a test pass against behaviour production
        does not have. That has happened here before.
        """
        if self._in_transaction:
            yield  # nested — the outer one owns the undo
            return

        snapshot = {
            name: copy.deepcopy(getattr(self, name))
            for name in (
                "projects",
                "joints",
                "photos",
                "photo_versions",
                "removed_photos",
                "extractions",
                "sheets",
                "audit",
                "sync",
                "members",
                "claims",
                "merit_uploads",
                "system_admins",
            )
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

    def create_project(
        self,
        name: str,
        riser_model: str,
        autonomy: str = "assisted",
        drive_folder_id=None,
        output_drive_folder_id=None,
        merit_site_id=None,
    ) -> Project:
        p = Project(
            self._id("proj"),
            name,
            riser_model,
            autonomy,
            drive_folder_id,
            output_drive_folder_id,
            merit_site_id,
        )
        self.projects[p.id] = p
        return p

    # -- Repository ---------------------------------------------------------

    def get_project(self, project_id):
        return self.projects.get(project_id)

    def get_or_create_joint(self, project_id, short_number):
        # A joint taken out of the project has freed its number.
        found = self.find_joint(project_id, short_number)
        if found is not None:
            return found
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
        self.member_since.setdefault((project_id, operator_id), self._now())

    def project_members(self, project_id):
        emails = self.emails_for([op for (pid, op) in self.members if pid == project_id])
        return [
            {"operator_id": op, "email": emails.get(op), "role": role}
            for (pid, op), role in self.members.items()
            if pid == project_id
        ]

    def remove_member(self, project_id, operator_id):
        self.members.pop((project_id, operator_id), None)
        self.member_since.pop((project_id, operator_id), None)

    def project_for_folder(self, drive_folder_id):
        return next(
            (p for p in self.projects.values() if p.drive_folder_id == drive_folder_id), None
        )

    def set_project_completed(self, project_id, completed_at):
        self.projects[project_id] = replace(self.projects[project_id], completed_at=completed_at)

    def set_project_timezone(self, project_id, timezone):
        self.projects[project_id] = replace(self.projects[project_id], report_timezone=timezone)

    def project_latest_extractions(self, project_id):
        return {
            j.id: latest
            for j in self.list_joints(project_id)
            if (latest := self.latest_extractions(j.id))
        }

    def recent_audit(self, project_id, limit, skip=()):
        entries = [
            e for e in self.audit if e.get("project_id") == project_id and e["event"] not in skip
        ]
        return list(reversed(entries))[:limit]

    def latest_entry(self, project_id=None):
        return max(
            (e["id"] for e in self.audit if project_id in (None, e.get("project_id"))),
            default=0,
        )

    def audit_after(self, project_id, after, events, joint_id=None):
        return [
            copy.deepcopy(e)
            for e in self.audit
            if e.get("project_id") == project_id
            and e["id"] > after
            and e["event"] in events
            and joint_id in (None, e.get("joint_id"))
        ]

    def audit_since(self, project_id, since, events=None):
        return [
            e
            for e in self.audit
            if e.get("project_id") == project_id
            and e["occurred_at"] >= since
            and (not events or e["event"] in events)
        ]

    def joint_last_change(self, project_id, skip=()):
        out = {}
        for e in self.audit:
            if e.get("project_id") == project_id and e.get("joint_id") and e["event"] not in skip:
                out[e["joint_id"]] = max(out.get(e["joint_id"], e["occurred_at"]), e["occurred_at"])
        return out

    def add_daily_report(
        self, project_id, report_date, drive_file_id, file_name, content_hash, generated_by=None
    ):
        report = DailyReport(
            self._id("report"),
            project_id,
            report_date,
            drive_file_id,
            file_name,
            content_hash,
            datetime.now(UTC),
            generated_by,
        )
        self.reports.append(report)
        return report

    def log_vision_spend(self, project_id, operator_id, photos, vision_model):
        if photos <= 0:
            raise ValueError("violates check constraint: photos > 0")
        self.vision_spend.append(
            {
                "project_id": project_id,
                "operator_id": operator_id,
                "photos": photos,
                "vision_model": vision_model,
            }
        )

    def daily_reports(self, project_id, limit=60):
        mine = [r for r in self.reports if r.project_id == project_id]
        return list(reversed(mine))[:limit]

    def set_project_autonomy(self, project_id, autonomy):
        if autonomy not in ("assisted", "autonomous"):
            raise ValueError(f"invalid input value for enum autonomy: {autonomy!r}")
        self.projects[project_id] = replace(self.projects[project_id], autonomy=autonomy)

    def get_project_config(self, project_id):
        return self.configs.get(project_id)

    def save_project_config(self, config):
        if config.project_id not in self.projects:
            raise ValueError("violates foreign key constraint: no such project")
        self.configs[config.project_id] = replace(config, serials=dict(config.serials))

    def is_system_admin(self, operator_id):
        return operator_id in self.system_admins

    def add_system_admin(self, operator_id):
        self.system_admins.add(operator_id)

    def projects_for(self, operator_id):
        out = [
            (self.projects[pid], role)
            for (pid, op), role in self.members.items()
            if op == operator_id and pid in self.projects
        ]
        return sorted(out, key=lambda pr: pr[0].name)

    def joint_overview(self, project_id):
        emails = {op: email for email, op in self.operators.items()}
        rows = []
        for joint in sorted(self.list_joints(project_id), key=lambda j: j.short_number):
            photos = [
                p
                for p in self.photos.values()
                if p.joint_id == joint.id and p.id not in self.removed_photos and not p.set_aside
            ]
            typed: dict = {}
            for p in photos:
                if p.type:
                    typed[p.type] = typed.get(p.type, 0) + 1
            read_ids = {e.photo_id for e in self.extractions}
            latest = self.latest_extractions(joint.id)
            conditions = [
                f.get("condition")
                for rec in latest.values()
                for f in (rec.findings.get("findings") or [])
                if isinstance(f.get("condition"), int)
            ]
            warnings = sum(
                len(rec.findings.get("warnings") or [])
                + sum(len(f.get("warnings") or []) for f in (rec.findings.get("findings") or []))
                for rec in latest.values()
            )
            current = {}
            for sheet in self.sheets:
                if sheet.joint_id == joint.id:
                    current[sheet.type] = sheet
            uploads = [u for u in self.merit_uploads if u.joint_id == joint.id]
            claim = self.get_claim(joint.id)
            rows.append(
                JointOverview(
                    joint_id=joint.id,
                    short_number=joint.short_number,
                    serial_number=joint.serial_number,
                    folder_name=joint.drive_folder_name,
                    duplicate_types=tuple(sorted(t for t, n in typed.items() if n > 1)),
                    untyped=sum(1 for p in photos if not p.type and p.id in read_ids),
                    folder_missing=joint.folder_missing,
                    folder_twins=joint.folder_twins,
                    sheets_old_number=any(
                        s.short_number not in (None, joint.short_number) for s in current.values()
                    ),
                    photos=len(photos),
                    photos_read=sum(1 for p in photos if self._read_at_current(p.id)),
                    photos_replaced=sum(
                        1
                        for p in photos
                        if any(e.photo_id == p.id for e in self.extractions)
                        and not self._read_at_current(p.id)
                    ),
                    photo_types=tuple(sorted(latest)),
                    edited=any(r.source == "operator" for r in latest.values()),
                    finding_count=sum(
                        len(r.findings.get("findings") or []) for r in latest.values()
                    ),
                    warning_count=warnings,
                    max_condition=max(conditions) if conditions else None,
                    sheet_types=tuple(sorted(current)),
                    all_approved=bool(current)
                    and all(s.approved_at is not None for s in current.values()),
                    merit_status=uploads[-1].status if uploads else None,
                    claimed_by=claim["operator_id"] if claim else None,
                    claimed_by_email=emails.get(claim["operator_id"]) if claim else None,
                )
            )
        return rows

    def operator_id_for_email(self, email):
        return self.operators.get((email or "").strip().lower())

    def emails_for(self, operator_ids):
        wanted = set(operator_ids)
        return {op: email for email, op in self.operators.items() if op in wanted}

    def list_joints(self, project_id, include_removed=False):
        return [
            j
            for j in self.joints.values()
            if j.project_id == project_id and (include_removed or not j.removed)
        ]

    def find_joint(self, project_id, short_number):
        for j in self.joints.values():
            if j.project_id == project_id and j.short_number == short_number and not j.removed:
                return j
        return None

    def set_joint_folder_missing(self, joint_id, missing):
        self.joints[joint_id] = replace(self.joints[joint_id], folder_missing=missing)

    def set_joint_folder_twins(self, joint_id, twins):
        self.joints[joint_id] = replace(self.joints[joint_id], folder_twins=twins)

    def set_joint_removed(self, joint_id, removed):
        joint = self.joints[joint_id]
        if not removed and self.find_joint(joint.project_id, joint.short_number):
            raise ValueError("duplicate key: (project_id, short_number)")  # unique
        self.joints[joint_id] = replace(joint, removed=removed)

    def set_photo_aside(self, photo_id, aside):
        self.photos[photo_id] = replace(self.photos[photo_id], set_aside=aside)

    def get_joint(self, joint_id):
        return self.joints.get(joint_id)

    def set_joint_folder(self, joint_id, folder_id, folder_name=None):
        self.joints[joint_id] = replace(
            self.joints[joint_id],
            drive_folder_id=folder_id,
            drive_folder_name=folder_name if folder_id else None,
        )

    def joint_renamed_from(self, project_id, short_number):
        for e in reversed(self.audit):
            if (
                e["event"] == "joint.renamed"
                and e.get("project_id") == project_id
                and (e.get("detail") or {}).get("from") == short_number
            ):
                return e.get("joint_id")
        return None

    def rename_joint(self, joint_id, short_number):
        joint = self.joints[joint_id]
        if self.find_joint(joint.project_id, short_number) not in (None, joint):
            raise ValueError("duplicate key: (project_id, short_number)")  # unique
        self.joints[joint_id] = replace(joint, short_number=short_number)

    def photos_for(self, joint_id):
        return [
            replace(p, drive_version=self.photo_versions.get(p.id))
            for p in self.photos.values()
            if p.joint_id == joint_id and p.id not in self.removed_photos
        ]

    # -- claims -------------------------------------------------------------

    def get_claim(self, joint_id):
        claim = self.claims.get(joint_id)
        if claim is None:
            return None
        if claim["expires_at"] <= datetime.now(UTC):
            return None  # expired claims are not claims
        return claim

    def set_claim(self, joint_id, operator_id, hours=8):
        live = self.get_claim(joint_id)
        if live is not None and live["operator_id"] != operator_id:
            return live  # somebody else holds it
        claim = {
            "joint_id": joint_id,
            "operator_id": operator_id,
            "claimed_at": datetime.now(UTC),
            "expires_at": datetime.now(UTC) + timedelta(hours=hours),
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
                    return existing  # unique(drive_file_id)
        p = Photo(self._id("photo"), joint_id, filename, drive_file_id)
        self.photos[p.id] = p
        return p

    # Mirrors the photo_type enum in the schema. Without this the fake accepted
    # any string, and a spelling Postgres rejects for every RH photo passed
    # every test.
    _PHOTO_TYPES = frozenset({"BOX", "PIN", "RH BOX", "RH PIN"})

    def add_extraction(
        self,
        photo_id,
        source,
        findings,
        photo_type=None,
        raw_response=None,
        operator_id=None,
        vision_model=None,
        drive_version=None,
    ):
        if photo_type is not None and photo_type not in self._PHOTO_TYPES:
            raise ValueError(f"invalid input value for enum photo_type: {photo_type!r}")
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
            created_at=datetime.now(UTC),
            drive_version=drive_version,
        )
        self.extractions.append(rec)
        # The photo's type follows its latest reading, whoever made it: an
        # operator who says "this is the PIN photo" is correcting the record
        # as surely as one who corrects a condition.
        photo = self.photos[photo_id]
        if photo_type:
            self.photos[photo_id] = Photo(
                photo.id,
                photo.joint_id,
                photo.filename,
                photo.drive_file_id,
                photo_type,
            )
        return self._detach(rec)

    def latest_extractions(self, joint_id):
        # Mirrors the SQL: group by the photo's CURRENT type (not the type a
        # reading once had), skip removed photos, newest reading wins. Keying
        # on each reading's own type let a retyped photo appear under both
        # photo types here and only one in Postgres.
        types = {
            p.id: p.type
            for p in self.photos.values()
            if p.joint_id == joint_id
            and p.type
            and p.id not in self.removed_photos
            and not p.set_aside
        }
        latest: dict = {}
        for order, rec in enumerate(self.extractions):
            ptype = types.get(rec.photo_id)
            if ptype is None:
                continue
            key = (rec.created_at, rec.version, order)
            held = latest.get(ptype)
            if held is None or key > held[0]:
                latest[ptype] = (key, rec)
        return {
            ptype: replace(self._detach(rec), photo_type=ptype)
            for ptype, (_, rec) in latest.items()
        }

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
                return replace(
                    p,
                    removed=p.id in self.removed_photos,
                    drive_version=self.photo_versions.get(p.id),
                )
        return None

    def place_photo(self, photo_id, joint_id):
        self.photos[photo_id] = replace(self.photos[photo_id], joint_id=joint_id)
        self.removed_photos.discard(photo_id)

    def set_photo_drive_state(self, photo_id, drive_version=None, filename=None, removed=False):
        p = self.photos[photo_id]
        self.photos[photo_id] = replace(
            p, filename=filename if filename is not None else p.filename
        )
        self.photo_versions[photo_id] = (
            drive_version if drive_version is not None else self.photo_versions.get(photo_id)
        )
        if removed:
            self.removed_photos.add(photo_id)

    def list_active_projects(self):
        return [p for p in self.projects.values() if p.completed_at is None]

    def audit_for_project(self, project_id):
        return [copy.deepcopy(e) for e in self.audit if e.get("project_id") == project_id]

    def get_project_sync(self, project_id):
        return (self.sync.get(project_id) or {}).get("drive_change_token")

    def project_sync_status(self, project_id):
        sync = self.sync.get(project_id) or {}
        return ProjectSync(
            sync.get("at"),
            sync.get("error"),
            sync.get("succeeded"),
            tuple(self.loose_photos.get(project_id, ())),
        )

    def set_project_loose_photos(self, project_id, names):
        self.loose_photos[project_id] = list(names)

    def known_drive_ids(self, drive_file_ids):
        known = {p.drive_file_id for p in self.photos.values()}
        return {i for i in drive_file_ids if i in known}

    def get_photo(self, photo_id):
        return self.photos.get(photo_id)

    def get_photo_drive_version(self, photo_id):
        return self.photo_versions.get(photo_id)

    def approve_sheets(self, sheet_ids, approver_id=None):
        wanted, changed = set(sheet_ids), 0
        now = datetime.now(UTC)
        for i, sheet in enumerate(self.sheets):
            if sheet.id in wanted and sheet.approved_at is None:
                self.sheets[i] = replace(sheet, approved_at=now, approved_by=approver_id)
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
        return [copy.deepcopy(u) for u in self.merit_uploads if u.joint_id == joint_id]

    def project_merit_uploads(self, project_id):
        joints = {j.id for j in self.joints.values() if j.project_id == project_id}
        return [replace(u, payload=None) for u in self.merit_uploads if u.joint_id in joints]

    def start_merit_upload(self, joint_id, riser_id, sheets, uploaded_by=None):
        # Mirrors the partial unique index: one pending attempt per joint.
        if any(u.joint_id == joint_id and u.status == "pending" for u in self.merit_uploads):
            raise UploadInProgress(joint_id)
        u = MeritUpload(
            self._id("upload"),
            joint_id,
            "pending",
            riser_id,
            copy.deepcopy(sheets),
            uploaded_by=uploaded_by,
            started_at=datetime.now(UTC),
        )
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
            raise ValueError(f"invalid input value for enum merit_upload_status: {status!r}")
        self._replace_upload(
            upload_id,
            status=status,
            payload=copy.deepcopy(payload),
            error=error,
            finished_at=datetime.now(UTC),
        )

    def set_project_folder(self, project_id, drive_folder_id, output_drive_folder_id):
        if any(
            p.drive_folder_id == drive_folder_id
            for p in self.projects.values()
            if p.id != project_id
        ):
            raise ValueError("duplicate key: drive_folder_id")  # unique in the schema
        self.projects[project_id] = replace(
            self.projects[project_id],
            drive_folder_id=drive_folder_id,
            output_drive_folder_id=output_drive_folder_id,
        )
        sync = self.sync.get(project_id)
        if sync is not None:
            self.sync[project_id] = {**sync, "drive_change_token": None, "error": None}

    def set_project_output_folder(self, project_id, folder_id):
        p = self.projects[project_id]
        self.projects[project_id] = replace(p, output_drive_folder_id=folder_id)

    @contextmanager
    def drive_check_lock(self, project_id, min_age_seconds=0):
        if project_id in self.drive_checks:
            yield False
            return
        self.drive_checks.add(project_id)
        try:
            last = (self.sync.get(project_id) or {}).get("at")
            yield last is None or datetime.now(UTC) - last >= timedelta(seconds=min_age_seconds)
        finally:
            self.drive_checks.discard(project_id)

    def set_project_sync(self, project_id, drive_change_token, error=None):
        now = datetime.now(UTC)
        held = self.sync.get(project_id) or {}
        self.sync[project_id] = {
            "drive_change_token": drive_change_token,
            "error": error,
            "at": now,
            "succeeded": now if error is None else held.get("succeeded"),
        }

    def pending_extraction(self, project_id):
        joint_ids = {
            j.id for j in self.joints.values() if j.project_id == project_id and not j.removed
        }
        return [
            p.id
            for p in self.photos.values()
            if p.joint_id in joint_ids
            and not self._read_at_current(p.id)
            and p.id not in self.removed_photos
            and not p.set_aside
        ]

    def _read_at_current(self, photo_id):
        # Mirrors _READ_AT_CURRENT in the Postgres adapter.
        versions = sorted(
            (e for e in self.extractions if e.photo_id == photo_id), key=lambda e: e.version
        )
        if not versions:
            return False
        described = None
        for e in reversed(versions):
            if e.drive_version is not None or e.source != "operator":
                described = e.drive_version
                break
        return described == self.photo_versions.get(photo_id)

    def add_sheet(
        self,
        joint_id,
        sheet_type,
        content_hash,
        built_from,
        generated_by="system",
        generator_id=None,
        drive_file_id=None,
        short_number=None,
    ):
        s = SheetRecord(
            self._id("sheet"),
            joint_id,
            sheet_type,
            content_hash,
            list(built_from),
            generated_by,
            drive_file_id,
            short_number=short_number,
        )
        self.sheets.append(s)
        return s

    def extraction_history(self, joint_id):
        photo_ids = {p.id for p in self.photos.values() if p.joint_id == joint_id}
        rows = [e for e in self.extractions if e.photo_id in photo_ids]
        return [self._detach(e) for e in sorted(rows, key=lambda e: (e.photo_id, e.version))]

    def sheets_for(self, joint_id):
        return [copy.deepcopy(s) for s in self.sheets if s.joint_id == joint_id]

    # -- what each person has seen ------------------------------------------

    def mark_joint_seen(self, operator_id, joint_id, entry):
        held, _ = self.joint_seen.get((operator_id, joint_id), (0, None))
        self.joint_seen[(operator_id, joint_id)] = (max(held, entry), self._now())

    def mark_all_seen(self, operator_id, entry):
        self.notice_cleared[operator_id] = max(self.notice_cleared.get(operator_id, 0), entry)

    def joint_seen_at(self, operator_id, joint_id):
        return self.joint_seen.get((operator_id, joint_id), (0, None))[1]

    def unseen_changes(self, operator_id, events, project_id=None, joint_id=None, limit=100):
        out = []
        for e in self.audit:
            joint = self.joints.get(e.get("joint_id"))
            project = self.projects.get(e.get("project_id"))
            since = self.member_since.get((e.get("project_id"), operator_id))
            if joint is None or project is None or since is None:
                continue
            if project.completed_at is not None or e["event"] not in events:
                continue
            if project_id is not None and project.id != project_id:
                continue
            if joint_id is not None and joint.id != joint_id:
                continue
            seen, _ = self.joint_seen.get((operator_id, joint.id), (0, None))
            if (
                e["occurred_at"] <= since
                or e["id"] <= seen
                or e["id"] <= self.notice_cleared.get(operator_id, 0)
            ):
                continue
            out.append(
                {
                    **copy.deepcopy(e),
                    "project_name": project.name,
                    "short_number": joint.short_number,
                    "report_timezone": project.report_timezone,
                }
            )
        out.sort(key=lambda e: e["id"], reverse=True)
        return out[:limit]

    def sync_errors_for(self, operator_id):
        rows = []
        for (pid, op), _role in self.members.items():
            project = self.projects.get(pid)
            sync = self.sync.get(pid) or {}
            if op == operator_id and project and project.completed_at is None and sync.get("error"):
                rows.append((pid, project.name, sync["error"], sync.get("at")))
        return sorted(rows, key=lambda r: r[1])

    def audit_for(self, joint_id):
        return [e for e in self.audit if e.get("joint_id") == joint_id]

    def add_audit(
        self, event, actor, project_id=None, joint_id=None, operator_id=None, detail=None
    ):
        self._entries += 1
        self.audit.append(
            {
                "id": self._entries,
                "event": event,
                "actor": actor,
                "project_id": project_id,
                "joint_id": joint_id,
                "operator_id": operator_id,
                "detail": detail or {},
                "occurred_at": self._now(),
            }
        )
