import logging
from time import monotonic
from threading import Event, Thread

from redis import Redis
from rq import Queue, SpawnWorker

from apps.api.config import get_settings
from apps.api.services.job_recovery import reconcile_finished_dispatches
from apps.api.services.jobs import relay_job_dispatches
from apps.api.services.media_retention import expire_media


def main() -> None:
    """啟動 RQ Worker 監聽 gsl-analysis 與 gsl-exports 佇列。"""
    settings = get_settings()
    redis_conn = Redis.from_url(settings.redis_url)
    queues = [
        Queue("gsl-analysis", connection=redis_conn),
        Queue("gsl-exports", connection=redis_conn),
        Queue("gsl-tracer", connection=redis_conn),
        Queue("gsl-maintenance", connection=redis_conn),
    ]
    worker = SpawnWorker(queues, connection=redis_conn, maintenance_interval=30, job_monitoring_interval=10)
    stop = Event()

    def relay() -> None:
        next_cleanup = 0.0
        while not stop.is_set():
            try:
                if monotonic() >= next_cleanup:
                    expire_media()
                    next_cleanup = monotonic() + 300
                reconcile_finished_dispatches(redis_conn)
                relay_job_dispatches()
            except Exception:
                logging.getLogger(__name__).warning("尚未能補派資料庫中的工作，稍後重試。")
            stop.wait(3)

    dispatcher = Thread(target=relay, daemon=True)
    dispatcher.start()
    try:
        worker.work(with_scheduler=False)
    finally:
        stop.set()
        dispatcher.join(timeout=5)



if __name__ == "__main__":
    main()
