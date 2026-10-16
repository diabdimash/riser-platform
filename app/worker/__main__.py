"""``python -m app.worker``: the scheduled job."""

from __future__ import annotations

import logging

from .run import run_all

logger = logging.getLogger("app.worker")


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
    raise SystemExit(main())
