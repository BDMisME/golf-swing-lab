import os

import pytest
from redis import Redis
from rq import Queue
from sqlalchemy import select

from apps.api.config import get_settings
from apps.api.db import SessionLocal
from apps.api.models import JobDispatch
from apps.api.services.jobs import relay_job_dispatches, stage_dispatch
from apps.worker.tasks import run_video_analysis_job


@pytest.mark.skipif(os.environ.get("GSL_POSTGRES_E2E") != "1", reason="需要隔離 PostgreSQL 與 Redis")
@pytest.mark.parametrize("attempt", range(1, 11))
def test_committed_work_survives_api_exit_before_enqueue(monkeypatch, attempt: int) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "inline_worker_fallback", False)
    queue_name = f"gsl-vnext-test-{attempt}"
    with SessionLocal() as db, Redis.from_url(settings.redis_url) as redis:
        dispatch_id = stage_dispatch(db, queue_name, run_video_analysis_job, "fixture-unused-job")
        assert dispatch_id
        db.commit()
        queue = Queue(queue_name, connection=redis)
        relay_id = f"gsl-{dispatch_id}"
        assert queue.fetch_job(relay_id) is None
        try:
            relay_job_dispatches(dispatch_id)
            relay_job_dispatches(dispatch_id)
            assert queue.get_job_ids().count(relay_id) == 1
            job = queue.fetch_job(relay_id)
            assert job is not None and job.args == (dispatch_id,)
            db.expire_all()
            recorded = db.scalar(select(JobDispatch).where(JobDispatch.id == dispatch_id))
            assert recorded is not None and recorded.dispatched_at is not None
        finally:
            job = queue.fetch_job(relay_id)
            if job:
                job.delete(remove_from_queue=True)
            record = db.get(JobDispatch, dispatch_id)
            if record:
                db.delete(record)
                db.commit()
