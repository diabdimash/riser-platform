"""Process now: the unattended pass, started by a person, for one project.

The same pass the hourly worker runs (``run.py``): find new photos, read
them, build sheets. Started from the dashboard when someone does not want to
wait for the hour. It runs in a background thread so the page answers at
once, and the dashboard shows how it is going.

At most one pass per project at a time in this process, so a double click or
two operators pressing the button together read nothing twice. The pass is
idempotent, so a run of the hourly worker overlapping this one costs at most
some duplicate reading, never a wrong record.

Merit uploads are not part of it: those follow approval, and an operator
uploads explicitly. ``merit=None`` keeps them out.

Status is held in memory: it describes this process's runs and is lost on
restart, which is fine — the audit trail records every request, and the
work itself is in the database.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime

from .run import run_project

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_RUNS: dict = {}  # project_id -> status dict

# Photos one pressing of the button may read: a folder of two thousand
# photos should not become one unbounded, unstoppable spend.
MAX_EXTRACTIONS = 40


class AlreadyRunning(Exception):
    pass


def status(project_id: str) -> dict | None:
    with _LOCK:
        run = _RUNS.get(project_id)
        return dict(run) if run else None


def start(
    repo,
    drive,
    extractor,
    project_id: str,
    operator_id: str,
    runner=None,
    background: bool = True,
    label: str = "Process now",
    detail: dict | None = None,
) -> dict:
    """Begin a pass for the project. Raises AlreadyRunning if one is going.

    ``runner`` is the work (the whole pass by default; the dashboard's bulk
    actions pass their own), ``label`` what the dashboard calls it.
    """
    runner = runner or run_project
    with _LOCK:
        current = _RUNS.get(project_id)
        if current and current["state"] == "running":
            raise AlreadyRunning(project_id)
        run = {
            "state": "running",
            "by": operator_id,
            "started_at": datetime.now(UTC),
            "finished_at": None,
            "summary": None,
            "label": label,
        }
        _RUNS[project_id] = run

    with repo.transaction():
        repo.add_audit(
            event="project.processing_requested",
            actor="operator",
            project_id=project_id,
            operator_id=operator_id,
            detail={"what": label, "max_extractions": MAX_EXTRACTIONS, **(detail or {})},
        )

    def work():
        try:
            result = runner(
                repo, drive, extractor, project_id, max_extractions=MAX_EXTRACTIONS, merit=None
            )
            summary = {
                "extracted": result.extracted,
                "extraction_failures": result.extraction_failures,
                "generated": result.generated,
                "errors": list(result.errors)[:10],
            }
            state = "done" if not result.errors else "done_with_errors"
        except Exception as e:  # pragma: no cover - logged
            logger.exception("processing failed for %s", project_id)
            summary, state = {"errors": [str(e)]}, "failed"
        with _LOCK:
            _RUNS[project_id] = {
                **run,
                "state": state,
                "summary": summary,
                "finished_at": datetime.now(UTC),
            }

    if background:
        threading.Thread(target=work, name=f"process-{project_id}", daemon=True).start()
    else:
        work()
    return status(project_id) or run


def reset() -> None:
    """Forget every run. For tests."""
    with _LOCK:
        _RUNS.clear()
