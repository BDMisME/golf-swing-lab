"""接手已由 RQ 確認終止的工作。PostgreSQL 鎖阻擋仍存活的舊執行程序。"""

from datetime import UTC, datetime, timedelta
from hashlib import blake2b
from importlib import import_module
from typing import Any

from redis import Redis
from rq.exceptions import NoSuchJobError
from rq.job import Job, JobStatus
from sqlalchemy import select, text

from apps.api.db import SessionLocal, engine
from apps.api.models import AnalysisJob, ExportJob, JobDispatch, TracerExportJob, TracerJob, TracerProject

OPERATIONS: dict[str, tuple[Any, str, str]] = {
    "apps.worker.tasks.run_video_analysis_job": (AnalysisJob, "status", "running"),
    "apps.worker.tasks.run_export_job": (ExportJob, "state", "processing"),
    "apps.worker.tracer_tasks.run_tracer_analysis_job": (TracerJob, "state", "running"),
    "apps.worker.tracer_tasks.run_tracer_export_job": (TracerExportJob, "state", "running"),
}
MAINTENANCE_OPERATION = "apps.api.services.session_deletion.remove_session_artifacts"
TERMINAL = {JobStatus.FAILED, JobStatus.STOPPED, JobStatus.CANCELED, JobStatus.FINISHED}


def _lock_id(record: JobDispatch) -> int:
    value = f"{record.operation}:{record.arguments[0] if record.arguments else record.id}"
    return int.from_bytes(blake2b(value.encode(), digest_size=8).digest(), "big", signed=True)


def run_dispatch(dispatch_id: str) -> Any:
    with SessionLocal() as db:
        record = db.get(JobDispatch, dispatch_id)
        if record is None:
            return None
        lock_id = _lock_id(record)
    with engine.connect() as connection:
        postgres = connection.dialect.name == "postgresql"
        if postgres and not connection.scalar(text("select pg_try_advisory_lock(:key)"), {"key": lock_id}):
            raise RuntimeError("舊工作仍持有執行鎖")
        connection.commit()
        try:
            with SessionLocal() as db:
                row = db.get(JobDispatch, dispatch_id)
                if row is None or row.settled_at is not None:
                    return None
                operation, args = row.operation, list(row.arguments)
            if operation not in OPERATIONS and operation != MAINTENANCE_OPERATION:
                raise ValueError("未註冊的派工操作")
            module, name = operation.rsplit(".", 1)
            return getattr(import_module(module), name)(*args)
        finally:
            if postgres:
                connection.execute(text("select pg_advisory_unlock(:key)"), {"key": lock_id})
                connection.commit()


def reconcile_finished_dispatches(redis: Redis, *, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    with SessionLocal() as db:
        rows = db.scalars(
            select(JobDispatch)
            .where(JobDispatch.dispatched_at.is_not(None), JobDispatch.settled_at.is_(None))
            .order_by(JobDispatch.checked_at.asc().nulls_first(), JobDispatch.created_at)
            .limit(25).with_for_update(skip_locked=True)
        ).all()
        for record in rows:
            record.checked_at = now
            try:
                state = Job.fetch(f"gsl-{record.id}", connection=redis).get_status()
            except NoSuchJobError:
                sent = record.dispatched_at
                if sent is None or now < sent.replace(tzinfo=UTC) + timedelta(seconds=record.timeout + 120):
                    continue
                state = JobStatus.FAILED
            if state not in TERMINAL:
                continue
            if db.get_bind().dialect.name == "postgresql" and not db.scalar(
                text("select pg_try_advisory_xact_lock(:key)"), {"key": _lock_id(record)}
            ):
                continue
            spec = OPERATIONS.get(record.operation)
            if spec is None:
                record.settled_at = now
                if record.operation == MAINTENANCE_OPERATION and state in {JobStatus.FAILED, JobStatus.STOPPED} and record.recoveries < 2:
                    db.add(JobDispatch(
                        queue=record.queue, operation=record.operation, arguments=list(record.arguments),
                        timeout=record.timeout, recoveries=record.recoveries + 1,
                    ))
                continue
            model, attribute, running = spec
            item = db.get(model, str(record.arguments[0]), with_for_update=True)
            if item is None or getattr(item, attribute) not in {"queued", running}:
                record.settled_at = now
                continue
            if isinstance(item, AnalysisJob) and item.rq_job_id != f"gsl-{record.id}":
                record.settled_at = now
                continue

            record.settled_at = now
            retry = state != JobStatus.CANCELED and record.recoveries < 2
            if isinstance(item, AnalysisJob):
                retry = retry and item.attempt_count < item.max_attempts
            setattr(item, attribute, "queued" if retry else "failed")
            item.error_message = "工作中斷，已重新排隊" if retry else "工作中斷，已達自動復原上限"
            if isinstance(item, AnalysisJob):
                item.stage = item.status
                item.progress = 0
                item.error_code = None if retry else "WORKER_INTERRUPTED"
                item.finished_at = None if retry else now
            if isinstance(item, TracerJob):
                item.progress_pct = 0
                item.stage_message = item.error_message
                item.error_code = None if retry else "WORKER_INTERRUPTED"
                project = db.get(TracerProject, item.project_id)
                if project and project.status in {"queued", "analyzing"}:
                    project.status = item.state
            if retry:
                replacement = JobDispatch(
                    queue=record.queue, operation=record.operation, arguments=list(record.arguments),
                    timeout=record.timeout, recoveries=record.recoveries + 1,
                )
                db.add(replacement)
                db.flush()
                if isinstance(item, AnalysisJob):
                    item.rq_job_id = f"gsl-{replacement.id}"
        db.commit()
