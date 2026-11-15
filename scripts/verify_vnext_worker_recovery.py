"""在隔離環境驗證匯出程序中斷、補派及 MinIO 到期回收。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import os
import signal
import subprocess
import sys
import tempfile
import time
import uuid

from botocore.exceptions import ClientError
from sqlalchemy import select

from apps.api.config import get_settings
from apps.api.db import SessionLocal
from apps.api.models import ExportJob, JobDispatch, PracticeSession, SwingSegment, User, Video
from apps.api.services.jobs import relay_job_dispatches, stage_dispatch
from apps.api.services.media_retention import expire_media
from apps.worker.tasks import run_export_job
from packages.analysis.probe import probe_video_file
from packages.storage.s3_client import S3StorageService, get_storage_service


def main() -> None:
    config = get_settings()
    if os.environ.get("GSL_ISOLATED_FAULT_TEST") != "1" or config.inline_worker_fallback:
        raise RuntimeError("測試只允許在明確設定的隔離佇列環境執行")
    if config.storage_provider != "s3":
        raise RuntimeError("回收驗收需使用隔離的 S3 相容儲存")
    source = Path(sys.argv[1])
    metadata = probe_video_file(source)
    storage = get_storage_service()
    storage.ensure_bucket()
    with SessionLocal.begin() as db:
        actor = User(email=f"{uuid.uuid4().hex}@fault.fixture", username="復原驗證", password_hash="unused", role="user")
        db.add(actor)
        db.flush()
        session = PracticeSession(owner_id=actor.id, title="復原驗證", date="2026-11-16")
        db.add(session)
        db.flush()
        key = f"raw/{actor.id}/{session.id}/workhorse.mov"
        storage.put_file(key, source, "video/quicktime")
        video = Video(
            owner_id=actor.id, session_id=session.id, original_name="workhorse.mov", storage_key=key,
            mime="video/quicktime", duration_ms=metadata.duration_ms, ingest_status="ready",
        )
        db.add(video)
        db.flush()
        segment = SwingSegment(
            owner_id=actor.id, video_id=video.id, sequence_no=1,
            start_ms=200, end_ms=min(15_000, metadata.duration_ms - 100),
        )
        db.add(segment)
        db.flush()
        export = ExportJob(
            owner_id=actor.id, video_ids=[video.id], segment_ids=[segment.id],
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        db.add(export)
        db.flush()
        job_id = export.id
        dispatch_id = stage_dispatch(db, "gsl-exports", run_export_job, job_id, timeout=180)
        assert dispatch_id
    worker = subprocess.Popen([sys.executable, "-m", "apps.worker.main"], start_new_session=True)
    try:
        relay_job_dispatches(dispatch_id)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            children = subprocess.run(
                ["ps", "-axo", "pid=,ppid="], check=True, capture_output=True, text=True
            ).stdout.splitlines()
            pids = [int(pid) for pid, parent in (line.split() for line in children) if int(parent) == worker.pid]
            with SessionLocal() as db:
                row = db.get(ExportJob, job_id)
                assert row is not None
                if row.state == "processing" and pids:
                    os.kill(pids[0], signal.SIGKILL)
                    print("已中途終止確由本測試啟動的匯出程序", flush=True)
                    break
            time.sleep(0.05)
        else:
            raise RuntimeError("未捕捉到處理中的 Workhorse")

        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            with SessionLocal() as db:
                result = db.get(ExportJob, job_id)
                assert result is not None
                if result.state == "failed":
                    raise RuntimeError(result.error_message)
                if result.state == "completed":
                    attempts = [row for row in db.scalars(select(JobDispatch).where(
                        JobDispatch.queue == "gsl-exports"
                    )) if row.arguments == [job_id]]
                    assert sorted(attempt.recoveries for attempt in attempts) == [0, 1]
                    assert result.storage_key and storage.head_object(result.storage_key)["size_bytes"] > 0
                    key = result.storage_key
                    with tempfile.TemporaryDirectory() as path:
                        rendered = storage.download_to_path(key, Path(path) / "recovered.mp4")
                        assert probe_video_file(rendered).duration_ms > 0
                    result.expires_at = datetime.now(UTC) - timedelta(seconds=1)
                    db.commit()
                    print("PASS：同一匯出工作完成，一次補派並保存可讀成品", flush=True)
                    break
            time.sleep(0.3)
        else:
            raise RuntimeError("復原超時")
        expire_media()
        deadline = time.monotonic() + 25
        minio = S3StorageService()
        while time.monotonic() < deadline:
            try:
                minio.head_object(key)
            except ClientError as error:
                if error.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
                    raise
                with SessionLocal() as db:
                    expired = db.get(ExportJob, job_id)
                    assert expired is not None and expired.state == "expired"
                print("PASS：到期匯出已撤銷，MinIO 物件已刪除", flush=True)
                return
            time.sleep(0.3)
        raise RuntimeError("等待物件回收超時")
    finally:
        worker.terminate()
        try:
            worker.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(worker.pid, signal.SIGKILL)
            worker.wait()


if __name__ == "__main__":
    main()
