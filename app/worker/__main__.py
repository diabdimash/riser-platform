"""``python -m app.worker``: the scheduled jobs.

``python -m app.worker`` is the hourly pass: Drive, reading, sheets, Merit.
``python -m app.worker drive`` is the Drive check alone, every few minutes.
"""

from __future__ import annotations

import logging
import sys

from .run import check_drives, run_all

logger = logging.getLogger("app.worker")


def drive_only() -> int:
    """Entry point for the frequent job: ``python -m app.worker drive``.

    Needs Drive and the database, and nothing that costs money.
    """
    from ..adapters.google_drive import GoogleDrive
    from ..adapters.postgres import PostgresRepository
    from ..admin import load_local_env

    load_local_env()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    checked = check_drives(PostgresRepository.from_env(), GoogleDrive.from_env())
    for project, r in checked:
        if r.error:
            logger.warning("%s: %s", project.name, r.error)
        elif not r.skipped:
            logger.info(
                "%s: new=%d moved=%d replaced=%d removed=%d renamed=%d",
                project.name,
                r.photos_discovered,
                r.photos_moved,
                r.photos_replaced,
                r.photos_removed,
                r.joints_renamed,
            )
    return 1 if checked and all(r.error for _, r in checked) else 0


def main() -> int:
    """Entry point for the scheduled job: ``python -m app.worker``."""
    import os

    from lib.vision import ApiVisionExtractor

    from ..adapters.google_drive import GoogleDrive
    from ..adapters.merit import LiveMerit
    from ..adapters.postgres import PostgresRepository
    from ..admin import load_local_env
    from ..merit import MeritUnavailable

    load_local_env()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    cap = os.environ.get("WORKER_MAX_EXTRACTIONS_PER_PROJECT")
    try:
        merit = LiveMerit.from_env()
    except MeritUnavailable as e:
        logger.warning("Merit uploads disabled: %s", e)
        merit = None

    runs = run_all(
        PostgresRepository.from_env(),
        GoogleDrive.from_env(),
        ApiVisionExtractor(os.environ["ANTHROPIC_API_KEY"]),
        max_extractions_per_project=int(cap) if cap else None,
        merit=merit,
    )

    for r in runs:
        logger.info(
            "%s: extracted=%d failed=%d generated=%d approved=%d "
            "flagged=%d uploaded=%d upload_failed=%d errors=%d",
            r.name or r.project_id,
            r.extracted,
            r.extraction_failures,
            r.generated,
            r.approved,
            r.flagged,
            r.uploaded,
            r.upload_failures,
            len(r.errors),
        )
        for error in r.errors:
            logger.warning("%s: %s", r.name or r.project_id, error)

    # Non-zero only when nothing could run at all, so the scheduler surfaces a
    # broken deployment without paging on one stubborn photograph.
    return 1 if runs and all(not r.reconciled for r in runs) else 0


if __name__ == "__main__":
    raise SystemExit(drive_only() if sys.argv[1:] == ["drive"] else main())
