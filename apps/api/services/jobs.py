import logging
from collections.abc import Callable
from datetime import UTC, datetime
from threading import Thread
from typing import Any

from redis import Redis
from rq import Queue, Retry
from rq.exceptions import DuplicateJobError
from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.config import get_settings
from apps.api.db import SessionLocal
from apps.api.models import JobDispatch
from apps.api.services.job_recovery import run_dispatch

logger = logging.getLogger(__name__)


def stage_dispatch(
    db: Session, queue: str, operation: Callable[..., Any], *args: Any, timeout: int | None = None
) -> str | None:
    """將雲端派工意圖寫入呼叫端的同一筆交易。"""
    settings = get_settings()
    if settings.app_env != "production" and settings.inline_worker_fallback:
        return None
    dispatch = JobDispatch(
        queue=queue, operation=f"{operation.__module__}.{operation.__name__}",
        arguments=list(args), timeout=timeout or settings.rq_job_timeout_sec,
    )
    db.add(dispatch)
    db.flush()
    return dispatch.id


def relay_job_dispatches(dispatch_id: str | None = None) -> None:
    """把已提交的內容派到 RQ，並允許在 API 或 Redis 重啟後安全補派。"""
    settings = get_settings()
    with SessionLocal() as db, Redis.from_url(
        settings.redis_url, socket_connect_timeout=2, socket_timeout=3,
    ) as redis:
        query = select(JobDispatch).where(JobDispatch.dispatched_at.is_(None))
        if dispatch_id is not None:
            query = query.where(JobDispatch.id == dispatch_id)
        for record in db.scalars(query.order_by(JobDispatch.created_at).limit(20).with_for_update(skip_locked=True)):
            queue = Queue(record.queue, connection=redis)
            try:
                queue.enqueue_call(
                    run_dispatch, args=(record.id,), timeout=record.timeout,
                    result_ttl=86400, failure_ttl=604800,
                    job_id=f"gsl-{record.id}", unique=True,
                    retry=Retry(max=2) if record.queue == "gsl-maintenance" else None,
                )
            except DuplicateJobError:
                pass
            record.dispatched_at = datetime.now(UTC)
        db.commit()


def dispatch_job(
    operation: Callable[..., Any], *args: Any, dispatch_id: str | None, run_sync: bool = False
) -> str:
    if dispatch_id is not None:
        try:
            relay_job_dispatches(dispatch_id)
        except Exception:
            logger.warning("Redis 派工暫時不可用，將由 Worker 補派。")
        return f"gsl-{dispatch_id}"
    if run_sync:
        operation(*args)
    else:
        Thread(target=operation, args=args, daemon=True).start()
    return "inline"
