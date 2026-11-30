import hashlib
import json
import tempfile
import uuid
from dataclasses import asdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from redis import Redis
from sqlalchemy import desc, select, text
from sqlalchemy.orm import Session, selectinload

from apps.api.auth import (
    APIError,
    ensure_default_admin,
    get_current_user,
    verify_owner,
)
from apps.api.config import get_settings
from apps.api.db import Base, SessionLocal, engine, get_db
from apps.api.models import (
    AnalysisFeedback,
    AnalysisJob,
    AuditEvent,
    ExportJob,
    Favorite,
    PoseArtifact,
    PracticeSession,
    SwingEvent,
    SwingMetric,
    SwingScore,
    SwingSegment,
    TracerExportJob,
    TracerProject,
    TracerTrackRevision,
    User,
    UserSetting,
    Video,
    ReferenceSwing,
)
from apps.api.routers.auth import router as auth_router
from apps.api.routers.audit import router as audit_router
from apps.api.routers.reference_swings import router as reference_swings_router
from apps.api.routers.swing_media import router as swing_media_router
from apps.api.routers.tracer_studio import router as tracer_studio_router
from apps.api.routers.uploads import router as uploads_router
from packages.analysis.posture_comparison import compute_quantitative_posture_comparison
from apps.api.schemas import (
    CreateExportRequest,
    CreateManualSwingRequest,
    CreateSessionRequest,
    FavoriteToggleRequest,
    PatchSwingRequest,
    UpdateSettingsRequest,
)
from apps.api.services.jobs import dispatch_job, stage_dispatch
from apps.api.services.personal_tempo import club_tempo_ratios, lock_tempo_session, refresh_session_tempo, rescore_segment, scoring_tempo_sample
from packages.analysis.tempo import TempoSample
from apps.api.services.media import stream_media
from apps.api.services.media_retention import export_expiry, require_unexpired, seconds_until_expiry, visible_export_state
from apps.api.services.session_deletion import collect_session_artifacts, remove_session_artifacts
from apps.worker.tasks import run_export_job, run_video_analysis_job
from packages.analysis.coach import (
    ActionDifference,
    GeminiCoachProvider,
    GolfCoachProvider,
    OpenAICompatibleCoachProvider,
    RuleBasedCoachProvider,
    coaching_eligible,
    compute_swing_action_differences,
    generate_deep_vision_insight,
)
from packages.analysis.detection.scanner import CoarseToFineDetector
from packages.analysis.scoring.engine import (
    DEFAULT_WEIGHTS,
    compute_swing_score,
    rank_session_swings,
)
from packages.storage.s3_client import get_storage_service

_COACH_REPORT_CACHE: dict[str, dict[str, Any]] = {}


def utcnow() -> datetime:
    return datetime.now(UTC)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    get_settings().validate_security_posture()
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        ensure_default_admin(db)
    try:
        get_storage_service().ensure_bucket()
    except Exception:
        pass
    yield


app = FastAPI(
    title="Golf Swing Lab API",
    version="1.0.0",
    description="AI 高爾夫 DTL 練習場長影片自動切球、2D 骨架分析、可解釋評分與 MP4 匯出 API",
    lifespan=lifespan,
)

settings_init = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings_init.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["ETag", "Content-Range", "Accept-Ranges", "Content-Length", "X-Request-Id", "X-GSL-Media-Source"],
)

app.include_router(auth_router)
app.include_router(audit_router)
app.include_router(reference_swings_router)
app.include_router(tracer_studio_router)
app.include_router(swing_media_router)
app.include_router(uploads_router)



@app.middleware("http")
async def request_id_middleware(request: Request, call_next: Any) -> Response:
    req_id = request.headers.get("X-Request-Id") or f"req_{uuid.uuid4().hex[:16]}"
    request.state.request_id = req_id
    response: Response = await call_next(request)
    response.headers["X-Request-Id"] = req_id
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "private, no-store"
    return response


@app.exception_handler(APIError)
async def api_error_handler(request: Request, exc: APIError) -> JSONResponse:
    req_id = getattr(request.state, "request_id", f"req_{uuid.uuid4().hex[:16]}")
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "code": exc.code,
            "message": exc.message,
            "details": exc.details,
            "request_id": req_id,
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    req_id = getattr(request.state, "request_id", f"req_{uuid.uuid4().hex[:16]}")
    return JSONResponse(
        status_code=422,
        content={
            "code": "VALIDATION_ERROR",
            "message": "請求參數格式不正確",
            "details": {"errors": exc.errors()},
            "request_id": req_id,
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, _exc: Exception) -> JSONResponse:
    req_id = getattr(request.state, "request_id", f"req_{uuid.uuid4().hex[:16]}")
    return JSONResponse(
        status_code=500,
        content={
            "code": "INTERNAL_SERVER_ERROR",
            "message": "伺服器內部發生未預期錯誤，請稍後再試",
            "details": {},
            "request_id": req_id,
        },
    )


# ============================================================================
# 1. Health & Readiness
# ============================================================================


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    s = get_settings()
    return {
        "status": "ok",
        "service": "gsl-api",
        "version": "1.0.0",
        "analysis_model_version": s.analysis_model_version,
        "scoring_version": s.scoring_version,
    }


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)) -> JSONResponse:
    s = get_settings()
    checks: dict[str, bool] = {"postgres": False, "redis": False, "storage": False}
    try:
        db.execute(text("SELECT 1"))
        checks["postgres"] = True
    except Exception:
        checks["postgres"] = False

    try:
        r = Redis.from_url(s.redis_url, socket_connect_timeout=2)
        checks["redis"] = bool(r.ping())
    except Exception:
        checks["redis"] = False

    try:
        checks["storage"] = get_storage_service().check_health()
    except Exception:
        checks["storage"] = False

    all_ok = all(checks.values())
    return JSONResponse(
        status_code=200 if all_ok else 503,
        content={"status": "ready" if all_ok else "degraded", "checks": checks},
    )


# ============================================================================
# 2. Authentication
# ============================================================================


# ============================================================================
# 3. Practice Sessions
# ============================================================================


def _segment_eligible(seg: SwingSegment, quality: dict[str, Any] | None) -> bool:
    return coaching_eligible({"label": seg.label, "review_status": seg.review_status,
                              "review_flags": seg.review_flags_json, "quality_metadata": quality})


def _serialize_session(db: Session, sess: PracticeSession) -> dict[str, Any]:
    videos = db.scalars(
        select(Video).where(Video.session_id == sess.id).order_by(Video.created_at.asc())
    ).all()
    video_ids = [v.id for v in videos]
    segments: list[SwingSegment] = []
    if video_ids:
        segments = list(
            db.scalars(
                select(SwingSegment)
                .options(selectinload(SwingSegment.pose_artifact))
                .where(SwingSegment.video_id.in_(video_ids))
                .order_by(SwingSegment.start_ms.asc())
            ).all()
        )
    valid_segments = [s for s in segments if s.label == "valid_swing" and s.review_status != "rejected"]
    eligible_ids = [seg.id for seg in valid_segments
                    if _segment_eligible(seg, seg.pose_artifact.quality_metadata if seg.pose_artifact else {})]
    scores: list[float] = []
    versions: set[str] = set()
    seen: set[str] = set()
    if eligible_ids:
        for score in db.scalars(select(SwingScore).where(SwingScore.segment_id.in_(eligible_ids))
                                .order_by(desc(SwingScore.computed_at), desc(SwingScore.id))):
            if score.segment_id in seen:
                continue
            seen.add(score.segment_id)
            if score.overall_nullable is not None and score.coverage >= 0.70:
                scores.append(score.overall_nullable)
                versions.add(score.score_version)
    avg_score = round(sum(scores) / len(scores), 1) if scores and len(versions) == 1 else None
    best_score = max(scores) if scores and len(versions) == 1 else None
    needs_review_count = sum(1 for s in segments if s.review_status == "needs_review")

    video_items: list[dict[str, Any]] = []
    for v in videos:
        latest_job = db.scalar(
            select(AnalysisJob)
            .where(AnalysisJob.video_id == v.id)
            .order_by(desc(AnalysisJob.created_at))
        )
        video_items.append(
            {
                "id": v.id,
                "original_name": v.original_name,
                "mime": v.mime,
                "size_bytes": v.size_bytes,
                "duration_ms": v.duration_ms,
                "width": v.width,
                "height": v.height,
                "rotation": v.rotation,
                "fps": round(v.fps_num / max(1, v.fps_den), 2),
                "is_vfr": v.is_vfr,
                "codec": v.codec,
                "ingest_status": v.ingest_status,
                "quality_flags": v.quality_flags_json,
                "latest_job": {
                    "id": latest_job.id,
                    "status": latest_job.status,
                    "stage": latest_job.stage,
                    "progress": latest_job.progress,
                    "progress_pct": latest_job.progress,
                    "message": (latest_job.logs_json[-1].get("message", "") if latest_job.logs_json else ""),
                    "error_code": latest_job.error_code,
                    "error_message": latest_job.error_message,
                }
                if latest_job
                else None,
            }
        )

    return {
        "id": sess.id,
        "owner_id": sess.owner_id,
        "title": sess.title,
        "date": sess.date,
        "club": sess.club,
        "handedness": sess.handedness,
        "camera_angle": sess.camera_angle,
        "notes": sess.notes,
        "status": sess.status,
        "created_at": sess.created_at.isoformat(),
        "video_count": len(videos),
        "total_swings": len(segments),
        "swing_count": len(segments),
        "valid_swings": len(valid_segments),
        "needs_review_count": needs_review_count,
        "average_score": avg_score,
        "average_overall_score": avg_score,
        "best_score": best_score,
        "score_versions": sorted(versions),
        "videos": video_items,
    }


@app.get("/api/sessions")
def list_sessions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rows = db.scalars(
        select(PracticeSession)
        .where(PracticeSession.owner_id == current_user.id)
        .order_by(desc(PracticeSession.created_at))
    ).all()
    items = [_serialize_session(db, r) for r in rows]
    return {"items": items, "total": len(items)}


@app.post("/api/sessions", status_code=201)
def create_session(
    payload: CreateSessionRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if payload.camera_angle.upper() != "DTL":
        raise APIError(
            400,
            "UNSUPPORTED_CAMERA_ANGLE",
            "初版僅支援後方視角（Down-the-Line, DTL）練習影片分析",
        )
    sess = PracticeSession(
        owner_id=current_user.id,
        title=payload.title.strip(),
        date=payload.date.strip(),
        club=payload.club.strip(),
        handedness=payload.handedness,
        camera_angle="DTL",
        notes=payload.notes.strip(),
        status="active",
    )
    db.add(sess)
    db.commit()
    db.refresh(sess)
    return _serialize_session(db, sess)


@app.get("/api/sessions/{session_id}")
def get_session_detail(
    session_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    sess = db.get(PracticeSession, session_id)
    if not sess:
        raise APIError(404, "SESSION_NOT_FOUND", "找不到指定的練習場次")
    verify_owner(db, current_user, sess.owner_id, "practice_session", sess.id)
    return _serialize_session(db, sess)


@app.delete("/api/sessions/{session_id}")
def delete_session(
    session_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    sess = db.get(PracticeSession, session_id, with_for_update=True)
    if not sess:
        raise APIError(404, "SESSION_NOT_FOUND", "找不到指定的練習場次")
    verify_owner(db, current_user, sess.owner_id, "practice_session", sess.id)
    keys, uploads = collect_session_artifacts(db, sess)
    pending = stage_dispatch(db, "gsl-maintenance", remove_session_artifacts, keys, uploads) if keys or uploads else None
    db.delete(sess)
    db.commit()
    if keys or uploads:
        dispatch_job(remove_session_artifacts, keys, uploads, dispatch_id=pending)
    return {"status": "deleted", "session_id": session_id}


# ============================================================================
# 5. Videos & Protected HTTP Range Streaming
# ============================================================================


@app.get("/api/videos/{video_id}")
def get_video_info(
    video_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    video = db.get(Video, video_id)
    if not video:
        raise APIError(404, "VIDEO_NOT_FOUND", "找不到指定的影片")
    verify_owner(db, current_user, video.owner_id, "video", video.id)

    storage = get_storage_service()
    play_key = video.proxy_storage_key or video.storage_key
    presigned_url = (
        None if video.ingest_status in {"uploading", "uploaded_pending_validation", "corrupt", "rejected_duration", "aborted", "expired"}
        else storage.generate_presigned_get_url(play_key)
    )

    return {
        "id": video.id,
        "session_id": video.session_id,
        "original_name": video.original_name,
        "mime": video.mime,
        "size_bytes": video.size_bytes,
        "duration_ms": video.duration_ms,
        "width": video.width,
        "height": video.height,
        "rotation": video.rotation,
        "fps": round(video.fps_num / max(1, video.fps_den), 2),
        "is_vfr": video.is_vfr,
        "codec": video.codec,
        "has_audio": video.has_audio,
        "ingest_status": video.ingest_status,
        "quality_flags": video.quality_flags_json,
        "stream_url": f"/api/videos/{video.id}/stream",
        "presigned_url": presigned_url,
    }


@app.get("/api/videos/{video_id}/stream")
def stream_video(
    video_id: str,
    request: Request,
    source: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """支援 iPhone Safari HTTP Range (206 Partial Content) 的受權限保護串流端點。"""
    video = db.get(Video, video_id)
    if not video:
        raise APIError(404, "VIDEO_NOT_FOUND", "找不到指定的影片")
    verify_owner(db, current_user, video.owner_id, "video", video.id)

    if video.ingest_status in {"uploading", "uploaded_pending_validation", "corrupt", "rejected_duration", "aborted", "expired"}:
        raise APIError(409, "MEDIA_NOT_READY", "原片尚未通過驗證")
    storage = get_storage_service()
    if source == "original":
        # P1-C: Studio 專用 source=original 嚴格 original-only，絕不自動 fallback 到 proxy
        candidates = [video.storage_key] if video.storage_key else []
    elif source == "proxy":
        candidates = [video.proxy_storage_key] if video.proxy_storage_key else []
    else:
        # 預設播放器優先讀取 proxy，fallback 到原片
        candidates = [k for k in [video.proxy_storage_key, video.storage_key] if k]

    head = None
    target_key = None
    for k in candidates:
        try:
            head = storage.head_object(k)
            target_key = k
            break
        except Exception:
            continue

    if not head or not target_key:
        if source == "original":
            raise APIError(404, "ORIGINAL_VIDEO_NOT_FOUND", "找不到高解析原始影片檔案，無法提供原片串流")
        raise APIError(404, "STORAGE_OBJECT_NOT_FOUND", "物件儲存中找不到影片檔案，可能伺服器重新啟動中")

    return stream_media(
        storage, target_key, int(head["size_bytes"]),
        str(head.get("content_type") or "video/mp4"), request.headers.get("range"),
        media_source="original" if target_key == video.storage_key else "proxy",
    )


def _authorize_storage_key(db: Session, current_user: User, key: str) -> None:
    clean_key = key.strip("/")
    if not clean_key or "\x00" in clean_key or ".." in Path(clean_key).parts:
        raise APIError(400, "INVALID_STORAGE_KEY", "無效的儲存物件鍵值")

    parts = clean_key.split("/")
    prefix = parts[0]

    if prefix == "references" and db.scalar(
        select(ReferenceSwing.id).where(ReferenceSwing.storage_key.in_([key, clean_key])).limit(1)
    ):
        return

    if prefix == "tracer" and len(parts) >= 3 and parts[1] == "tracks":
        project = db.scalar(
            select(TracerProject).join(TracerTrackRevision).where(
                TracerProject.id == parts[2], TracerTrackRevision.storage_key.in_([key, clean_key]),
            )
        )
        if project is not None:
            verify_owner(db, current_user, project.owner_id, "tracer_project", project.id)
            return

    vid = db.scalar(
        select(Video).where(
            (Video.storage_key == key)
            | (Video.proxy_storage_key == key)
            | (Video.thumbnail_storage_key == key)
            | (Video.storage_key == clean_key)
            | (Video.proxy_storage_key == clean_key)
            | (Video.thumbnail_storage_key == clean_key)
        )
    )
    if vid is not None:
        verify_owner(db, current_user, vid.owner_id, "video", vid.id)
        if vid.ingest_status in {"uploading", "uploaded_pending_validation", "corrupt", "rejected_duration", "aborted", "expired"}:
            raise APIError(409, "MEDIA_NOT_READY", "原片尚未通過驗證")
        return

    exp = db.scalar(
        select(ExportJob).where(ExportJob.storage_key.in_([key, clean_key]), ExportJob.state == "completed")
    )
    if exp is not None:
        verify_owner(db, current_user, exp.owner_id, "export", exp.id)
        require_unexpired(exp.expires_at)
        return

    texp = db.scalar(
        select(TracerExportJob).where(
            (TracerExportJob.mp4_storage_key == key)
            | (TracerExportJob.sidecar_storage_key == key)
            | (TracerExportJob.mp4_storage_key == clean_key)
            | (TracerExportJob.sidecar_storage_key == clean_key)
        )
    )
    if texp is not None and texp.state == "completed":
        verify_owner(db, current_user, texp.owner_id, "tracer_export", texp.id)
        require_unexpired(texp.expires_at)
        return

    raise APIError(403, "RESOURCE_FORBIDDEN", "您沒有權限存取此儲存物件")


@app.get("/api/storage/file")
def get_storage_file(
    key: str = Query(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    _authorize_storage_key(db, current_user, key)
    storage = get_storage_service()
    try:
        head = storage.head_object(key)
        obj = storage.get_object_range(key)
        return StreamingResponse(
            obj["body"].iter_chunks(chunk_size=256 * 1024),
            media_type=head.get("content_type", "application/octet-stream"),
        )
    except Exception as exc:
        raise APIError(404, "STORAGE_FILE_NOT_FOUND", "找不到指定儲存物件") from exc


# ============================================================================
# 6. Background Jobs (Enqueue / Status / Retry / Cancel)
# ============================================================================


@app.post("/api/videos/{video_id}/analyze")
def enqueue_video_analysis(
    video_id: str,
    force: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """冪等排入背景分析任務：若該影片已有 queued 或活躍 running 任務且未指定 force，直接回傳既有 Job。"""
    video = db.get(Video, video_id, with_for_update=True)
    if not video:
        raise APIError(404, "VIDEO_NOT_FOUND", "找不到指定的影片")
    verify_owner(db, current_user, video.owner_id, "video", video.id)

    if video.ingest_status in {"uploading", "corrupt", "rejected_duration", "aborted", "expired"}:
        raise APIError(409, "VIDEO_NOT_READY", "原片尚未成功驗證")
    if force and db.scalar(select(AnalysisJob.id).where(
        AnalysisJob.video_id == video.id, AnalysisJob.status.in_(["queued", "running"])
    ).limit(1)):
        raise APIError(409, "ANALYSIS_IN_PROGRESS", "目前已有分析工作")
    if not force:
        existing_job = db.scalar(
            select(AnalysisJob)
            .where(
                AnalysisJob.video_id == video.id,
                AnalysisJob.status.in_(["queued", "running", "completed"]),
            )
            .order_by(desc(AnalysisJob.created_at))
        )
        if existing_job:
            return {
                "job_id": existing_job.id, "video_id": video.id,
                "status": existing_job.status, "stage": existing_job.stage,
                "progress": existing_job.progress, "idempotent_reused": True,
            }

    s = get_settings()
    job = AnalysisJob(
        owner_id=current_user.id,
        video_id=video.id,
        status="queued",
        stage="queued",
        progress=0,
        attempt_count=0,
        max_attempts=3,
        analysis_version=s.analysis_model_version,
        logs_json=[
            {
                "timestamp": utcnow().isoformat(),
                "stage": "queued",
                "progress": 0,
                "message": "分析任務已排入佇列",
            }
        ],
    )
    db.add(job)
    db.flush()
    pending = stage_dispatch(db, "gsl-analysis", run_video_analysis_job, job.id)
    job.rq_job_id = f"gsl-{pending}" if pending else "inline"
    db.commit()
    db.refresh(job)

    try:
        dispatch_job(run_video_analysis_job, job.id, dispatch_id=pending)
    except Exception:
        job.status = "failed"
        job.error_code = "QUEUE_UNAVAILABLE"
        job.error_message = "無法派送分析，請稍後重試"
    db.commit()

    return {
        "job_id": job.id,
        "video_id": video.id,
        "status": job.status,
        "stage": job.stage,
        "progress": job.progress,
        "idempotent_reused": False,
    }


@app.get("/api/jobs/{job_id}")
def get_job_status(
    job_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    job = db.get(AnalysisJob, job_id)
    if not job:
        raise APIError(404, "JOB_NOT_FOUND", "找不到指定的背景任務")
    verify_owner(db, current_user, job.owner_id, "analysis_job", job.id)

    is_stale = False
    if job.status == "running" and job.heartbeat_at is not None:
        hb = job.heartbeat_at if job.heartbeat_at.tzinfo else job.heartbeat_at.replace(tzinfo=UTC)
        if (utcnow() - hb).total_seconds() > 180:
            is_stale = True

    return {
        "id": job.id,
        "video_id": job.video_id,
        "status": job.status,
        "stage": job.stage,
        "progress": job.progress,
        "attempt_count": job.attempt_count,
        "max_attempts": job.max_attempts,
        "error_code": job.error_code,
        "error_message": job.error_message,
        "analysis_version": job.analysis_version,
        "is_stale": is_stale,
        "logs": job.logs_json,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "heartbeat_at": job.heartbeat_at.isoformat() if job.heartbeat_at else None,
    }


@app.post("/api/jobs/{job_id}/retry")
def retry_job(
    job_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    job = db.get(AnalysisJob, job_id, with_for_update=True)
    if not job:
        raise APIError(404, "JOB_NOT_FOUND", "找不到指定的背景任務")
    verify_owner(db, current_user, job.owner_id, "analysis_job", job.id)

    if job.attempt_count >= job.max_attempts:
        raise APIError(
            400,
            "JOB_MAX_RETRIES_EXCEEDED",
            f"此任務已達最大重試次數上限 ({job.max_attempts} 次)",
        )

    if job.status not in ("failed", "cancelled"):
        raise APIError(400, "JOB_NOT_RETRYABLE", f"目前狀態 ({job.status}) 無需重試")

    job.status = "queued"
    job.stage = "queued"
    job.progress = 0
    job.error_code = None
    job.error_message = None
    logs = list(job.logs_json or [])
    logs.append(
        {
            "timestamp": utcnow().isoformat(),
            "stage": "queued",
            "progress": 0,
            "message": f"使用者觸發安全重試 (目前累計嘗試 {job.attempt_count}/{job.max_attempts})",
        }
    )
    job.logs_json = logs
    pending = stage_dispatch(db, "gsl-analysis", run_video_analysis_job, job.id)
    job.rq_job_id = f"gsl-{pending}" if pending else "inline"
    db.commit()

    try:
        dispatch_job(run_video_analysis_job, job.id, dispatch_id=pending)
    except Exception:
        job.status = "failed"
        job.error_code = "QUEUE_UNAVAILABLE"
        job.error_message = "無法派送分析，請稍後重試"
    db.commit()

    return {
        "id": job.id,
        "status": job.status,
        "attempt_count": job.attempt_count,
        "max_attempts": job.max_attempts,
    }


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(
    job_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    job = db.get(AnalysisJob, job_id, with_for_update=True)
    if not job:
        raise APIError(404, "JOB_NOT_FOUND", "找不到指定的背景任務")
    verify_owner(db, current_user, job.owner_id, "analysis_job", job.id)

    if job.status == "completed":
        raise APIError(400, "JOB_ALREADY_COMPLETED", "已完成的任務無法取消")

    job.status = "cancelled"
    job.stage = "cancelled"
    job.finished_at = utcnow()
    logs = list(job.logs_json or [])
    logs.append(
        {
            "timestamp": utcnow().isoformat(),
            "stage": "cancelled",
            "progress": job.progress,
            "message": "使用者手動取消分析任務",
        }
    )
    job.logs_json = logs
    db.commit()
    return {"id": job.id, "status": "cancelled"}


# ============================================================================
# 7. Swing Segments, Events, Pose, Metrics & Manual Calibration
# ============================================================================


def _serialize_segment(db: Session, seg: SwingSegment, include_detail: bool = False) -> dict[str, Any]:
    events = db.scalars(
        select(SwingEvent).where(SwingEvent.segment_id == seg.id).order_by(SwingEvent.time_ms.asc())
    ).all()
    metrics = db.scalars(select(SwingMetric).where(SwingMetric.segment_id == seg.id)).all()
    score = db.scalar(
        select(SwingScore)
        .where(SwingScore.segment_id == seg.id)
        .order_by(desc(SwingScore.computed_at), desc(SwingScore.id))
    )
    artifact = db.scalar(select(PoseArtifact).where(PoseArtifact.segment_id == seg.id))
    feedbacks = db.scalars(
        select(AnalysisFeedback)
        .where(AnalysisFeedback.segment_id == seg.id)
        .order_by(desc(AnalysisFeedback.created_at))
    ).all()

    event_map = {e.event_name: e.time_ms for e in events}

    video_row = db.get(Video, seg.video_id)
    coded_w = video_row.width if video_row else 0
    coded_h = video_row.height if video_row else 0
    vrot = (video_row.rotation or 0) if video_row else 0

    if vrot in (90, 270, -90, -270) and coded_w > 0 and coded_h > 0:
        disp_w, disp_h = coded_h, coded_w
    else:
        disp_w, disp_h = coded_w, coded_h
    aspect_val = round(disp_w / disp_h, 4) if (disp_w > 0 and disp_h > 0) else None

    cov_val = score.coverage if score else 0.0
    q_meta = (artifact.quality_metadata if artifact and artifact.quality_metadata else {}) or {}
    is_unreliable = not _segment_eligible(seg, q_meta)
    if is_unreliable:
        score = None
        cov_val = 0.0
    base: dict[str, Any] = {
        "id": seg.id,
        "video_id": seg.video_id,
        "session_id": video_row.session_id if video_row else "",
        "coded_width": coded_w,
        "coded_height": coded_h,
        "display_width": disp_w,
        "display_height": disp_h,
        "display_aspect_ratio": aspect_val,
        "is_display_dimensions": True,
        "video_width": disp_w,
        "video_height": disp_h,
        "video_rotation": vrot,
        "aspect_ratio": aspect_val,
        "sequence_no": seg.sequence_no,
        "start_ms": seg.start_ms,
        "end_ms": seg.end_ms,
        "duration_ms": max(0, seg.end_ms - seg.start_ms),
        "label": seg.label,
        "ball_strike_status": seg.ball_strike_status,
        "confidence": seg.confidence,
        "review_status": seg.review_status,
        "review_flags": seg.review_flags_json,
        "unreliable_for_ranking": is_unreliable,
        "quality_metadata": q_meta,
        "version": seg.version,
        "model_version": seg.version,
        "manual_override": seg.manual_override,
        "notes": seg.notes,
        "top_time_ms": event_map.get("top"),
        "impact_time_ms": event_map.get("impact_estimated"),
        "finish_time_ms": event_map.get("finish"),
        "overall_score": score.overall_nullable if score and score.coverage >= 0.70 else None,
        "ig_visual_score": score.ig_visual_score if score else None,
        "partial_score": score.partial_score if score else True,
        "coverage": cov_val,
        "coverage_ratio": cov_val,
        "score_version": score.score_version if score else "",
        "score_explanation": "事件或影像品質待確認，請先核對關鍵影格。" if is_unreliable else (score.explanation if score else ""),
        "subscores": score.subscores_json if score else {},
        "ball_trajectory": (
            q_meta.get("ball_trajectory", [])
            if q_meta
            else []
        ),

        "events": [
            {
                "id": e.id,
                "event_name": e.event_name,
                "time_ms": e.time_ms,
                "confidence": e.confidence,
                "detection_source": e.detection_source,
                "model_version": e.model_version,
                "rationale": e.rationale,
            }
            for e in events
        ],
        "metrics": [
            {
                "id": m.id,
                "metric_key": m.metric_key,
                "value": m.value,
                "unit": m.unit,
                "confidence": m.confidence,
                "source": m.source,
                "observability": m.observability,
            }
            for m in metrics
        ],
        "action_differences": [
            d.model_dump()
            for d in (compute_swing_action_differences(
                subscores=score.subscores_json if score else {},
                events=[{"event_name": e.event_name, "time_ms": e.time_ms, "confidence": e.confidence} for e in events],
                metrics=[{"metric_key": m.metric_key, "value": m.value} for m in metrics],
            ) if not is_unreliable and seg.label == "valid_swing" else [])
        ],
    }

    if include_detail:
        kf_list = artifact.keyframes_json if artifact else []
        q_meta = (artifact.quality_metadata if artifact and artifact.quality_metadata else {}) or {}
        base["ball_trajectory"] = q_meta.get("ball_trajectory", [])
        base["keyframes"] = kf_list
        base["pose_artifact"] = {
            "quality_metadata": q_meta,
            "keyframes": kf_list,
        }
        base["feedback_history"] = [
            {
                "id": f.id,
                "category": f.category,
                "before": f.before_json,
                "after": f.after_json,
                "note": f.note,
                "created_at": f.created_at.isoformat(),
            }
            for f in feedbacks
        ]
    return base


@app.get("/api/videos/{video_id}/swings")
def list_video_swings(
    video_id: str,
    cursor: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    label: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    video = db.get(Video, video_id)
    if not video:
        raise APIError(404, "VIDEO_NOT_FOUND", "找不到指定的影片")
    verify_owner(db, current_user, video.owner_id, "video", video.id)

    stmt = (
        select(SwingSegment)
        .where(SwingSegment.video_id == video.id, SwingSegment.start_ms >= cursor)
        .order_by(SwingSegment.start_ms.asc())
        .limit(limit + 1)
    )
    if label:
        stmt = stmt.where(SwingSegment.label == label)

    rows = list(db.scalars(stmt).all())
    next_cursor: int | None = None
    if len(rows) > limit:
        next_cursor = rows[limit].start_ms
        rows = rows[:limit]

    return {
        "video_id": video.id,
        "items": [_serialize_segment(db, r, include_detail=False) for r in rows],
        "next_cursor": next_cursor,
    }


def _reanalyze_segment_in_place(db: Session, video: Video, seg: SwingSegment) -> None:
    """當使用者手動新增或拉動揮桿邊界時，以原片重新精掃及計分。"""
    s = get_settings()
    storage = get_storage_service()
    user_setting = db.scalar(select(UserSetting).where(UserSetting.owner_id == video.owner_id))
    custom_weights = (
        user_setting.score_weights_json
        if (user_setting and user_setting.score_weights_json)
        else None
    )

    with tempfile.TemporaryDirectory(prefix="gsl_manual_seg_") as tmp_dir:
        src_key = video.storage_key
        local_v = Path(tmp_dir) / "video.mp4"
        try:
            storage.download_to_path(src_key, local_v)
            detector = CoarseToFineDetector(model_version=s.analysis_model_version)
            cand = detector.analyze_single_window(
                video_path=local_v,
                start_ms=seg.start_ms,
                end_ms=seg.end_ms,
                sequence_no=seg.sequence_no,
            )
        except Exception:
            cand = None

        if cand is None:
            # Keep the manual window, but old observations no longer describe its boundaries.
            for record in [*seg.events, *seg.metrics, *seg.scores]:
                db.delete(record)
            if seg.pose_artifact:
                db.delete(seg.pose_artifact)
            seg.review_status = "needs_review"
            seg.confidence = 0.0
            return

        seg.confidence = cand.confidence
        seg.review_flags_json = cand.review_flags
        if cand.review_status == "needs_review":
            seg.review_status = "needs_review"
        for old_ev in list(seg.events):
            db.delete(old_ev)
        for old_m in list(seg.metrics):
            db.delete(old_m)
        for old_sc in list(seg.scores):
            db.delete(old_sc)
        if seg.pose_artifact:
            db.delete(seg.pose_artifact)
        db.flush()

        for ev in cand.events:
            db.add(
                SwingEvent(
                    segment_id=seg.id,
                    event_name=ev.event_name,
                    time_ms=ev.time_ms,
                    confidence=ev.confidence,
                    detection_source="manual_calibrated",
                    model_version=ev.model_version,
                    rationale=ev.rationale,
                )
            )
        for m in cand.metrics:
            db.add(
                SwingMetric(
                    segment_id=seg.id,
                    metric_key=m["metric_key"],
                    value=m["value"],
                    unit=m["unit"],
                    confidence=m["confidence"],
                    source=m["source"],
                    observability=m["observability"],
                )
            )
        db.add(
            PoseArtifact(
                segment_id=seg.id,
                storage_key=None,
                quality_metadata=cand.quality_metadata,
                keyframes_json=cand.keyframes,
            )
        )
        score_res = compute_swing_score(
            metrics=cand.metrics,
            quality_metadata=cand.quality_metadata,
            weights=custom_weights,
            score_version=s.scoring_version,
            label=seg.label,
            tempo_sample=scoring_tempo_sample(db, video, [cand], exclude_segment_id=seg.id),
        )
        db.add(
            SwingScore(
                segment_id=seg.id,
                score_version=score_res.score_version,
                overall_nullable=score_res.overall_nullable,
                ig_visual_score=score_res.ig_visual_score,
                partial_score=score_res.partial_score,
                subscores_json=score_res.subscores,
                coverage=score_res.coverage,
                confidence=score_res.confidence,
                explanation=score_res.explanation,
            )
        )


@app.post("/api/videos/{video_id}/swings", status_code=201)
def create_manual_swing(
    video_id: str,
    payload: CreateManualSwingRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    video = db.get(Video, video_id)
    if not video:
        raise APIError(404, "VIDEO_NOT_FOUND", "找不到指定的影片")
    verify_owner(db, current_user, video.owner_id, "video", video.id)

    if payload.end_ms <= payload.start_ms:
        raise APIError(400, "INVALID_TIME_RANGE", "結束時間必須大於開始時間")

    lock_tempo_session(db, video.session_id)
    existing_count = len(
        db.scalars(select(SwingSegment).where(SwingSegment.video_id == video.id)).all()
    )
    seg = SwingSegment(
        owner_id=current_user.id,
        video_id=video.id,
        sequence_no=existing_count + 1,
        start_ms=payload.start_ms,
        end_ms=payload.end_ms,
        label=payload.label,
        ball_strike_status=payload.ball_strike_status,
        confidence=0.0,
        review_status="needs_review" if payload.label == "swing_candidate" else "confirmed",
        review_flags_json=[],
        version=get_settings().analysis_model_version,
        manual_override=True,
        notes=payload.notes,
    )
    db.add(seg)
    db.flush()

    _reanalyze_segment_in_place(db, video, seg)
    refresh_session_tempo(db, video)
    db.add(
        AnalysisFeedback(
            owner_id=current_user.id,
            segment_id=seg.id,
            category="manual_create",
            before_json={},
            after_json={
                "start_ms": seg.start_ms,
                "end_ms": seg.end_ms,
                "label": seg.label,
                "ball_strike_status": seg.ball_strike_status,
            },
            note=payload.notes or "使用者手動新增揮桿片段",
            labeler=current_user.email,
        )
    )
    db.commit()
    db.refresh(seg)
    return _serialize_segment(db, seg, include_detail=True)


@app.get("/api/swings/{swing_id}")
def get_swing_detail(
    swing_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    seg = db.get(SwingSegment, swing_id)
    if not seg:
        raise APIError(404, "SWING_NOT_FOUND", "找不到指定的揮桿片段")
    verify_owner(db, current_user, seg.owner_id, "swing_segment", seg.id)
    return _serialize_segment(db, seg, include_detail=True)


@app.get("/api/swings/{swing_id}/posture-comparison")
def get_swing_posture_comparison(
    swing_id: str,
    ref_id: str | None = Query(None, description="特定示範揮桿 ID"),
    club_type: str | None = Query(None, description="球桿分類篩選"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """
    R3: 離線量化姿勢比較端點 (Offline Quantitative Posture Comparison)
    回傳 4 大階段（Address, Top, Impact, Finish）客觀可解釋的 2D 骨架與運動學差異。
    """
    seg = db.get(SwingSegment, swing_id)
    if not seg:
        raise APIError(404, "SWING_NOT_FOUND", "找不到指定的揮桿片段")
    verify_owner(db, current_user, seg.owner_id, "swing_segment", seg.id)

    ref = None
    target_club = club_type

    if ref_id:
        # 使用者指定特定 Reference ID 時，嚴格依該 ID 檢索，不存在則不 fallback
        ref = db.get(ReferenceSwing, ref_id)
        if ref:
            target_club = ref.club_type
    elif club_type:
        # 使用者指定球桿時，僅在該球桿類別中尋找預設或合格示範，絕不跨球桿 fallback
        ref = db.scalar(
            select(ReferenceSwing)
            .where(ReferenceSwing.club_type == club_type)
            .order_by(desc(ReferenceSwing.is_default), desc(ReferenceSwing.imported_at))
        )
    else:
        # 預設依揮桿所屬場次之球桿尋找
        sess = db.get(PracticeSession, seg.video.session_id) if (seg.video and seg.video.session_id) else None
        target_club = getattr(sess, "club", "7I") or "7I"
        ref = db.scalar(
            select(ReferenceSwing)
            .where(ReferenceSwing.club_type == target_club)
            .order_by(desc(ReferenceSwing.is_default), desc(ReferenceSwing.imported_at))
        )

    ref_calib = dict(ref.calibration_params or {}) if ref else {}
    ref_w = ref_calib.get("video_width") or 0
    ref_h = ref_calib.get("video_height") or 0
    ref_rot = ref_calib.get("video_rotation") or 0
    ref_aspect = ref_calib.get("aspect_ratio")

    if ref_rot in (90, 270, -90, -270) and ref_w > 0 and ref_h > 0:
        if not ref_calib.get("is_display_dimensions"):
            ref_disp_w, ref_disp_h = ref_h, ref_w
        else:
            ref_disp_w, ref_disp_h = ref_w, ref_h
    else:
        ref_disp_w, ref_disp_h = ref_w, ref_h
    ref_aspect_val = ref_aspect or (round(ref_disp_w / ref_disp_h, 4) if (ref_disp_w > 0 and ref_disp_h > 0) else None)

    ref_dict = {
        "id": ref.id if ref else "",
        "club_type": target_club or "7I",
        "title": ref.title if ref else "",
        "camera_angle": ref.camera_angle if ref else "DTL",
        "event_timestamps": ref.event_timestamps if ref else {},
        "calibration_params": ref_calib,
        "pose_artifact": ref.pose_artifact if ref else {},
        "display_width": ref_disp_w,
        "display_height": ref_disp_h,
        "display_aspect_ratio": ref_aspect_val,
        "is_display_dimensions": True,
        "video_width": ref_disp_w,
        "video_height": ref_disp_h,
        "video_rotation": ref_rot,
        "aspect_ratio": ref_aspect_val,
    }
    user_serialized = _serialize_segment(db, seg, include_detail=True)
    report = compute_quantitative_posture_comparison(user_serialized, ref_dict)
    return report.model_dump()


@app.post("/api/swings/{swing_id}/deep-insight")
def get_swing_deep_insight(
    swing_id: str,
    payload: dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    seg = db.get(SwingSegment, swing_id)
    if not seg:
        raise APIError(404, "SWING_NOT_FOUND", "找不到指定的揮桿片段")
    verify_owner(db, current_user, seg.owner_id, "swing_segment", seg.id)

    diff_id = payload.get("diff_id", "")
    serialized = _serialize_segment(db, seg, include_detail=True)
    action_diffs = [ActionDifference(**d) for d in serialized.get("action_differences", [])]
    target_diff = next((d for d in action_diffs if d.id == diff_id), None)
    if target_diff is None:
        if diff_id or not action_diffs:
            raise APIError(422, "INSUFFICIENT_COACH_EVIDENCE", "這一球目前沒有可用的動作證據")
        target_diff = action_diffs[0]

    report = generate_deep_vision_insight(target_diff, serialized)
    return report.model_dump()


@app.patch("/api/swings/{swing_id}")
def patch_swing_segment(
    swing_id: str,
    payload: PatchSwingRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    seg = db.get(SwingSegment, swing_id)
    if not seg:
        raise APIError(404, "SWING_NOT_FOUND", "找不到指定的揮桿片段")
    verify_owner(db, current_user, seg.owner_id, "swing_segment", seg.id)

    lock_tempo_session(db, seg.video.session_id)
    before_state = {
        "start_ms": seg.start_ms,
        "end_ms": seg.end_ms,
        "label": seg.label,
        "ball_strike_status": seg.ball_strike_status,
        "review_status": seg.review_status,
        "notes": seg.notes,
    }

    boundaries_changed = False
    if payload.start_ms is not None and payload.start_ms != seg.start_ms:
        seg.start_ms = payload.start_ms
        boundaries_changed = True
    if payload.end_ms is not None and payload.end_ms != seg.end_ms:
        seg.end_ms = payload.end_ms
        boundaries_changed = True

    if seg.end_ms <= seg.start_ms:
        raise APIError(400, "INVALID_TIME_RANGE", "結束時間必須大於開始時間")

    if payload.label is not None:
        seg.label = payload.label
        if payload.label == "practice_swing" and payload.ball_strike_status is None:
            seg.ball_strike_status = "strike_unknown"
    if payload.ball_strike_status is not None:
        seg.ball_strike_status = payload.ball_strike_status
    if payload.review_status is not None:
        seg.review_status = payload.review_status
    elif payload.label is not None and payload.label != before_state["label"]:
        seg.review_status = "needs_review" if payload.label == "swing_candidate" else "confirmed"
    if payload.notes is not None:
        seg.notes = payload.notes

    seg.manual_override = True

    video = db.get(Video, seg.video_id)
    if boundaries_changed and video:
        _reanalyze_segment_in_place(db, video, seg)

    if video and (boundaries_changed or seg.label != before_state["label"] or seg.review_status != before_state["review_status"]):
        refresh_session_tempo(db, video)

    after_state = {
        "start_ms": seg.start_ms,
        "end_ms": seg.end_ms,
        "label": seg.label,
        "ball_strike_status": seg.ball_strike_status,
        "review_status": seg.review_status,
        "notes": seg.notes,
    }

    db.add(
        AnalysisFeedback(
            owner_id=current_user.id,
            segment_id=seg.id,
            category=payload.feedback_category or "manual_calibration",
            before_json=before_state,
            after_json=after_state,
            note=payload.feedback_note or payload.notes or "人工校正時間碼與標籤",
            labeler=current_user.email,
        )
    )
    db.commit()
    db.refresh(seg)
    return _serialize_segment(db, seg, include_detail=True)


@app.delete("/api/swings/{swing_id}")
def delete_swing_segment(
    swing_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    seg = db.get(SwingSegment, swing_id)
    if not seg:
        raise APIError(404, "SWING_NOT_FOUND", "找不到指定的揮桿片段")
    verify_owner(db, current_user, seg.owner_id, "swing_segment", seg.id)

    db.add(
        AuditEvent(
            actor_id=current_user.id,
            object_type="swing_segment",
            object_id=seg.id,
            action="manual_delete_segment",
            metadata_json={"start_ms": seg.start_ms, "end_ms": seg.end_ms},
        )
    )
    video = seg.video
    lock_tempo_session(db, video.session_id)
    db.delete(seg)
    refresh_session_tempo(db, video)
    db.commit()
    return {"status": "deleted", "swing_id": swing_id}


# ============================================================================
# 8. Session Report, Rankings, Favorites & AI Coach
# ============================================================================


@app.post("/api/sessions/{session_id}/favorites")
def toggle_favorite(
    session_id: str,
    payload: FavoriteToggleRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    sess = db.get(PracticeSession, session_id)
    if not sess:
        raise APIError(404, "SESSION_NOT_FOUND", "找不到指定的練習場次")
    verify_owner(db, current_user, sess.owner_id, "practice_session", sess.id)

    seg = db.get(SwingSegment, payload.segment_id)
    if not seg or seg.owner_id != current_user.id:
        raise APIError(404, "SWING_NOT_FOUND", "找不到指定的揮桿片段")

    existing = db.scalar(
        select(Favorite).where(
            Favorite.owner_id == current_user.id,
            Favorite.segment_id == seg.id,
            Favorite.category == payload.category,
        )
    )
    if payload.remove:
        if existing:
            db.delete(existing)
            db.commit()
        return {"status": "removed", "segment_id": seg.id, "category": payload.category}

    if existing:
        existing.rank_override = payload.rank_override
    else:
        db.add(
            Favorite(
                owner_id=current_user.id,
                segment_id=seg.id,
                category=payload.category,
                rank_override=payload.rank_override,
            )
        )
    db.commit()
    return {
        "status": "saved",
        "segment_id": seg.id,
        "category": payload.category,
        "rank_override": payload.rank_override,
    }


@app.get("/api/sessions/{session_id}/report")
async def get_session_report(
    session_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    sess = db.get(PracticeSession, session_id)
    if not sess:
        raise APIError(404, "SESSION_NOT_FOUND", "找不到指定的練習場次")
    verify_owner(db, current_user, sess.owner_id, "practice_session", sess.id)

    videos = db.scalars(
        select(Video).where(Video.session_id == sess.id).order_by(Video.created_at.asc())
    ).all()
    video_ids = [v.id for v in videos]
    segments: list[SwingSegment] = []
    if video_ids:
        segments = list(
            db.scalars(
                select(SwingSegment)
                .where(SwingSegment.video_id.in_(video_ids))
                .order_by(SwingSegment.start_ms.asc())
            ).all()
        )

    # 各影片的 sequence_no 都由 1 開始，不能交錯排序後推論前後半場。
    video_order = {video_id: index for index, video_id in enumerate(video_ids)}
    segments.sort(key=lambda segment: (video_order[segment.video_id], segment.start_ms))

    serialized_swings = [_serialize_segment(db, s, include_detail=False) for s in segments]
    valid_swings = [
        s for s in serialized_swings if s["label"] == "valid_swing" and s["review_status"] != "rejected"
    ]
    practice_swings = [s for s in serialized_swings if s["label"] == "practice_swing"]
    needs_review = [s for s in serialized_swings if s["review_status"] == "needs_review"]
    scorable_swings = [s for s in serialized_swings if s["overall_score"] is not None and coaching_eligible(s)]

    overall_scores = [float(s["overall_score"]) for s in scorable_swings]
    avg_overall = round(sum(overall_scores) / len(overall_scores), 1) if overall_scores and len({x["score_version"] for x in scorable_swings}) == 1 else None

    # 計算前半場 vs 後半場趨勢
    trend_delta: float | None = None
    score_versions = {s["score_version"] for s in scorable_swings}
    if len(overall_scores) >= 6 and len(score_versions) == 1:
        mid = len(overall_scores) // 2
        first_half = sum(overall_scores[:mid]) / len(overall_scores[:mid])
        second_half = sum(overall_scores[mid:]) / len(overall_scores[mid:])
        trend_delta = round(second_half - first_half, 1)

    # 各分項平均
    subscore_averages: dict[str, float | None] = {}
    for skey in DEFAULT_WEIGHTS:
        vals = [
            float(s["subscores"][skey]["score"])
            for s in scorable_swings
            if skey in s.get("subscores", {}) and s["subscores"][skey].get("score") is not None
        ]
        subscore_averages[skey] = round(sum(vals) / len(vals), 1) if vals and len(score_versions) == 1 else None

    # 取得使用者手動精選與排除設定
    fav_rows = db.scalars(select(Favorite).where(Favorite.owner_id == current_user.id)).all()
    fav_dicts = [
        {"segment_id": f.segment_id, "category": f.category, "rank_override": f.rank_override}
        for f in fav_rows
    ]
    rankings = rank_session_swings(serialized_swings, favorites=fav_dicts, top_k=5)

    prior_ratios, current_ratios = club_tempo_ratios(db, sess)

    # AI / 規則式教練分析報告
    user_setting = db.scalar(select(UserSetting).where(UserSetting.owner_id == current_user.id))
    s_cfg = get_settings()
    provider_type = (user_setting.llm_provider if user_setting else None) or s_cfg.llm_provider
    external_allowed = s_cfg.enable_external_llm and s_cfg.app_env != "production"
    configured_key = s_cfg.gemini_api_key if provider_type == "gemini" else s_cfg.llm_api_key
    api_key = (user_setting.llm_api_key_secret if user_setting else None) or configured_key

    summary_dict = {
        "session_id": sess.id,
        "club": sess.club,
        "handedness": sess.handedness,
        "total_swings": len(serialized_swings),
        "valid_swings": len(valid_swings),
        "practice_swings": len(practice_swings),
        "scorable_ratio": round(len(scorable_swings) / max(1, len(valid_swings)), 3),
        "average_overall_score": avg_overall,
        "personal_tempo": {"club": sess.club, "current": asdict(TempoSample.from_ratios(current_ratios)),
                           "prior": asdict(TempoSample.from_ratios(prior_ratios))},
        "score_versions": sorted(score_versions),
        "trend_delta": trend_delta,
        "trend_sample_count": len(scorable_swings),
        "trend_status": "available" if trend_delta is not None else "insufficient_comparable_swings",
        "subscore_averages": subscore_averages,
    }

    coach_provider: GolfCoachProvider
    if external_allowed and provider_type == "gemini" and api_key:
        chosen_model = (
            (user_setting.llm_model.strip() if user_setting and user_setting.llm_model else None)
            or s_cfg.gemini_model
            or "gemini-3.8-flash"
        )
        coach_provider = GeminiCoachProvider(
            api_key=api_key,
            model=chosen_model,
        )
    elif external_allowed and provider_type == "openai-compatible" and api_key:
        coach_provider = OpenAICompatibleCoachProvider(
            api_key=api_key,
            base_url=s_cfg.llm_base_url,
            model=(user_setting.llm_model if user_setting else s_cfg.llm_model),
            max_budget_usd=s_cfg.llm_max_budget_usd,
        )
    else:
        coach_provider = RuleBasedCoachProvider()

    regenerate = request.query_params.get("regenerate") in ("true", "1")
    active_provider = provider_type if external_allowed and api_key else "none"
    evidence = json.dumps([summary_dict, serialized_swings], sort_keys=True, default=str)
    evidence_hash = hashlib.sha256(evidence.encode()).hexdigest()
    cache_key = f"{sess.owner_id}:{sess.id}:{active_provider}:{evidence_hash}"

    if not regenerate and cache_key in _COACH_REPORT_CACHE:
        coach_report_data = _COACH_REPORT_CACHE[cache_key]
    else:
        coach_report = await coach_provider.generate_feedback(summary_dict, serialized_swings)
        coach_report_data = coach_report.model_dump()
        if len(_COACH_REPORT_CACHE) >= 128:
            _COACH_REPORT_CACHE.pop(next(iter(_COACH_REPORT_CACHE)))
        _COACH_REPORT_CACHE[cache_key] = coach_report_data

    # Only persisted events from the caller's eligible swings can become playback links.
    evidence_by_id = {s["id"]: s for s in serialized_swings if coaching_eligible(s)}
    review_focus = None
    links = [(d, d["focus_area"], d["action_cue"]) for d in coach_report_data["priority_fixes"]]
    links.extend((o, o["title"], o["detail"]) for o in coach_report_data["observations"])
    for item, title, cue in links:
        swing = evidence_by_id.get(item.get("segment_id"))
        if swing and any(e["time_ms"] == item.get("time_ms") and e["confidence"] >= 0.65
                         and swing["start_ms"] <= e["time_ms"] <= swing["end_ms"] for e in swing["events"]):
            review_focus = {"segment_id": swing["id"], "video_id": swing["video_id"],
                            "sequence_no": swing["sequence_no"], "time_ms": item["time_ms"],
                            "title": title, "cue": cue}
            break
    return {
        "session": _serialize_session(db, sess),
        "summary": summary_dict,
        "swings": serialized_swings,
        "needs_review_swings": needs_review,
        "rankings": rankings,
        "favorites": fav_dicts,
        "coach_report": coach_report_data,
        "review_focus": review_focus,
    }


# ============================================================================
# 9. Exports (Single & 2-3 Swing Compilation MP4)
# ============================================================================


@app.post("/api/exports", status_code=201)
def create_export(
    payload: CreateExportRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if payload.idempotency_key:
        existing_exp = db.scalar(
            select(ExportJob).where(
                ExportJob.owner_id == current_user.id,
                ExportJob.idempotency_key == payload.idempotency_key,
            )
        )
        if existing_exp:
            state = visible_export_state(existing_exp.state, existing_exp.expires_at)
            return {
                "id": existing_exp.id,
                "state": state,
                "layout": existing_exp.layout,
                "segment_ids": existing_exp.segment_ids,
                "duration_ms": existing_exp.duration_ms,
                "download_url": f"/api/exports/{existing_exp.id}/download"
                if state == "completed"
                else None,
                "idempotent_reused": True,
            }

    video_ids: list[str] = []
    for seg_id in payload.segment_ids:
        seg = db.get(SwingSegment, seg_id)
        if not seg:
            raise APIError(404, "SWING_NOT_FOUND", f"找不到揮桿片段: {seg_id}")
        verify_owner(db, current_user, seg.owner_id, "swing_segment", seg.id)
        if seg.video_id not in video_ids:
            video_ids.append(seg.video_id)

    exp = ExportJob(
        owner_id=current_user.id,
        video_ids=video_ids,
        segment_ids=payload.segment_ids,
        layout=payload.layout,
        format=payload.format,
        state="queued",
        idempotency_key=payload.idempotency_key,
        expires_at=export_expiry(db, current_user.id),
    )
    db.add(exp)
    db.flush()
    pending = stage_dispatch(db, "gsl-exports", run_export_job, exp.id, timeout=600)
    db.commit()
    db.refresh(exp)

    try:
        dispatch_job(run_export_job, exp.id, dispatch_id=pending)
    except Exception:
        exp.state = "failed"
        exp.error_message = "無法派送匯出，請稍後重新提交"
        db.commit()
    db.refresh(exp)

    return {
        "id": exp.id,
        "state": exp.state,
        "layout": exp.layout,
        "segment_ids": exp.segment_ids,
        "duration_ms": exp.duration_ms,
        "download_url": f"/api/exports/{exp.id}/download" if exp.state == "completed" else None,
        "idempotent_reused": False,
    }


@app.get("/api/exports")
def list_exports(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rows = db.scalars(
        select(ExportJob)
        .where(ExportJob.owner_id == current_user.id)
        .order_by(desc(ExportJob.created_at))
    ).all()
    return {
        "items": [
            {
                "id": r.id,
                "state": (state := visible_export_state(r.state, r.expires_at)),
                "layout": r.layout,
                "format": r.format,
                "segment_ids": r.segment_ids,
                "duration_ms": r.duration_ms,
                "size_bytes": r.size_bytes,
                "error_message": r.error_message,
                "created_at": r.created_at.isoformat(),
                "download_url": f"/api/exports/{r.id}/download" if state == "completed" else None,
            }
            for r in rows
        ]
    }


@app.get("/api/exports/{export_id}")
def get_export_detail(
    export_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    exp = db.get(ExportJob, export_id)
    if not exp:
        raise APIError(404, "EXPORT_NOT_FOUND", "找不到指定的匯出任務")
    verify_owner(db, current_user, exp.owner_id, "export", exp.id)

    state = visible_export_state(exp.state, exp.expires_at)
    ttl = min(get_settings().presigned_url_ttl_seconds, int(seconds_until_expiry(exp.expires_at)))
    presigned_url = (
        get_storage_service().generate_presigned_get_url(exp.storage_key, expires_in=ttl)
        if state == "completed" and exp.storage_key and ttl > 0
        else None
    )
    return {
        "id": exp.id,
        "state": state,
        "layout": exp.layout,
        "format": exp.format,
        "segment_ids": exp.segment_ids,
        "duration_ms": exp.duration_ms,
        "size_bytes": exp.size_bytes,
        "error_message": exp.error_message,
        "download_url": f"/api/exports/{exp.id}/download" if state == "completed" else None,
        "presigned_url": presigned_url,
        "expires_at": exp.expires_at.isoformat(),
    }


@app.get("/api/exports/{export_id}/download")
def download_export_mp4(
    export_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    exp = db.get(ExportJob, export_id)
    if not exp:
        raise APIError(404, "EXPORT_NOT_FOUND", "找不到指定的匯出任務")
    verify_owner(db, current_user, exp.owner_id, "export", exp.id)
    require_unexpired(exp.expires_at)
    if exp.state != "completed" or not exp.storage_key:
        raise APIError(400, "EXPORT_NOT_READY", f"匯出任務狀態為 {exp.state}，尚不可下載")

    storage = get_storage_service()
    obj = storage.get_object_range(exp.storage_key)
    filename = f"golf_swing_{exp.id[:8]}_{exp.layout.replace(':', 'x')}.mp4"
    return StreamingResponse(
        obj["body"].iter_chunks(chunk_size=256 * 1024),
        status_code=200,
        media_type="video/mp4",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(obj["content_length"]),
        },
    )


# ============================================================================
# 10. Settings & Score Weight Recalculation
# ============================================================================


@app.get("/api/settings")
def get_user_settings(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    st = db.scalar(select(UserSetting).where(UserSetting.owner_id == current_user.id))
    if not st:
        st = UserSetting(owner_id=current_user.id, score_weights_json=dict(DEFAULT_WEIGHTS))
        db.add(st)
        db.commit()
        db.refresh(st)

    weights = dict(DEFAULT_WEIGHTS)
    if st.score_weights_json:
        weights.update(st.score_weights_json)

    # 絕不回傳明文 API Key 至前端
    return {
        "default_club": st.default_club,
        "handedness": st.handedness,
        "camera_angle": st.camera_angle,
        "score_weights": weights,
        "data_retention_days": st.data_retention_days,
        "llm_provider": st.llm_provider,
        "llm_base_url": st.llm_base_url,
        "llm_model": st.llm_model,
        "has_llm_api_key": bool(st.llm_api_key_secret or get_settings().llm_api_key),
        "llm_consent_frames": st.llm_consent_frames,
        "enable_external_llm": get_settings().enable_external_llm,
        "coach_mode": "offline" if not get_settings().enable_external_llm else "external_allowed",
    }


@app.put("/api/settings")
def update_user_settings(
    payload: UpdateSettingsRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if payload.recalculate_session_id:
        target = db.get(PracticeSession, payload.recalculate_session_id)
        if not target:
            raise APIError(404, "SESSION_NOT_FOUND", "找不到指定的練習場次")
        verify_owner(db, current_user, target.owner_id, "practice_session", target.id)

    st = db.scalar(select(UserSetting).where(UserSetting.owner_id == current_user.id))
    if not st:
        st = UserSetting(owner_id=current_user.id)
        db.add(st)
        db.flush()

    for key in ("default_club", "handedness", "data_retention_days", "llm_provider",
                "llm_base_url", "llm_model", "llm_consent_frames"):
        if key in payload.model_fields_set:
            setattr(st, key, getattr(payload, key))
    st.camera_angle = "DTL"
    if payload.llm_api_key is not None and payload.llm_api_key.strip() != "":
        st.llm_api_key_secret = payload.llm_api_key.strip()
    if payload.score_weights is not None:
        merged_w = dict(DEFAULT_WEIGHTS)
        for k, v in payload.score_weights.items():
            if k in merged_w and float(v) >= 0:
                merged_w[k] = float(v)
        st.score_weights_json = merged_w

    # 儲存偏好及重算歷史評分為獨立操作。
    recalculated_count = 0
    if payload.recalculate_all or payload.recalculate_session_id:
        targets = select(PracticeSession.id).where(PracticeSession.owner_id == current_user.id)
        if payload.recalculate_session_id:
            targets = targets.where(PracticeSession.id == payload.recalculate_session_id)
        session_ids = db.scalars(targets.order_by(PracticeSession.id).with_for_update()).all()
        query = select(SwingSegment).join(Video).where(Video.session_id.in_(session_ids))
        samples: dict[str, TempoSample] = {}
        for seg in db.scalars(query):
            video = db.get(Video, seg.video_id)
            if video is None:
                continue
            if video.session_id not in samples:
                samples[video.session_id] = scoring_tempo_sample(db, video, [])
            rescore_segment(db, seg, st.score_weights_json, samples[video.session_id])
            recalculated_count += 1

    db.commit()
    return {
        "status": "updated",
        "recalculated_segments": recalculated_count,
        "default_club": st.default_club,
        "handedness": st.handedness,
        "score_weights": st.score_weights_json or DEFAULT_WEIGHTS,
        "llm_provider": st.llm_provider,
        "has_llm_api_key": bool(st.llm_api_key_secret or get_settings().llm_api_key),
    }
