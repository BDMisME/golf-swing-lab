"""在隔離 PostgreSQL／Redis／MinIO 實測工作中斷、重送與處理成本。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from redis import Redis
from rq.job import Job, JobStatus
from sqlalchemy import select

from apps.api.auth import create_session_token
from apps.api.config import get_settings
from apps.api.db import SessionLocal
from apps.api.main import app
from apps.api.models import (
    AnalysisJob,
    ExportJob,
    JobDispatch,
    PracticeSession,
    SwingSegment,
    TracerExportJob,
    TracerJob,
    TracerProject,
    TracerTrackRevision,
    User,
    Video,
)
from apps.api.services.job_recovery import run_dispatch
from apps.api.services.jobs import relay_job_dispatches, stage_dispatch
from apps.api.services.tracer_exports import snapshot_tracer_clip
from apps.worker.tasks import run_export_job, run_video_analysis_job
from apps.worker.tracer_tasks import run_tracer_analysis_job, run_tracer_export_job
from packages.analysis.probe import probe_video_file
from packages.storage.s3_client import S3StorageService

MODELS = {
    "video-analysis": AnalysisJob,
    "tracer-analysis": TracerJob,
    "tracer-export": TracerExportJob,
    "export": ExportJob,
}


def seed_case(source: Path, kind: str, storage: S3StorageService) -> tuple[str, str, str, str | None, dict]:
    meta = probe_video_file(source)
    assert meta.duration_ms > 3000
    with source.open("rb") as media:
        sha = hashlib.file_digest(media, "sha256").hexdigest()
    sample = {"source_sha256": sha, "duration_ms": meta.duration_ms, "codec": meta.codec,
              "size_bytes": source.stat().st_size, "width": meta.width, "height": meta.height,
              "rate": [meta.fps_num, meta.fps_den]}
    with SessionLocal.begin() as db:
        actor = User(email=f"{uuid4().hex}@fault.fixture", username="工作復原驗證", password_hash="unused")
        db.add(actor)
        db.flush()
        practice = PracticeSession(owner_id=actor.id, title="工作復原驗證", date=datetime.now(UTC).date().isoformat())
        db.add(practice)
        db.flush()
        key = f"raw/{actor.id}/{practice.id}/fixture{source.suffix}"
        mime = "video/quicktime" if source.suffix.lower() == ".mov" else "video/mp4"
        storage.put_file(key, source, mime)
        video = Video(owner_id=actor.id, session_id=practice.id, original_name=f"fixture{source.suffix}",
                      storage_key=key, mime=mime, size_bytes=sample["size_bytes"], sha256=sha,
                      duration_ms=meta.duration_ms, width=meta.width, height=meta.height, rotation=meta.rotation,
                      fps_num=meta.fps_num, fps_den=meta.fps_den, codec=meta.codec, has_audio=meta.has_audio,
                      ingest_status="uploaded_pending_validation" if kind == "video-analysis" else "ready")
        db.add(video)
        db.flush()
        if kind == "video-analysis":
            analysis = AnalysisJob(owner_id=actor.id, video_id=video.id)
            db.add(analysis)
            db.flush()
            dispatch = stage_dispatch(db, "gsl-analysis", run_video_analysis_job, analysis.id)
            assert dispatch
            analysis.rq_job_id = f"gsl-{dispatch}"
            return analysis.id, dispatch, video.id, None, sample
        swing = SwingSegment(owner_id=actor.id, video_id=video.id, sequence_no=1, start_ms=200,
                             end_ms=min(9000, meta.duration_ms - 100))
        db.add(swing)
        db.flush()
        expiry = datetime.now(UTC) + timedelta(hours=1)
        if kind == "export":
            export = ExportJob(owner_id=actor.id, video_ids=[video.id], segment_ids=[swing.id], expires_at=expiry)
            db.add(export)
            db.flush()
            dispatch = stage_dispatch(db, "gsl-exports", run_export_job, export.id)
            assert dispatch
            return export.id, dispatch, video.id, None, sample
        segment_id, video_id, token = swing.id, video.id, create_session_token(actor)
    with TestClient(app) as client:
        resp = client.post("/api/tracer/projects", headers={"Authorization": f"Bearer {token}"},
                           json={"segment_id": segment_id, "preset_id": "clean_analysis", "auto_analyze": False})
        assert resp.is_success, resp.text
        project_id = resp.json()["id"]
    with SessionLocal.begin() as db:
        project = db.get(TracerProject, project_id)
        assert project is not None
        if kind == "tracer-analysis":
            tracer = TracerJob(owner_id=project.owner_id, project_id=project.id)
            db.add(tracer)
            db.flush()
            dispatch = stage_dispatch(db, "gsl-tracer", run_tracer_analysis_job, tracer.id, project.id, True, True)
            job_id = tracer.id
        else:
            output = TracerExportJob(owner_id=project.owner_id, project_id=project.id, project_ids_json=[project.id],
                                     segment_ids_json=[segment_id], fps=30, expires_at=expiry,
                                     clip_snapshots_json=[snapshot_tracer_clip(db, project, project.owner_id, {})])
            db.add(output)
            db.flush()
            dispatch = stage_dispatch(db, "gsl-tracer", run_tracer_export_job, output.id)
            job_id = output.id
        assert dispatch
        return job_id, dispatch, video_id, project_id, sample


def process_tree(worker_pid: int) -> tuple[list[int], int]:
    entries = [tuple(map(int, line.split())) for line in subprocess.check_output(
        ["ps", "-axo", "pid=,ppid=,rss="], text=True,
    ).splitlines()]
    children = [pid for pid, ppid, _ in entries if ppid == worker_pid]
    pids = {worker_pid}
    while True:
        more = {pid for pid, ppid, _ in entries if ppid in pids} - pids
        if not more:
            break
        pids.update(more)
    return children, sum(rss for pid, _, rss in entries if pid in pids) * 1024


def scratch_bytes(root: Path) -> int:
    size = 0
    for path in root.rglob("*"):
        try:
            if path.is_file():
                size += path.stat().st_size
        except FileNotFoundError:
            pass
    return size


def observed_state(row) -> tuple[str, str]:
    if isinstance(row, AnalysisJob):
        return row.status, row.stage
    if isinstance(row, TracerJob):
        return row.state, str(int(row.progress_pct))
    return row.state, row.state


def validated_output(db, row, video_id, project_id, storage: S3StorageService, work_dir: Path) -> dict:
    if isinstance(row, AnalysisJob):
        video = db.get(Video, video_id)
        assert video and video.ingest_status == "ready" and video.proxy_storage_key and video.proxy_map_storage_key
        segments = list(db.scalars(select(SwingSegment).where(SwingSegment.video_id == video_id)))
        keys = (video.proxy_storage_key, video.proxy_map_storage_key)
        assert all(storage.head_object(key)["size_bytes"] > 0 for key in keys)
        return {"segments": len(segments), "analysis_attempts": row.attempt_count, "proxy_and_pts": True}
    if isinstance(row, TracerJob):
        project = db.get(TracerProject, project_id)
        assert project and project.status in {"ready", "needs_review"}
        revisions = sorted((revision.track_type, revision.revision) for revision in db.scalars(
            select(TracerTrackRevision).where(TracerTrackRevision.project_id == project_id)
        ))
        assert revisions == [("ball", 1), ("club_head", 1)], revisions
        assert project.swing_status != "AUTO_TRACED" and project.shot_mode != "AUTO_OBSERVED"
        return {"revisions": revisions, "project_state": project.status, "swing": project.swing_status,
                "shot": project.shot_mode}
    key = row.storage_key if isinstance(row, ExportJob) else row.mp4_storage_key
    assert key
    rendered = storage.download_to_path(key, work_dir / "verified.mp4")
    assert probe_video_file(rendered).duration_ms > 0
    if isinstance(row, TracerExportJob):
        assert row.sidecar_storage_key
        sidecar = storage.download_to_path(row.sidecar_storage_key, work_dir / "verified.json")
        assert json.loads(sidecar.read_bytes())
    return {"export_bytes": rendered.stat().st_size, "sidecar": isinstance(row, TracerExportJob)}


def run_case(args) -> dict:
    config = get_settings()
    if (os.environ.get("GSL_ISOLATED_FAULT_TEST") != "1" or config.inline_worker_fallback
            or config.storage_provider != "s3" or not config.database_url.startswith("postgresql")):
        raise RuntimeError("需明確啟用隔離的 PostgreSQL／Redis／MinIO 驗收環境")
    storage = S3StorageService()
    assert storage.ensure_bucket()
    job_id, dispatch_id, video_id, project_id, sample = seed_case(args.source, args.job, storage)
    scratch = args.output.parent / f"{args.output.stem}-scratch"
    scratch.mkdir()
    model = MODELS[args.job]
    env = {**os.environ, "TMPDIR": str(scratch.resolve())}
    with args.output.with_suffix(".worker.log").open("w") as log, Redis.from_url(config.redis_url) as redis:
        worker = subprocess.Popen([sys.executable, "-m", "apps.worker.main"], env=env,
                                  stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            report = {"job": args.job, "media": sample, "interrupted_stage": None, "state_history": []}
            started, peak_rss, peak_scratch, first_proxy = time.monotonic(), 0, 0, None
            if args.interrupt is not None:
                relay_job_dispatches(dispatch_id)
            # 無中斷模式也讓 Worker 自行提領已提交但未派送的紀錄。
            while time.monotonic() - started < args.timeout:
                elapsed = time.monotonic() - started
                children, rss = process_tree(worker.pid)
                peak_rss, peak_scratch = max(peak_rss, rss), max(peak_scratch, scratch_bytes(scratch))
                with SessionLocal() as db:
                    row = db.get(model, job_id)
                    assert row is not None
                    state, stage = observed_state(row)
                    marker = [state, stage]
                    if not report["state_history"] or report["state_history"][-1]["state"] != marker:
                        report["state_history"].append({"state": marker, "seconds": round(elapsed, 3)})
                    if args.job == "video-analysis" and first_proxy is None:
                        video = db.get(Video, video_id)
                        if video and video.proxy_storage_key:
                            first_proxy = round(elapsed, 3)
                    if (args.interrupt is not None and report["interrupted_stage"] is None
                            and state in {"running", "processing"} and stage == args.interrupt and children):
                        assert len(children) == 1, children
                        os.kill(children[0], signal.SIGKILL)
                        report["interrupted_stage"] = stage
                    if state in {"failed", "cancelled"}:
                        raise RuntimeError(f"{state} / {row.error_message}")
                    if state == "completed":
                        break
                time.sleep(.06 if args.interrupt is not None else .35)
            else:
                raise RuntimeError(f"未到完成狀態，最後記錄為 {report['state_history'][-3:]}")
            assert report["interrupted_stage"] == args.interrupt, report
            if args.interrupt is not None:
                assert Job.fetch(f"gsl-{dispatch_id}", connection=redis).get_status() == JobStatus.FAILED
                # 已終結的第一次派工重送，會在入口被攔下。
                assert run_dispatch(dispatch_id) is None
            with SessionLocal() as db:
                row = db.get(model, job_id)
                assert row is not None
                dispatch = db.get(JobDispatch, dispatch_id)
                assert dispatch is not None
                histories = [item for item in db.scalars(select(JobDispatch).where(
                    JobDispatch.operation == dispatch.operation
                )) if item.arguments[0] == job_id]
                expected = [0, 1] if args.interrupt is not None else [0]
                assert sorted(item.recoveries for item in histories) == expected
                # 完成後重送最後一筆，工作領取和資料修訂仍應保持冪等。
                res = run_dispatch(max(histories, key=lambda item: item.recoveries).id)
                assert res is None or res.get("status") == "completed"
                output = validated_output(db, row, video_id, project_id, storage, args.output.parent)
            report.update(status="PASS", elapsed_seconds=round(elapsed, 3), first_proxy_seconds=first_proxy,
                          peak_worker_tree_rss_bytes=peak_rss, peak_sampled_tmp_logical_bytes=peak_scratch,
                          recoveries=len(expected) - 1, output=output)
            return report
        finally:
            worker.terminate()
            try:
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(worker.pid, signal.SIGKILL)
                worker.wait()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=MODELS)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--interrupt", help="資料庫實際報告的工作階段")
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = run_case(args)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(args.output)


if __name__ == "__main__":
    main()
