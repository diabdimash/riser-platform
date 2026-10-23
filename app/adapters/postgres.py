"""The real repository: plain SQL against Postgres.

No ORM, deliberately. The schema carries behaviour an ORM would hide — version
numbers assigned by a trigger, rules that make update and delete no-ops on the
append-only tables, row-level security. Code that reads as ordinary object
mutation while the database quietly refuses it is worse than code that shows
the statement being run. The SQL here is meant to be read next to
``db/migrations/0001_core.sql``.

This connects as the service role, which bypasses row-level security. That is
intended and is the only way unattended work reaches every project (ADR-0006);
it is also why every write goes through this layer rather than through a
browser.

Checked against the real database by ``tests/test_postgres_live.py``
(``RISER_LIVE_DB=1``); the rest of the suite runs on the in-memory fake.
"""

from __future__ import annotations

import atexit
import os
import threading
from contextlib import contextmanager

from psycopg import Connection
from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from ..repository import (
    DailyReport,
    ExtractionRecord,
    Joint,
    JointOverview,
    MeritUpload,
    Photo,
    Project,
    ProjectConfig,
    ProjectSync,
    SheetRecord,
    UploadInProgress,
)

_POOL = None
_POOL_LOCK = threading.Lock()


def _shared_pool() -> ConnectionPool:
    """One pool for the process.

    Built once and reused. A pool per request defeats the point of pooling —
    it opens a fresh connection every time and never gets to hand one back —
    and under load it exhausts the database's connection limit rather than
    queueing against its own.
    """
    global _POOL
    if _POOL is None:
        with _POOL_LOCK:
            if _POOL is None:
                dsn = os.environ.get("DATABASE_URL")
                if not dsn:
                    raise RuntimeError("DATABASE_URL is not set.")
                # prepare_threshold=None: no server-side prepared statements.
                # Supabase's transaction-mode pooler hands each statement to
                # whichever connection is free, and a statement prepared on
                # one is unknown on the next. Session mode would cope, but
                # the URL in use should not decide whether queries work.
                # autocommit: a lone read is one round trip. Without it every
                # statement was wrapped in an implicit BEGIN ... COMMIT, three
                # round trips where one would do — measured at three times
                # the latency on every page. Writes that must land together
                # still do: transaction() opens a real one.
                _POOL = ConnectionPool(
                    dsn,
                    min_size=1,
                    max_size=10,
                    open=True,
                    kwargs={"prepare_threshold": None, "autocommit": True},
                )
                # Closed at exit, or a short-lived process (the worker, an
                # admin command) ends with the pool's threads still running
                # and psycopg warning that it could not stop them.
                atexit.register(_POOL.close)
    return _POOL


# Whether photo ``p``'s current findings were made from the content it has
# now. The current version is the photo's newest; the content it describes
# is its own recorded Drive version, or, for an operator's version written
# before operators' versions recorded one, that of the version it corrected.
# JointRecord.read_from is the same rule in Python.
_READ_AT_CURRENT = """
exists (
    select 1
    from (
        select cur.version, cur.source, cur.drive_version
        from extraction cur
        where cur.photo_id = p.id
        order by cur.version desc
        limit 1
    ) cur
    where (
        case
            when cur.drive_version is not null or cur.source <> 'operator'
                then cur.drive_version
            else (
                select v.drive_version
                from extraction v
                where v.photo_id = p.id
                  and v.version < cur.version
                  and (v.drive_version is not null or v.source <> 'operator')
                order by v.version desc
                limit 1
            )
        end
    ) is not distinct from p.drive_version
)
"""

_HAS_READING = "exists (select 1 from extraction e where e.photo_id = p.id)"


class PostgresRepository:
    def __init__(self, pool: ConnectionPool):
        self._pool = pool
        # The connection a transaction is running on, if one is. Per instance,
        # and an instance belongs to one request, so this needs no locking.
        self._tx: Connection | None = None

    @classmethod
    def from_env(cls) -> PostgresRepository:
        return cls(_shared_pool())

    @contextmanager
    def transaction(self):
        """Run the block on one connection, inside one Postgres transaction.

        psycopg commits when the block leaves cleanly and rolls back if it
        raises, so a state change and its audit entry either both land or
        neither does — which is what makes the trail trustworthy (ADR-0008).
        """
        if self._tx is not None:
            yield  # nested — join the one in progress
            return
        # The connections are autocommit, so the transaction is explicit:
        # BEGIN here, COMMIT when the block leaves cleanly, ROLLBACK if it
        # raises.
        with self._pool.connection() as con, con.transaction():
            self._tx = con
            try:
                yield
            finally:
                self._tx = None

    @contextmanager
    def _conn(self):
        """The connection to use: the transaction's, or a fresh one."""
        if self._tx is not None:
            yield self._tx
        else:
            with self._pool.connection() as con:
                yield con

    # -- projects and joints ------------------------------------------------

    # Every query that reads a project selects these, in this order, and
    # builds it with _project: one place to add a column.
    _PROJECT_COLUMNS = (
        "p.id, p.name, p.riser_model, p.autonomy::text, p.drive_folder_id, "
        "p.output_drive_folder_id, p.merit_site_id, p.report_timezone, p.completed_at"
    )

    @staticmethod
    def _project(r) -> Project:
        return Project(str(r[0]), r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8])

    _JOINT_COLUMNS = (
        "id, project_id, short_number, serial_number, drive_folder_id, drive_folder_name, "
        "folder_missing_at is not null, removed_at is not null, folder_twins"
    )

    @staticmethod
    def _joint(r) -> Joint:
        return Joint(str(r[0]), str(r[1]), r[2], r[3], r[4], r[5], r[6], r[7], r[8])

    def get_project(self, project_id: str) -> Project | None:
        with self._conn() as con:
            row = con.execute(
                f"select {self._PROJECT_COLUMNS} from project p where p.id = %s",
                (project_id,),
            ).fetchone()
        return self._project(row) if row else None

    def get_or_create_joint(self, project_id: str, short_number: str) -> Joint:
        # Upsert rather than select-then-insert: two photos of the same joint
        # arriving together would otherwise race, and the unique constraint
        # would turn that into an error instead of the obvious outcome.
        # do update (not do nothing) so the row is returned either way.
        with self._conn() as con:
            row = con.execute(
                """
                insert into joint (project_id, short_number)
                values (%s, %s)
                on conflict (project_id, short_number) where removed_at is null
                    do update set short_number = excluded.short_number
                returning """
                + self._JOINT_COLUMNS,
                (project_id, short_number),
            ).fetchone()
        return self._joint(row)

    def project_access(self, project_id, operator_id):
        with self._conn() as con:
            row = con.execute(
                f"""
                select {self._PROJECT_COLUMNS}, m.role::text
                from project p
                left join project_member m
                       on m.project_id = p.id and m.operator_id = %s
                where p.id = %s
                """,
                (operator_id, project_id),
            ).fetchone()
        if row is None:
            return None
        return (self._project(row), row[9])

    def member_role(self, project_id: str, operator_id: str) -> str | None:
        with self._conn() as con:
            row = con.execute(
                "select role::text from project_member where project_id = %s and operator_id = %s",
                (project_id, operator_id),
            ).fetchone()
        return row[0] if row else None

    def add_member(self, project_id: str, operator_id: str, role: str) -> None:
        with self._conn() as con:
            con.execute(
                "insert into project_member (project_id, operator_id, role) "
                "values (%s, %s, %s::project_role) "
                "on conflict (project_id, operator_id) "
                "do update set role = excluded.role",
                (project_id, operator_id, role),
            )

    def project_members(self, project_id: str) -> list:
        with self._conn() as con:
            rows = con.execute(
                "select m.operator_id, u.email, m.role::text from project_member m "
                "left join auth.users u on u.id = m.operator_id where m.project_id = %s",
                (project_id,),
            ).fetchall()
        return [{"operator_id": str(r[0]), "email": r[1], "role": r[2]} for r in rows]

    def remove_member(self, project_id: str, operator_id: str) -> None:
        with self._conn() as con:
            con.execute(
                "delete from project_member where project_id = %s and operator_id = %s",
                (project_id, operator_id),
            )

    def project_for_folder(self, drive_folder_id: str) -> Project | None:
        with self._conn() as con:
            row = con.execute(
                "select id from project where drive_folder_id = %s", (drive_folder_id,)
            ).fetchone()
        return self.get_project(str(row[0])) if row else None

    def set_project_completed(self, project_id: str, completed_at) -> None:
        with self._conn() as con:
            con.execute(
                "update project set completed_at = %s where id = %s", (completed_at, project_id)
            )

    def set_project_timezone(self, project_id: str, timezone: str) -> None:
        with self._conn() as con:
            con.execute(
                "update project set report_timezone = %s where id = %s", (timezone, project_id)
            )

    def project_latest_extractions(self, project_id: str) -> dict:
        with self._conn() as con:
            rows = con.execute(
                """
                select distinct on (p.joint_id, p.type)
                       e.id, e.photo_id, e.version, e.source, e.findings,
                       p.type::text, e.raw_response, e.operator_id,
                       e.vision_model, e.created_at, p.joint_id, e.drive_version
                from extraction e
                join photo p on p.id = e.photo_id
                join joint j on j.id = p.joint_id
                where j.project_id = %s
                  and j.removed_at is null
                  and p.type is not null
                  and p.removed_at is null
                  and p.set_aside_at is null
                order by p.joint_id, p.type, e.created_at desc, e.version desc
                """,
                (project_id,),
            ).fetchall()
        out: dict = {}
        for r in rows:
            out.setdefault(str(r[10]), {})[r[5]] = ExtractionRecord(
                id=str(r[0]),
                photo_id=str(r[1]),
                version=r[2],
                source=r[3],
                findings=r[4],
                photo_type=r[5],
                raw_response=r[6],
                operator_id=str(r[7]) if r[7] else None,
                vision_model=r[8],
                created_at=r[9],
                drive_version=r[11],
            )
        return out

    # Every read of audit entries selects these and builds each with _entry.
    _AUDIT_COLUMNS = "id, joint_id, event, actor::text, operator_id, detail, occurred_at"

    @staticmethod
    def _entry(r) -> dict:
        return {
            "id": r[0],
            "joint_id": str(r[1]) if r[1] else None,
            "event": r[2],
            "actor": r[3],
            "operator_id": str(r[4]) if r[4] else None,
            "detail": r[5],
            "occurred_at": r[6],
        }

    def recent_audit(self, project_id: str, limit: int, skip: tuple = ()) -> list:
        with self._conn() as con:
            rows = con.execute(
                f"select {self._AUDIT_COLUMNS} "
                "from audit_entry where project_id = %s and not (event = any(%s)) "
                "order by id desc limit %s",
                (project_id, list(skip), limit),
            ).fetchall()
        return [self._entry(r) for r in rows]

    def latest_entry(self, project_id: str | None = None) -> int:
        # Two statements rather than one with "is null or": each is then the
        # end of an index, read without a scan.
        with self._conn() as con:
            if project_id is None:
                row = con.execute("select coalesce(max(id), 0) from audit_entry").fetchone()
            else:
                row = con.execute(
                    "select coalesce(max(id), 0) from audit_entry where project_id = %s",
                    (project_id,),
                ).fetchone()
        return row[0] if row else 0

    def audit_after(self, project_id, after, events, joint_id=None) -> list:
        with self._conn() as con:
            rows = con.execute(
                f"select {self._AUDIT_COLUMNS} from audit_entry "
                "where project_id = %s and id > %s and event = any(%s::text[]) "
                "and (%s::uuid is null or joint_id = %s::uuid) order by id",
                (project_id, after, list(events), joint_id, joint_id),
            ).fetchall()
        return [self._entry(r) for r in rows]

    def audit_since(self, project_id: str, since, events: tuple | None = None) -> list:
        with self._conn() as con:
            rows = con.execute(
                f"select {self._AUDIT_COLUMNS} "
                "from audit_entry where project_id = %s and occurred_at >= %s "
                "and (%s::text[] is null or event = any(%s::text[])) "
                "order by occurred_at, id",
                (project_id, since, list(events) if events else None, list(events or ())),
            ).fetchall()
        return [self._entry(r) for r in rows]

    def joint_last_change(self, project_id: str, skip: tuple = ()) -> dict:
        with self._conn() as con:
            rows = con.execute(
                "select joint_id, max(occurred_at) from audit_entry "
                "where project_id = %s and joint_id is not null and not (event = any(%s)) "
                "group by joint_id",
                (project_id, list(skip)),
            ).fetchall()
        return {str(r[0]): r[1] for r in rows}

    _REPORT_COLUMNS = (
        "id, project_id, report_date, drive_file_id, file_name, content_hash, "
        "generated_at, generated_by"
    )

    @staticmethod
    def _report(r) -> DailyReport:
        return DailyReport(
            str(r[0]), str(r[1]), r[2], r[3], r[4], r[5], r[6], str(r[7]) if r[7] else None
        )

    def add_daily_report(
        self, project_id, report_date, drive_file_id, file_name, content_hash, generated_by=None
    ) -> DailyReport:
        with self._conn() as con:
            row = con.execute(
                f"insert into daily_report (project_id, report_date, drive_file_id, file_name, "
                f"content_hash, generated_by) values (%s, %s, %s, %s, %s, %s) "
                f"returning {self._REPORT_COLUMNS}",
                (project_id, report_date, drive_file_id, file_name, content_hash, generated_by),
            ).fetchone()
        return self._report(row)

    def log_vision_spend(
        self, project_id: str, operator_id: str, photos: int, vision_model: str | None
    ) -> None:
        with self._conn() as con:
            con.execute(
                "insert into vision_spend (project_id, operator_id, photos, vision_model) "
                "values (%s, %s, %s, %s)",
                (project_id, operator_id, photos, vision_model),
            )

    def daily_reports(self, project_id: str, limit: int = 60) -> list:
        with self._conn() as con:
            rows = con.execute(
                f"select {self._REPORT_COLUMNS} from daily_report where project_id = %s "
                "order by generated_at desc, file_name desc limit %s",
                (project_id, limit),
            ).fetchall()
        return [self._report(r) for r in rows]

    def set_project_autonomy(self, project_id: str, autonomy: str) -> None:
        with self._conn() as con:
            con.execute(
                "update project set autonomy = %s::autonomy where id = %s", (autonomy, project_id)
            )

    def get_project_config(self, project_id: str) -> ProjectConfig | None:
        with self._conn() as con:
            row = con.execute(
                "select project_id, drive_file_id, file_name, drive_version, read_at, error, "
                "riser_model, merit_site_id, serials, checked_at, header from project_config "
                "where project_id = %s",
                (project_id,),
            ).fetchone()
        if row is None:
            return None
        return ProjectConfig(
            project_id=str(row[0]),
            drive_file_id=row[1],
            file_name=row[2],
            drive_version=row[3],
            read_at=row[4],
            error=row[5],
            riser_model=row[6],
            merit_site_id=row[7],
            serials=row[8] or {},
            checked_at=row[9],
            header=row[10] or {},
        )

    def save_project_config(self, config: ProjectConfig) -> None:
        with self._conn() as con:
            con.execute(
                """
                insert into project_config (project_id, drive_file_id, file_name,
                    drive_version, read_at, error, riser_model, merit_site_id, serials,
                    checked_at, header)
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                on conflict (project_id) do update set
                    drive_file_id = excluded.drive_file_id,
                    file_name     = excluded.file_name,
                    drive_version = excluded.drive_version,
                    read_at       = excluded.read_at,
                    error         = excluded.error,
                    riser_model   = excluded.riser_model,
                    merit_site_id = excluded.merit_site_id,
                    serials       = excluded.serials,
                    checked_at    = excluded.checked_at,
                    header        = excluded.header
                """,
                (
                    config.project_id,
                    config.drive_file_id,
                    config.file_name,
                    config.drive_version,
                    config.read_at,
                    config.error,
                    config.riser_model,
                    config.merit_site_id,
                    Jsonb(config.serials),
                    config.checked_at,
                    Jsonb(config.header),
                ),
            )

    def is_system_admin(self, operator_id: str) -> bool:
        with self._conn() as con:
            row = con.execute(
                "select 1 from system_admin where operator_id = %s", (operator_id,)
            ).fetchone()
        return row is not None

    def add_system_admin(self, operator_id: str) -> None:
        with self._conn() as con:
            con.execute(
                "insert into system_admin (operator_id) values (%s) on conflict do nothing",
                (operator_id,),
            )

    def projects_for(self, operator_id: str) -> list:
        with self._conn() as con:
            rows = con.execute(
                f"""
                select {self._PROJECT_COLUMNS}, m.role::text
                from project p
                join project_member m on m.project_id = p.id
                where m.operator_id = %s
                order by p.name
                """,
                (operator_id,),
            ).fetchall()
        return [(self._project(r), r[9]) for r in rows]

    def joint_overview(self, project_id: str) -> list:
        # One statement for the whole project, mirroring the per-joint reads
        # rule for rule: latest extraction per photo type as
        # latest_extractions picks it, current sheet per type as
        # sheets_for's newest, "read" as pending_extraction defines it.
        with self._conn() as con:
            rows = con.execute(
                """
                with j as (
                    select id, short_number, serial_number, drive_folder_name,
                           folder_missing_at is not null as folder_missing, folder_twins
                    from joint where project_id = %s and removed_at is null
                ),
                ph as (
                    select p.joint_id,
                           count(*) as photos,
                           count(*) filter (where """
                + _READ_AT_CURRENT
                + """) as photos_read,
                           count(*) filter (where """
                + _HAS_READING
                + " and not "
                + _READ_AT_CURRENT
                + """) as photos_replaced,
                           count(*) filter (where p.type is null and """
                + _HAS_READING
                + """) as untyped
                    from photo p join j on j.id = p.joint_id
                    where p.removed_at is null and p.set_aside_at is null
                    group by p.joint_id
                ),
                dup as (
                    select joint_id, array_agg(type order by type) as types
                    from (
                        select p.joint_id, p.type::text as type
                        from photo p join j on j.id = p.joint_id
                        where p.removed_at is null and p.set_aside_at is null
                          and p.type is not null
                        group by p.joint_id, p.type having count(*) > 1
                    ) t
                    group by joint_id
                ),
                latest as (
                    select distinct on (p.joint_id, p.type)
                           p.joint_id, p.type::text as type, e.source, e.findings
                    from extraction e
                    join photo p on p.id = e.photo_id
                    join j on j.id = p.joint_id
                    where p.type is not null and p.removed_at is null
                      and p.set_aside_at is null
                    order by p.joint_id, p.type, e.created_at desc, e.version desc
                ),
                scored as (
                    select l.joint_id, l.type, l.source,
                           jsonb_array_length(coalesce(l.findings->'findings', '[]'::jsonb))
                               as findings,
                           jsonb_array_length(coalesce(l.findings->'warnings', '[]'::jsonb))
                           + coalesce((
                               select sum(jsonb_array_length(coalesce(f->'warnings', '[]'::jsonb)))
                               from jsonb_array_elements(
                                   coalesce(l.findings->'findings', '[]'::jsonb)) f
                           ), 0) as warnings,
                           (select max((f->>'condition')::int)
                            from jsonb_array_elements(
                                coalesce(l.findings->'findings', '[]'::jsonb)) f
                            where jsonb_typeof(f->'condition') = 'number') as max_condition
                    from latest l
                ),
                lat as (
                    select joint_id,
                           array_agg(type order by type) as types,
                           bool_or(source = 'operator') as edited,
                           sum(findings)::int as findings,
                           sum(warnings)::int as warnings,
                           max(max_condition) as max_condition
                    from scored group by joint_id
                ),
                sh as (
                    select distinct on (s.joint_id, s.type)
                           s.joint_id, s.type::text as type, s.approved_at,
                           s.short_number is not null
                               and s.short_number <> j.short_number as old_number
                    from sheet s join j on j.id = s.joint_id
                    order by s.joint_id, s.type, s.generated_at desc
                ),
                shagg as (
                    select joint_id,
                           array_agg(type order by type) as types,
                           bool_and(approved_at is not null) as all_approved,
                           bool_or(old_number) as old_number
                    from sh group by joint_id
                ),
                mu as (
                    select distinct on (m.joint_id) m.joint_id, m.status::text as status
                    from merit_upload m join j on j.id = m.joint_id
                    order by m.joint_id, m.started_at desc
                ),
                cl as (
                    select c.joint_id, c.operator_id, u.email
                    from claim c
                    join j on j.id = c.joint_id
                    left join auth.users u on u.id = c.operator_id
                    where c.expires_at > now()
                )
                select j.id, j.short_number, j.serial_number,
                       coalesce(ph.photos, 0), coalesce(ph.photos_read, 0),
                       coalesce(lat.types, '{}'), coalesce(lat.edited, false),
                       coalesce(lat.findings, 0), coalesce(lat.warnings, 0),
                       lat.max_condition,
                       coalesce(shagg.types, '{}'), coalesce(shagg.all_approved, false),
                       mu.status, cl.operator_id, cl.email,
                       coalesce(ph.photos_replaced, 0),
                       j.drive_folder_name, coalesce(shagg.old_number, false),
                       coalesce(dup.types, '{}'), coalesce(ph.untyped, 0), j.folder_missing,
                       j.folder_twins
                from j
                left join dup on dup.joint_id = j.id
                left join ph on ph.joint_id = j.id
                left join lat on lat.joint_id = j.id
                left join shagg on shagg.joint_id = j.id
                left join mu on mu.joint_id = j.id
                left join cl on cl.joint_id = j.id
                order by j.short_number
                """,
                (project_id,),
            ).fetchall()
        return [
            JointOverview(
                joint_id=str(r[0]),
                short_number=r[1],
                serial_number=r[2],
                photos=r[3],
                photos_read=r[4],
                photo_types=tuple(r[5]),
                edited=r[6],
                finding_count=r[7],
                warning_count=r[8],
                max_condition=r[9],
                sheet_types=tuple(r[10]),
                all_approved=bool(r[10]) and r[11],
                merit_status=r[12],
                claimed_by=str(r[13]) if r[13] else None,
                claimed_by_email=r[14],
                photos_replaced=r[15],
                folder_name=r[16],
                sheets_old_number=r[17],
                duplicate_types=tuple(r[18]),
                untyped=r[19],
                folder_missing=r[20],
                folder_twins=r[21],
            )
            for r in rows
        ]

    def create_project(
        self,
        name,
        riser_model,
        autonomy="assisted",
        drive_folder_id=None,
        output_drive_folder_id=None,
        merit_site_id=None,
    ) -> Project:
        with self._conn() as con:
            row = con.execute(
                """
                insert into project (name, riser_model, autonomy,
                                     drive_folder_id, output_drive_folder_id,
                                     merit_site_id)
                values (%s, %s, %s::autonomy, %s, %s, %s)
                returning id
                """,
                (
                    name,
                    riser_model,
                    autonomy,
                    drive_folder_id,
                    output_drive_folder_id,
                    merit_site_id,
                ),
            ).fetchone()
        project = self.get_project(str(row[0]))
        assert project is not None  # just inserted
        return project

    def emails_for(self, operator_ids) -> dict:
        ids = [i for i in set(operator_ids) if i]
        if not ids:
            return {}
        with self._conn() as con:
            rows = con.execute(
                "select id, email from auth.users where id = any(%s::uuid[])",
                (ids,),
            ).fetchall()
        return {str(r[0]): r[1] for r in rows}

    def operator_id_for_email(self, email) -> str | None:
        # auth.users belongs to Supabase Auth; the service role may read it.
        with self._conn() as con:
            row = con.execute(
                "select id from auth.users where lower(email) = lower(%s)",
                ((email or "").strip(),),
            ).fetchone()
        return str(row[0]) if row else None

    def find_joint(self, project_id, short_number) -> Joint | None:
        with self._conn() as con:
            # A joint taken out of the project is not found by its number.
            row = con.execute(
                f"select {self._JOINT_COLUMNS} from joint "
                "where project_id = %s and short_number = %s and removed_at is null",
                (project_id, short_number),
            ).fetchone()
        return self._joint(row) if row else None

    def get_joint(self, joint_id) -> Joint | None:
        with self._conn() as con:
            row = con.execute(
                f"select {self._JOINT_COLUMNS} from joint where id = %s", (joint_id,)
            ).fetchone()
        return self._joint(row) if row else None

    def photos_for(self, joint_id) -> list:
        with self._conn() as con:
            rows = con.execute(
                "select id, joint_id, filename, drive_file_id, type::text, "
                "       drive_version, set_aside_at is not null "
                "from photo where joint_id = %s and removed_at is null "
                "order by first_seen_at",
                (joint_id,),
            ).fetchall()
        return [Photo(str(r[0]), str(r[1]), r[2], r[3], r[4], r[5], set_aside=r[6]) for r in rows]

    def set_photo_aside(self, photo_id, aside) -> None:
        with self._conn() as con:
            con.execute(
                "update photo set set_aside_at = case when %s then now() end where id = %s",
                (aside, photo_id),
            )

    def set_joint_folder(self, joint_id, folder_id, folder_name=None) -> None:
        with self._conn() as con:
            con.execute(
                "update joint set drive_folder_id = %s, drive_folder_name = %s where id = %s",
                (folder_id, folder_name if folder_id else None, joint_id),
            )

    def joint_renamed_from(self, project_id, short_number):
        with self._conn() as con:
            row = con.execute(
                """
                select joint_id from audit_entry
                where project_id = %s and event = 'joint.renamed'
                  and detail ->> 'from' = %s
                order by occurred_at desc limit 1
                """,
                (project_id, short_number),
            ).fetchone()
        return str(row[0]) if row and row[0] else None

    def rename_joint(self, joint_id, short_number) -> None:
        with self._conn() as con:
            con.execute(
                "update joint set short_number = %s where id = %s", (short_number, joint_id)
            )

    def list_joints(self, project_id: str, include_removed: bool = False) -> list:
        with self._conn() as con:
            rows = con.execute(
                f"select {self._JOINT_COLUMNS} from joint where project_id = %s "
                "and (%s or removed_at is null) order by short_number",
                (project_id, include_removed),
            ).fetchall()
        return [self._joint(r) for r in rows]

    def set_joint_folder_missing(self, joint_id, missing) -> None:
        with self._conn() as con:
            con.execute(
                "update joint set folder_missing_at = case when %s then now() end where id = %s",
                (missing, joint_id),
            )

    def set_joint_folder_twins(self, joint_id, twins) -> None:
        with self._conn() as con:
            con.execute("update joint set folder_twins = %s where id = %s", (twins, joint_id))

    def set_joint_removed(self, joint_id, removed) -> None:
        with self._conn() as con:
            con.execute(
                "update joint set removed_at = case when %s then now() end where id = %s",
                (removed, joint_id),
            )

    # -- claims -------------------------------------------------------------

    def get_claim(self, joint_id: str):
        with self._conn() as con:
            row = con.execute(
                "select joint_id, operator_id, claimed_at, expires_at "
                "from claim where joint_id = %s and expires_at > now()",
                (joint_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "joint_id": str(row[0]),
            "operator_id": str(row[1]),
            "claimed_at": row[2],
            "expires_at": row[3],
        }

    def set_claim(self, joint_id: str, operator_id: str, hours: int = 8):
        # One statement so two operators claiming at once cannot both win. The
        # WHERE on the conflict branch is what makes it safe: an existing claim
        # is only overwritten if it has expired or is already this operator's.
        with self._conn() as con:
            row = con.execute(
                """
                insert into claim (joint_id, operator_id, expires_at)
                values (%s, %s, now() + make_interval(hours => %s))
                on conflict (joint_id) do update
                    set operator_id = excluded.operator_id,
                        claimed_at  = now(),
                        expires_at  = excluded.expires_at
                    where claim.expires_at <= now()
                       or claim.operator_id = excluded.operator_id
                returning joint_id, operator_id, claimed_at, expires_at
                """,
                (joint_id, operator_id, hours),
            ).fetchone()

        if row is not None:
            return {
                "joint_id": str(row[0]),
                "operator_id": str(row[1]),
                "claimed_at": row[2],
                "expires_at": row[3],
            }
        # No row means the conflict branch was skipped: somebody else holds a
        # live claim. Return theirs, so the caller can say who.
        return self.get_claim(joint_id)

    def release_claim(self, joint_id: str, operator_id: str) -> bool:
        with self._conn() as con:
            row = con.execute(
                "delete from claim where joint_id = %s and operator_id = %s returning joint_id",
                (joint_id, operator_id),
            ).fetchone()
        return row is not None

    # -- photos and findings ------------------------------------------------

    def add_photo(self, joint_id, filename=None, drive_file_id=None) -> Photo:
        with self._conn() as con:
            if drive_file_id is not None:
                row = con.execute(
                    """
                    insert into photo (joint_id, filename, drive_file_id)
                    values (%s, %s, %s)
                    on conflict (drive_file_id)
                        do update set joint_id = photo.joint_id
                    returning id, joint_id, filename, drive_file_id, type
                    """,
                    (joint_id, filename, drive_file_id),
                ).fetchone()
            else:
                # No Drive identity: every upload is a new photo. There is
                # nothing to deduplicate against, and treating two uploads of
                # the same file as one would be a guess.
                row = con.execute(
                    """
                    insert into photo (joint_id, filename)
                    values (%s, %s)
                    returning id, joint_id, filename, drive_file_id, type
                    """,
                    (joint_id, filename),
                ).fetchone()
        return Photo(str(row[0]), str(row[1]), row[2], row[3], row[4])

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
    ) -> ExtractionRecord:
        findings_list = (findings or {}).get("findings") or []
        conditions = [
            f.get("condition") for f in findings_list if isinstance(f.get("condition"), int)
        ]
        summary = {
            "finding_count": len(findings_list),
            "max_condition": max(conditions) if conditions else None,
            "warning_count": len((findings or {}).get("warnings") or []),
        }

        with self._conn() as con:
            # version is omitted: the trigger assigns it. A collision under
            # concurrency raises a unique violation, which the caller should
            # retry rather than assume away.
            row = con.execute(
                """
                insert into extraction (
                    photo_id, source, operator_id, findings, raw_response,
                    finding_count, max_condition, warning_count, vision_model,
                    drive_version
                ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                returning id, version, created_at
                """,
                (
                    photo_id,
                    source,
                    operator_id,
                    Jsonb(findings),
                    raw_response,
                    summary["finding_count"],
                    summary["max_condition"],
                    summary["warning_count"],
                    vision_model,
                    drive_version,
                ),
            ).fetchone()

            # The photo's type follows its latest reading, whoever made it:
            # an operator who says "this is the PIN photo" is correcting the
            # record as surely as one who corrects a condition.
            if photo_type:
                con.execute(
                    "update photo set type = %s::photo_type where id = %s",
                    (photo_type, photo_id),
                )

        return ExtractionRecord(
            id=str(row[0]),
            photo_id=str(photo_id),
            version=row[1],
            source=source,
            findings=findings,
            photo_type=photo_type,
            raw_response=raw_response,
            operator_id=operator_id,
            vision_model=vision_model,
            created_at=row[2],
            drive_version=drive_version,
        )

    def latest_extractions(self, joint_id) -> dict:
        # One row per photo type: the most recent extraction of that type.
        # Ordering by created_at rather than version means an operator's edit
        # wins over the model's original for the same photo, which is the
        # point, and the newest photo wins when a joint has two of a type.
        with self._conn() as con:
            rows = con.execute(
                """
                select distinct on (p.type)
                       e.id, e.photo_id, e.version, e.source, e.findings,
                       p.type::text, e.raw_response, e.operator_id,
                       e.vision_model, e.created_at, e.drive_version
                from extraction e
                join photo p on p.id = e.photo_id
                where p.joint_id = %s
                  and p.type is not null
                  and p.removed_at is null
                  and p.set_aside_at is null
                order by p.type, e.created_at desc, e.version desc
                """,
                (joint_id,),
            ).fetchall()

        return {
            r[5]: ExtractionRecord(
                id=str(r[0]),
                photo_id=str(r[1]),
                version=r[2],
                source=r[3],
                findings=r[4],
                photo_type=r[5],
                raw_response=r[6],
                operator_id=str(r[7]) if r[7] else None,
                vision_model=r[8],
                created_at=r[9],
                drive_version=r[10],
            )
            for r in rows
        }

    # -- reconcile ----------------------------------------------------------

    def get_photo_by_drive_id(self, drive_file_id) -> Photo | None:
        with self._conn() as con:
            row = con.execute(
                "select id, joint_id, filename, drive_file_id, type::text, drive_version, "
                "       removed_at is not null "
                "from photo where drive_file_id = %s",
                (drive_file_id,),
            ).fetchone()
        if row is None:
            return None
        return Photo(str(row[0]), str(row[1]), row[2], row[3], row[4], row[5], row[6])

    def set_photo_drive_state(
        self, photo_id, drive_version=None, filename=None, removed=False
    ) -> None:
        with self._conn() as con:
            con.execute(
                """
                update photo set
                    drive_version = coalesce(%s, drive_version),
                    filename      = coalesce(%s, filename),
                    removed_at    = case when %s then now() else removed_at end
                where id = %s
                """,
                (drive_version, filename, removed, photo_id),
            )

    def place_photo(self, photo_id, joint_id) -> None:
        with self._conn() as con:
            con.execute(
                "update photo set joint_id = %s, removed_at = null where id = %s",
                (joint_id, photo_id),
            )

    @contextmanager
    def drive_check_lock(self, project_id, min_age_seconds=0):
        # A session lock on a connection of its own, kept until the check is
        # done: no expiry to outlast, and released by Postgres itself if the
        # process dies. The session pooler keeps one server session per
        # client connection, which is what a session lock needs.
        key = f"drive-check:{project_id}"
        with self._pool.connection() as lock:
            got = lock.execute("select pg_try_advisory_lock(hashtext(%s))", (key,)).fetchone()
            if not (got and got[0]):
                yield False
                return
            try:
                with self._conn() as con:
                    recent = con.execute(
                        "select last_reconciled_at > now() - make_interval(secs => %s) "
                        "from project where id = %s",
                        (min_age_seconds, project_id),
                    ).fetchone()
                yield not (recent and recent[0])
            finally:
                lock.execute("select pg_advisory_unlock(hashtext(%s))", (key,))

    def set_project_sync(self, project_id, drive_change_token, error=None) -> None:
        with self._conn() as con:
            con.execute(
                """
                update project set
                    drive_change_token = %s,
                    last_reconciled_at = now(),
                    last_succeeded_at  = case when %s::text is null then now()
                                              else last_succeeded_at end,
                    reconcile_error    = %s
                where id = %s
                """,
                (drive_change_token, error, error, project_id),
            )

    def pending_extraction(self, project_id) -> list:
        # State, not events: a photo is here because nothing has read its
        # current content, so a crashed pass or a failed extraction cannot
        # lose it, and a replaced photo comes back on its own.
        with self._conn() as con:
            rows = con.execute(
                """
                select p.id
                from photo p
                join joint j on j.id = p.joint_id
                where j.project_id = %s
                  and j.removed_at is null
                  and p.removed_at is null
                  and p.set_aside_at is null
                  and not """
                + _READ_AT_CURRENT
                + """
                order by p.first_seen_at
                """,
                (project_id,),
            ).fetchall()
        return [str(r[0]) for r in rows]

    # -- output -------------------------------------------------------------

    def list_active_projects(self) -> list:
        with self._conn() as con:
            rows = con.execute(
                f"select {self._PROJECT_COLUMNS} from project p "
                "where p.completed_at is null order by p.name",
            ).fetchall()
        return [self._project(r) for r in rows]

    def audit_for_project(self, project_id) -> list:
        with self._conn() as con:
            rows = con.execute(
                f"select {self._AUDIT_COLUMNS} from audit_entry where project_id = %s order by id",
                (project_id,),
            ).fetchall()
        return [self._entry(r) for r in rows]

    def get_project_sync(self, project_id) -> str | None:
        with self._conn() as con:
            row = con.execute(
                "select drive_change_token from project where id = %s",
                (project_id,),
            ).fetchone()
        return row[0] if row else None

    def project_sync_status(self, project_id) -> ProjectSync:
        with self._conn() as con:
            row = con.execute(
                """
                select last_reconciled_at, reconcile_error, last_succeeded_at, loose_photos
                from project where id = %s
                """,
                (project_id,),
            ).fetchone()
        if row is None:
            return ProjectSync()
        return ProjectSync(row[0], row[1], row[2], tuple(row[3] or ()))

    def set_project_loose_photos(self, project_id, names) -> None:
        with self._conn() as con:
            con.execute(
                "update project set loose_photos = %s where id = %s", (list(names), project_id)
            )

    def known_drive_ids(self, drive_file_ids) -> set:
        if not drive_file_ids:
            return set()
        with self._conn() as con:
            rows = con.execute(
                "select drive_file_id from photo where drive_file_id = any(%s)",
                (list(drive_file_ids),),
            ).fetchall()
        return {r[0] for r in rows}

    def get_photo(self, photo_id) -> Photo | None:
        with self._conn() as con:
            row = con.execute(
                "select id, joint_id, filename, drive_file_id, type::text from photo where id = %s",
                (photo_id,),
            ).fetchone()
        if row is None:
            return None
        return Photo(str(row[0]), str(row[1]), row[2], row[3], row[4])

    def get_photo_drive_version(self, photo_id) -> str | None:
        with self._conn() as con:
            row = con.execute(
                "select drive_version from photo where id = %s",
                (photo_id,),
            ).fetchone()
        return row[0] if row else None

    def approve_sheets(self, sheet_ids, approver_id=None) -> int:
        # Exactly the sheets named. Already-approved ones keep their original
        # approver and time; approval is a fact about a moment, not a flag.
        if not sheet_ids:
            return 0
        with self._conn() as con:
            rows = con.execute(
                """
                update sheet set approved_at = now(), approved_by = %s
                where id = any(%s::uuid[]) and approved_at is null
                returning id
                """,
                (approver_id, list(sheet_ids)),
            ).fetchall()
        return len(rows)

    # -- Merit ----------------------------------------------------------------

    def set_project_merit_site(self, project_id, site_id) -> None:
        with self._conn() as con:
            con.execute(
                "update project set merit_site_id = %s where id = %s", (site_id, project_id)
            )

    def set_joint_serial(self, joint_id, serial_number) -> None:
        with self._conn() as con:
            con.execute(
                "update joint set serial_number = %s where id = %s", (serial_number, joint_id)
            )

    _UPLOAD_COLUMNS = (
        "id, joint_id, status::text, riser_id, sheets, inspection_id, "
        "payload, error, uploaded_by, started_at, finished_at"
    )

    @staticmethod
    def _upload(r) -> MeritUpload:
        return MeritUpload(
            id=str(r[0]),
            joint_id=str(r[1]),
            status=r[2],
            riser_id=r[3],
            sheets=r[4] or [],
            inspection_id=r[5],
            payload=r[6],
            error=r[7],
            uploaded_by=str(r[8]) if r[8] else None,
            started_at=r[9],
            finished_at=r[10],
        )

    def merit_uploads_for(self, joint_id) -> list:
        with self._conn() as con:
            rows = con.execute(
                f"select {self._UPLOAD_COLUMNS} from merit_upload "
                "where joint_id = %s order by started_at",
                (joint_id,),
            ).fetchall()
        return [self._upload(r) for r in rows]

    def project_merit_uploads(self, project_id) -> list:
        with self._conn() as con:
            rows = con.execute(
                """
                select m.id, m.joint_id, m.status::text, m.riser_id, m.sheets,
                       m.inspection_id, null, m.error, m.uploaded_by,
                       m.started_at, m.finished_at
                from merit_upload m join joint j on j.id = m.joint_id
                where j.project_id = %s
                order by m.started_at
                """,
                (project_id,),
            ).fetchall()
        return [self._upload(r) for r in rows]

    def start_merit_upload(self, joint_id, riser_id, sheets, uploaded_by=None) -> MeritUpload:
        try:
            with self._conn() as con:
                row = con.execute(
                    f"""
                    insert into merit_upload (joint_id, riser_id, sheets,
                                              uploaded_by)
                    values (%s, %s, %s, %s)
                    returning {self._UPLOAD_COLUMNS}
                    """,
                    (joint_id, riser_id, Jsonb(sheets), uploaded_by),
                ).fetchone()
        except UniqueViolation as e:
            # The partial index: another attempt is already in flight.
            raise UploadInProgress(joint_id) from e
        return self._upload(row)

    def set_merit_inspection(self, upload_id, inspection_id) -> None:
        with self._conn() as con:
            con.execute(
                "update merit_upload set inspection_id = %s where id = %s",
                (inspection_id, upload_id),
            )

    def finish_merit_upload(self, upload_id, status, payload=None, error=None) -> None:
        with self._conn() as con:
            con.execute(
                """
                update merit_upload
                set status = %s::merit_upload_status, payload = %s,
                    error = %s, finished_at = now()
                where id = %s
                """,
                (status, Jsonb(payload) if payload is not None else None, error, upload_id),
            )

    def set_project_folder(self, project_id, drive_folder_id, output_drive_folder_id) -> None:
        with self._conn() as con:
            con.execute(
                """
                update project set
                    drive_folder_id        = %s,
                    output_drive_folder_id = %s,
                    drive_change_token     = null,
                    reconcile_error        = null
                where id = %s
                """,
                (drive_folder_id, output_drive_folder_id, project_id),
            )

    def set_project_output_folder(self, project_id, folder_id) -> None:
        with self._conn() as con:
            con.execute(
                "update project set output_drive_folder_id = %s where id = %s",
                (folder_id, project_id),
            )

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
    ) -> SheetRecord:
        with self._conn() as con:
            row = con.execute(
                """
                insert into sheet (joint_id, type, content_hash, built_from,
                                   generated_by, generator_id, drive_file_id,
                                   short_number)
                values (%s, %s::sheet_type, %s, %s, %s::actor_type, %s, %s, %s)
                returning id
                """,
                (
                    joint_id,
                    sheet_type,
                    content_hash,
                    Jsonb(built_from),
                    generated_by,
                    generator_id,
                    drive_file_id,
                    short_number,
                ),
            ).fetchone()
        return SheetRecord(
            str(row[0]),
            str(joint_id),
            sheet_type,
            content_hash,
            list(built_from),
            generated_by,
            drive_file_id,
            short_number=short_number,
        )

    def extraction_history(self, joint_id: str) -> list:
        with self._conn() as con:
            rows = con.execute(
                """
                select e.id, e.photo_id, e.version, e.source, e.findings,
                       p.type::text, e.raw_response, e.operator_id,
                       e.vision_model, e.created_at, e.drive_version
                from extraction e
                join photo p on p.id = e.photo_id
                where p.joint_id = %s
                order by p.first_seen_at, e.version
                """,
                (joint_id,),
            ).fetchall()
        return [
            ExtractionRecord(
                id=str(r[0]),
                photo_id=str(r[1]),
                version=r[2],
                source=r[3],
                findings=r[4],
                photo_type=r[5],
                raw_response=r[6],
                operator_id=str(r[7]) if r[7] else None,
                vision_model=r[8],
                created_at=r[9],
                drive_version=r[10],
            )
            for r in rows
        ]

    def sheets_for(self, joint_id: str) -> list:
        with self._conn() as con:
            rows = con.execute(
                "select id, joint_id, type::text, content_hash, built_from, "
                "       generated_by::text, drive_file_id, approved_at, "
                "       approved_by, short_number "
                "from sheet where joint_id = %s order by generated_at",
                (joint_id,),
            ).fetchall()
        return [
            SheetRecord(
                str(r[0]),
                str(r[1]),
                r[2],
                r[3],
                r[4] or [],
                r[5],
                r[6],
                r[7],
                str(r[8]) if r[8] else None,
                r[9],
            )
            for r in rows
        ]

    def audit_for(self, joint_id: str) -> list:
        with self._conn() as con:
            rows = con.execute(
                f"select {self._AUDIT_COLUMNS} from audit_entry where joint_id = %s order by id",
                (joint_id,),
            ).fetchall()
        return [self._entry(r) for r in rows]

    # -- what each person has seen ------------------------------------------

    def mark_joint_seen(self, operator_id, joint_id, entry) -> None:
        with self._conn() as con:
            con.execute(
                """
                insert into joint_seen (operator_id, joint_id, seen_entry, seen_at)
                values (%s, %s, %s, now())
                on conflict (operator_id, joint_id) do update set
                    seen_entry = greatest(joint_seen.seen_entry, excluded.seen_entry),
                    seen_at    = now()
                """,
                (operator_id, joint_id, entry),
            )

    def mark_all_seen(self, operator_id, entry) -> None:
        with self._conn() as con:
            con.execute(
                """
                insert into operator_notice (operator_id, cleared_entry) values (%s, %s)
                on conflict (operator_id) do update set
                    cleared_entry = greatest(operator_notice.cleared_entry,
                                             excluded.cleared_entry)
                """,
                (operator_id, entry),
            )

    def joint_seen_at(self, operator_id, joint_id):
        with self._conn() as con:
            row = con.execute(
                "select seen_at from joint_seen where operator_id = %s and joint_id = %s",
                (operator_id, joint_id),
            ).fetchone()
        return row[0] if row else None

    def unseen_changes(
        self, operator_id, events, project_id=None, joint_id=None, limit=100
    ) -> list:
        # Per project, newest first from the last "Mark all seen" on: the
        # (project_id, id) index walked backwards and stopped at the limit,
        # so the cost follows what is new rather than how long the trail is.
        with self._conn() as con:
            rows = con.execute(
                """
                select a.id, a.project_id, p.name, a.joint_id, j.short_number,
                       a.event, a.actor::text, a.operator_id, a.detail, a.occurred_at,
                       p.report_timezone
                from project_member m
                join project p on p.id = m.project_id and p.completed_at is null
                left join operator_notice c on c.operator_id = m.operator_id
                cross join lateral (
                    select e.* from audit_entry e
                    where e.project_id = m.project_id
                      and e.id > coalesce(c.cleared_entry, 0)
                      and e.event = any(%s::text[])
                      and e.occurred_at > m.added_at
                      and (%s::uuid is null or e.joint_id = %s::uuid)
                      and e.id > coalesce((select s.seen_entry from joint_seen s
                                           where s.operator_id = m.operator_id
                                             and s.joint_id = e.joint_id), 0)
                    order by e.id desc
                    limit %s
                ) a
                join joint j on j.id = a.joint_id
                where m.operator_id = %s
                  and (%s::uuid is null or m.project_id = %s::uuid)
                order by a.id desc
                limit %s
                """,
                (
                    list(events),
                    joint_id,
                    joint_id,
                    limit,
                    operator_id,
                    project_id,
                    project_id,
                    limit,
                ),
            ).fetchall()
        return [
            {
                "id": r[0],
                "project_id": str(r[1]),
                "project_name": r[2],
                "joint_id": str(r[3]),
                "short_number": r[4],
                "event": r[5],
                "actor": r[6],
                "operator_id": str(r[7]) if r[7] else None,
                "detail": r[8],
                "occurred_at": r[9],
                "report_timezone": r[10],
            }
            for r in rows
        ]

    def sync_errors_for(self, operator_id) -> list:
        with self._conn() as con:
            rows = con.execute(
                """
                select p.id, p.name, p.reconcile_error, p.last_reconciled_at
                from project_member m join project p on p.id = m.project_id
                where m.operator_id = %s and p.completed_at is null
                  and p.reconcile_error is not null
                order by p.name
                """,
                (operator_id,),
            ).fetchall()
        return [(str(r[0]), r[1], r[2], r[3]) for r in rows]

    def add_audit(
        self, event, actor, project_id=None, joint_id=None, operator_id=None, detail=None
    ) -> None:
        with self._conn() as con:
            con.execute(
                """
                insert into audit_entry (project_id, joint_id, event, actor,
                                         operator_id, detail)
                values (%s, %s, %s, %s::actor_type, %s, %s)
                """,
                (project_id, joint_id, event, actor, operator_id, Jsonb(detail or {})),
            )


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------


def migrate(dsn: str, directory) -> list:
    """Apply every migration in ``directory`` not yet applied. Returns names.

    Each file runs in its own transaction and is recorded in the same one, so
    a failure leaves the database as it was before that file. Files are
    applied in name order and never re-run: once a migration has reached any
    database, it is history — a change becomes a new file, not an edit.
    """
    import pathlib

    import psycopg

    applied_now = []
    with psycopg.connect(dsn, prepare_threshold=None) as con:
        con.execute(
            "create table if not exists schema_migration ("
            "  name text primary key,"
            "  applied_at timestamptz not null default now())"
        )
        con.commit()
        done = {r[0] for r in con.execute("select name from schema_migration")}
        for path in sorted(pathlib.Path(directory).glob("*.sql")):
            if path.name in done:
                continue
            with con.transaction():
                con.execute(path.read_text(encoding="utf-8"))
                con.execute("insert into schema_migration (name) values (%s)", (path.name,))
            applied_now.append(path.name)
    return applied_now
