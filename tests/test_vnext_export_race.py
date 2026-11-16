"""在隔離 PostgreSQL、Redis、MinIO 以實際匯出 sidecar 驗證建單版本。"""

import hashlib
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from apps.api.auth import create_session_token
from apps.api.config import get_settings
from apps.api.db import SessionLocal
from apps.api.main import app
from apps.api.models import PracticeSession, SwingSegment, TracerExportJob, User, Video
from packages.storage.s3_client import get_storage_service


@pytest.mark.skipif(os.environ.get("GSL_EXPORT_RACE_E2E") != "1", reason="需隔離 PostgreSQL、Redis、MinIO 和獨立 Worker")
def test_ten_concurrent_anchor_edits_and_exports_keep_submission_snapshot(tmp_path: Path) -> None:
    config = get_settings()
    assert config.storage_provider == "s3" and not config.inline_worker_fallback
    assert config.database_url.startswith("postgresql")
    media = tmp_path / "matrix.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=608x608:r=30:d=2",
        "-c:v", "libx264", str(media),
    ], check=True)
    store = get_storage_service()
    assert store.ensure_bucket()
    with SessionLocal.begin() as db:
        actor = User(email=f"{uuid4().hex}@race.fixture", username="併發驗收", password_hash="unused")
        db.add(actor)
        db.flush()
        session = PracticeSession(owner_id=actor.id, title="匯出併發驗收", date="2026-11-16")
        db.add(session)
        db.flush()
        key = f"raw/{actor.id}/{session.id}/matrix.mp4"
        store.put_file(key, media, "video/mp4")
        video = Video(owner_id=actor.id, session_id=session.id, storage_key=key, original_name=media.name,
                      mime="video/mp4", size_bytes=media.stat().st_size, sha256=hashlib.sha256(media.read_bytes()).hexdigest(),
                      duration_ms=2000, width=608, height=608, fps_num=30, fps_den=1, ingest_status="ready")
        db.add(video)
        db.flush()
        swing = SwingSegment(owner_id=actor.id, video_id=video.id, sequence_no=1, start_ms=100, end_ms=1600)
        db.add(swing)
        db.flush()
        segment_id, token = swing.id, create_session_token(actor)

    auth = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        project = client.post("/api/tracer/projects", headers=auth, json={
            "segment_id": segment_id, "preset_id": "clean_analysis", "auto_analyze": False,
        }).raise_for_status().json()
        target = f"/api/tracer/projects/{project['id']}/anchors"
        first_anchor = client.put(target, headers=auth, json={
            "top_pts_us": 400_000, "recompute_tracks": False,
        }).raise_for_status().json()["anchors"]
        previous = first_anchor["revision"]
        anchors = {previous: first_anchor["top_pts_us"]}
        expectations = {}

        def send(method, path, payload, barrier):
            with TestClient(app) as connection:
                barrier.wait(10)
                return connection.request(method, path, headers=auth, json=payload).raise_for_status().json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            for number in range(1, 11):
                barrier = Barrier(2)
                edited = pool.submit(send, "PUT", target, {
                    "top_pts_us": round((12 + number) / 30 * 1_000_000), "recompute_tracks": False,
                }, barrier)
                submitted = pool.submit(send, "POST", "/api/tracer/exports", {
                    "project_id": project["id"], "fps": 30, "run_sync": False,
                }, barrier)
                export, anchor = submitted.result(timeout=15), edited.result(timeout=15)["anchors"]
                anchors[anchor["revision"]] = anchor["top_pts_us"]
                assert export["state"] == "queued"
                with SessionLocal() as db:
                    row = db.get(TracerExportJob, export["id"])
                    assert row and row.clip_snapshots_json and len(row.clip_snapshots_json) == 1
                    frozen = row.clip_snapshots_json[0]["anchor_revision"]
                    assert frozen in {previous, anchor["revision"]}
                    expectations[export["id"]] = anchors[frozen]
                previous = anchor["revision"]

        # 全部建單後再開 Worker，讓較早的工作確實與最新錨點不同。
        assert len(expectations) == 10 and any(pts != anchors[previous] for pts in expectations.values())
        with (tmp_path / "workers.log").open("w") as log:
            workers = [subprocess.Popen([sys.executable, "-m", "apps.worker.main"], stdout=log,
                                        stderr=subprocess.STDOUT) for _ in range(2)]
            try:
                pending = dict(expectations)
                deadline = time.monotonic() + 120
                while pending and time.monotonic() < deadline:
                    for export_id, expected_top in list(pending.items()):
                        path = f"/api/tracer/exports/{export_id}"
                        result = client.get(path, headers=auth).raise_for_status().json()
                        assert result["state"] != "failed", result["error_message"]
                        if result["state"] == "completed":
                            sidecar = client.get(f"{path}/sidecar", headers=auth).raise_for_status().json()
                            assert sidecar["anchors_pts_us"]["top_pts_us"] == expected_top
                            download = client.get(f"{path}/download", headers=auth).raise_for_status()
                            assert download.content[4:8] == b"ftyp" and len(download.content) > 1024
                            del pending[export_id]
                    if pending:
                        time.sleep(.3)
                assert not pending, f"仍有 {len(pending)} 筆匯出未完成"
            finally:
                for worker in workers:
                    worker.terminate()
                for worker in workers:
                    try:
                        worker.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        worker.kill()
                        worker.wait()
