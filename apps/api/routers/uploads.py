import hashlib
import math
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.auth import APIError, get_current_user, verify_owner
from apps.api.config import get_settings
from apps.api.db import get_db
from apps.api.models import PracticeSession, Upload, UploadPart, User, Video
from apps.api.schemas import UploadCompleteRequest, UploadInitiateRequest, UploadPartSignRequest
from apps.api.services.jobs import dispatch_job, stage_dispatch
from apps.api.services.media_retention import require_unexpired, reserve_upload_capacity
from apps.api.services.session_deletion import remove_session_artifacts
from packages.analysis.probe import VideoProbeError, probe_video_file
from packages.storage.s3_client import get_storage_service, sanitize_filename

router = APIRouter()

MAX_PART_BYTES = 8 * 1024 * 1024
MAX_UPLOAD_PARTS = 10_000

ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v"}
ALLOWED_VIDEO_MIMES = {
    "video/mp4",
    "video/quicktime",
    "video/x-m4v",
    "application/octet-stream",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


@router.post("/api/uploads/initiate")
def initiate_upload(
    payload: UploadInitiateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    s = get_settings()
    sess = db.get(PracticeSession, payload.session_id)
    if not sess:
        raise APIError(404, "SESSION_NOT_FOUND", "找不到所屬的練習場次")
    verify_owner(db, current_user, sess.owner_id, "practice_session", sess.id)

    if payload.size_bytes > s.max_upload_bytes:
        raise APIError(
            413,
            "UPLOAD_TOO_LARGE",
            f"檔案大小超過單檔上限 ({s.max_upload_bytes} bytes)",
        )

    if payload.part_size_bytes > MAX_PART_BYTES or math.ceil(payload.size_bytes / payload.part_size_bytes) > MAX_UPLOAD_PARTS:
        raise APIError(422, "INVALID_PART_PLAN", "每片最多 8 MiB，分片總數不可超過 10,000")

    safe_name = sanitize_filename(payload.filename)
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTENSIONS:
        raise APIError(
            400,
            "UNSUPPORTED_FILE_EXTENSION",
            f"僅支援上傳 .MOV 或 .MP4 影片格式（收到: {ext or '無副檔名'}）",
        )
    if payload.mime_type.lower() not in ALLOWED_VIDEO_MIMES:
        raise APIError(
            400,
            "UNSUPPORTED_MIME_TYPE",
            f"不支援的 MIME 類型: {payload.mime_type}",
        )

    # 冪等檢查：若相同 owner + idempotency_key 已建立且未中止，直接回傳既有 Upload 與已上傳 Parts
    db.execute(select(User.id).where(User.id == current_user.id).with_for_update()).scalar_one()
    existing_up = None
    if payload.idempotency_key:
        existing_up = db.scalar(
            select(Upload).where(
                Upload.owner_id == current_user.id,
                Upload.idempotency_key == payload.idempotency_key,
            )
        )
        if existing_up and existing_up.state not in {"aborted", "expired"}:
            if existing_up.state != "completed":
                require_unexpired(existing_up.expires_at)
            if existing_up.session_id != sess.id or existing_up.expected_size_bytes != payload.size_bytes:
                raise APIError(409, "UPLOAD_PLAN_CHANGED", "上傳資料與原本的場次或大小不符")
            uploaded_parts = db.scalars(
                select(UploadPart)
                .where(UploadPart.upload_id == existing_up.id)
                .order_by(UploadPart.part_number.asc())
            ).all()
            return {
                "upload_id": existing_up.id,
                "video_id": existing_up.video_id,
                "session_id": existing_up.session_id,
                "storage_key": existing_up.storage_key,
                "state": existing_up.state,
                "part_size_bytes": existing_up.part_size_bytes,
                "total_parts": existing_up.total_parts,
                "uploaded_parts": [
                    {
                        "part_number": p.part_number,
                        "etag": p.etag,
                        "sha256": p.sha256,
                        "size_bytes": p.size_bytes,
                    }
                    for p in uploaded_parts
                ],
                "idempotent_reused": True,
            }

    if payload.idempotency_key and existing_up and existing_up.state in {"aborted", "expired"}:
        existing_up.idempotency_key = None
        db.flush()
    reserve_upload_capacity(db, current_user.id, payload.size_bytes)
    video = Video(
        owner_id=current_user.id,
        session_id=sess.id,
        storage_key="",
        original_name=safe_name,
        mime=payload.mime_type,
        size_bytes=payload.size_bytes,
        sha256=payload.sha256,
        ingest_status="uploading",
    )
    db.add(video)
    db.flush()

    storage_key = f"raw/{current_user.id}/{sess.id}/{video.id}/{safe_name}"
    video.storage_key = storage_key

    storage = get_storage_service()
    s3_upload_id = storage.create_multipart_upload(storage_key, payload.mime_type)
    total_parts = max(1, math.ceil(payload.size_bytes / payload.part_size_bytes))

    upload = Upload(
        owner_id=current_user.id,
        session_id=sess.id,
        video_id=video.id,
        s3_upload_id=s3_upload_id,
        storage_key=storage_key,
        state="initiated",
        part_size_bytes=payload.part_size_bytes,
        total_parts=total_parts,
        expected_size_bytes=payload.size_bytes,
        expected_sha256=payload.sha256,
        idempotency_key=payload.idempotency_key,
        expires_at=utcnow() + timedelta(hours=24),
    )
    db.add(upload)
    db.commit()
    db.refresh(upload)

    return {
        "upload_id": upload.id,
        "video_id": video.id,
        "session_id": sess.id,
        "storage_key": storage_key,
        "state": upload.state,
        "part_size_bytes": upload.part_size_bytes,
        "total_parts": upload.total_parts,
        "uploaded_parts": [],
        "idempotent_reused": False,
    }


@router.get("/api/uploads/{upload_id}")
def get_upload_status(
    upload_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    up = db.get(Upload, upload_id)
    if not up:
        raise APIError(404, "UPLOAD_NOT_FOUND", "找不到上傳任務")
    verify_owner(db, current_user, up.owner_id, "upload", up.id)
    parts = db.scalars(
        select(UploadPart).where(UploadPart.upload_id == up.id).order_by(UploadPart.part_number.asc())
    ).all()
    return {
        "upload_id": up.id,
        "video_id": up.video_id,
        "state": up.state,
        "part_size_bytes": up.part_size_bytes,
        "total_parts": up.total_parts,
        "uploaded_parts": [
            {
                "part_number": p.part_number,
                "etag": p.etag,
                "sha256": p.sha256,
                "size_bytes": p.size_bytes,
            }
            for p in parts
        ],
    }


@router.post("/api/uploads/{upload_id}/parts/sign")
def sign_upload_part(
    upload_id: str,
    payload: UploadPartSignRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    up = db.get(Upload, upload_id)
    if not up:
        raise APIError(404, "UPLOAD_NOT_FOUND", "找不到上傳任務")
    verify_owner(db, current_user, up.owner_id, "upload", up.id)
    if up.state != "completed":
        require_unexpired(up.expires_at)
    if up.state in ("completed", "aborted"):
        raise APIError(400, "UPLOAD_INVALID_STATE", f"上傳任務狀態為 {up.state}，無法簽發分段 URL")

    if payload.part_number > up.total_parts:
        raise APIError(422, "INVALID_PART_NUMBER", "分片編號超出上傳計畫")
    storage = get_storage_service()
    presigned_s3_url = storage.sign_upload_part(up.storage_key, up.s3_upload_id, payload.part_number)
    return {
        "upload_id": up.id,
        "part_number": payload.part_number,
        "presigned_url": presigned_s3_url,
        "proxy_upload_path": f"/api/uploads/{up.id}/parts/{payload.part_number}/content",
        "expires_in": get_settings().presigned_url_ttl_seconds,
    }


@router.put("/api/uploads/{upload_id}/parts/{part_number}/content")
async def upload_part_content(
    upload_id: str,
    part_number: int,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """支援瀏覽器/測試端分段上傳並寫入 S3 Multipart，同時記錄真實 ETag 與 SHA256 以支援斷點續傳。"""
    up = db.get(Upload, upload_id)
    if not up:
        raise APIError(404, "UPLOAD_NOT_FOUND", "找不到上傳任務")
    verify_owner(db, current_user, up.owner_id, "upload", up.id)
    if up.state != "completed":
        require_unexpired(up.expires_at)
    if up.state in ("completed", "aborted"):
        raise APIError(400, "UPLOAD_INVALID_STATE", f"上傳狀態為 {up.state}，無法寫入分段")

    if part_number < 1 or part_number > up.total_parts:
        raise APIError(422, "INVALID_PART_NUMBER", "分片編號超出上傳計畫")
    expected = min(up.part_size_bytes, up.expected_size_bytes - (part_number - 1) * up.part_size_bytes)
    if expected <= 0 or expected > MAX_PART_BYTES:
        raise APIError(422, "INVALID_PART_PLAN", "分片大小超出上傳計畫")
    buffer = bytearray()
    async for chunk in request.stream():
        if len(buffer) + len(chunk) > expected:
            raise APIError(413, "PART_TOO_LARGE", "分片大小超出上傳計畫")
        buffer.extend(chunk)
    if len(buffer) != expected:
        raise APIError(422, "PART_SIZE_MISMATCH", "分片長度與上傳計畫不符")
    body = bytes(buffer)
    # 等待請求本體時不持鎖，避免慢速上傳阻擋同一筆資料的其他操作。
    db.refresh(up, with_for_update=True)
    require_unexpired(up.expires_at)
    if up.state in ("completed", "aborted"):
        raise APIError(400, "UPLOAD_INVALID_STATE", f"上傳狀態為 {up.state}，無法寫入分段")

    storage = get_storage_service()
    try:
        part_info = storage.put_part_bytes(up.storage_key, up.s3_upload_id, part_number, body)
    except Exception as exc:
        err_str = str(exc)
        if "XMinioStorageFull" in err_str or "Storage backend has reached its minimum free drive" in err_str:
            raise APIError(
                507,
                "STORAGE_FULL",
                "儲存空間已滿 (S3/MinIO Storage Full)。請釋放 Docker 容器空間，或於 .env 設定 STORAGE_PROVIDER=local 改用本機大容量硬碟 (享 160GB+ 空間)。",
            ) from exc
        raise APIError(500, "UPLOAD_PART_FAILED", f"寫入分段失敗: {exc}") from exc

    existing_part = db.scalar(
        select(UploadPart).where(
            UploadPart.upload_id == up.id,
            UploadPart.part_number == part_number,
        )
    )
    if existing_part:
        existing_part.etag = part_info["etag"]
        existing_part.sha256 = part_info["sha256"]
        existing_part.size_bytes = part_info["size_bytes"]
        existing_part.uploaded_at = utcnow()
    else:
        db.add(
            UploadPart(
                upload_id=up.id,
                part_number=part_number,
                etag=part_info["etag"],
                sha256=part_info["sha256"],
                size_bytes=part_info["size_bytes"],
            )
        )

    up.state = "uploading"
    db.commit()
    return {
        "upload_id": up.id,
        "part_number": part_number,
        "etag": part_info["etag"],
        "sha256": part_info["sha256"],
        "size_bytes": part_info["size_bytes"],
    }


@router.post("/api/uploads/{upload_id}/complete")
def complete_upload(
    upload_id: str,
    payload: UploadCompleteRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    up = db.get(Upload, upload_id, with_for_update=True)
    if not up:
        raise APIError(404, "UPLOAD_NOT_FOUND", "找不到上傳任務")
    verify_owner(db, current_user, up.owner_id, "upload", up.id)
    if up.state != "completed":
        require_unexpired(up.expires_at)

    video = db.get(Video, up.video_id)
    if not video:
        raise APIError(404, "VIDEO_NOT_FOUND", "找不到對應影片")

    # 冪等支援：若已完成則直接回傳完成狀態與影片 metadata
    if up.state == "completed":
        return {
            "upload_id": up.id,
            "video_id": video.id,
            "state": "completed",
            "duration_ms": video.duration_ms,
            "width": video.width,
            "height": video.height,
            "rotation": video.rotation,
            "codec": video.codec,
            "is_vfr": video.is_vfr,
            "idempotent_reused": True,
        }

    if up.state == "aborted":
        raise APIError(400, "UPLOAD_ABORTED", "此上傳已被中止，無法完成")

    # 合併客戶端傳入或資料庫已記錄之 Parts
    db_parts = db.scalars(
        select(UploadPart).where(UploadPart.upload_id == up.id).order_by(UploadPart.part_number.asc())
    ).all()
    part_map: dict[int, dict[str, Any]] = {
        p.part_number: {"part_number": p.part_number, "etag": p.etag} for p in db_parts
    }
    for cp in payload.parts:
        recorded = part_map.get(cp.part_number)
        if recorded and recorded["etag"].strip('"') != cp.etag.strip('"'):
            raise APIError(422, "PART_ETAG_MISMATCH", "分片 ETag 與已接收紀錄不符")
        part_map[cp.part_number] = {"part_number": cp.part_number, "etag": cp.etag}

    if set(part_map) != set(range(1, up.total_parts + 1)):
        raise APIError(422, "UPLOAD_PARTS_INCOMPLETE", "尚有分片未上傳")
    expected_sha = video.sha256 or payload.sha256
    if video.sha256 and payload.sha256 and video.sha256.lower() != payload.sha256.lower():
        raise APIError(422, "UPLOAD_SHA_MISMATCH", "原片校驗值與上傳計畫不符")

    storage = get_storage_service()
    try:
        head_info = storage.complete_multipart_upload(
            up.storage_key, up.s3_upload_id, [part_map[n] for n in sorted(part_map)]
        )
    except Exception as exc:
        err_str = str(exc)
        if "XMinioStorageFull" in err_str or "Storage backend has reached its minimum free drive" in err_str:
            raise APIError(
                507,
                "STORAGE_FULL",
                "儲存空間已滿 (S3/MinIO Storage Full)。請釋放 Docker 容器空間，或於 .env 設定 STORAGE_PROVIDER=local 改用本機大容量硬碟 (享 160GB+ 空間)。",
            ) from exc
        raise APIError(400, "STORAGE_COMPLETE_FAILED", f"分段合併失敗: {exc}") from exc

    if int(head_info["size_bytes"]) != up.expected_size_bytes:
        up.state = "failed"
        video.ingest_status = "corrupt"
        db.commit()
        raise APIError(422, "UPLOAD_SIZE_MISMATCH", "合併後的影片大小與上傳計畫不符")

    if get_settings().upload_validation_in_worker:
        video.size_bytes = up.expected_size_bytes
        video.sha256 = expected_sha
        video.ingest_status = "uploaded_pending_validation"
        up.state = "completed"
        db.commit()
        return {
            "upload_id": up.id,
            "video_id": video.id,
            "state": "completed",
            "validation_pending": True,
            "size_bytes": video.size_bytes,
            "idempotent_reused": False,
        }

    # 下載至暫存進行 ffprobe 完整性與時長檢查（拒絕損毀檔、空檔或超過 30 分鐘限制之影片）
    s = get_settings()
    with tempfile.TemporaryDirectory(prefix="gsl_verify_") as tmp_dir:
        ext = Path(video.original_name).suffix or ".mp4"
        local_file = Path(tmp_dir) / f"verify{ext}"
        storage.download_to_path(up.storage_key, local_file)
        with local_file.open("rb") as source:
            verified_sha = hashlib.file_digest(source, "sha256").hexdigest()
        if expected_sha and verified_sha != expected_sha.lower():
            up.state = "failed"
            video.ingest_status = "corrupt"
            db.commit()
            raise APIError(422, "UPLOAD_SHA_MISMATCH", "合併後的影片校驗值不符")
        video.sha256 = verified_sha
        try:
            meta = probe_video_file(local_file, collect_pts=False)
        except VideoProbeError as exc:
            video.ingest_status = "corrupt"
            up.state = "failed"
            db.commit()
            raise APIError(422, "INVALID_VIDEO_MEDIA", str(exc)) from exc

        if meta.duration_ms > s.max_video_duration_sec * 1000:
            video.ingest_status = "rejected_duration"
            up.state = "failed"
            db.commit()
            raise APIError(
                422,
                "VIDEO_DURATION_EXCEEDED",
                f"影片時長 ({meta.duration_ms / 1000:.1f}s) 超過系統上限 ({s.max_video_duration_sec}s)",
            )

        video.size_bytes = int(head_info["size_bytes"])
        video.duration_ms = meta.duration_ms
        video.width = meta.width
        video.height = meta.height
        video.rotation = meta.rotation
        video.fps_num = meta.fps_num
        video.fps_den = meta.fps_den
        video.is_vfr = meta.is_vfr
        video.codec = meta.codec
        video.has_audio = meta.has_audio
        video.ingest_status = "uploaded"
        up.state = "completed"
        db.commit()

    return {
        "upload_id": up.id,
        "video_id": video.id,
        "state": "completed",
        "size_bytes": video.size_bytes,
        "duration_ms": video.duration_ms,
        "width": video.width,
        "height": video.height,
        "rotation": video.rotation,
        "fps": round(video.fps_num / max(1, video.fps_den), 2),
        "codec": video.codec,
        "is_vfr": video.is_vfr,
        "idempotent_reused": False,
    }


@router.post("/api/uploads/{upload_id}/abort")
def abort_upload(
    upload_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    up = db.get(Upload, upload_id, with_for_update=True)
    if not up:
        raise APIError(404, "UPLOAD_NOT_FOUND", "找不到上傳任務")
    verify_owner(db, current_user, up.owner_id, "upload", up.id)
    if up.state == "completed":
        raise APIError(400, "UPLOAD_ALREADY_COMPLETED", "已完成的上傳無法中止")

    if up.state in {"aborted", "expired"}:
        return {"status": "aborted", "upload_id": up.id}
    keys = [up.storage_key]
    uploads = [[up.storage_key, up.s3_upload_id]]
    pending = stage_dispatch(db, "gsl-maintenance", remove_session_artifacts, keys, uploads)
    up.state = "aborted"
    video = db.get(Video, up.video_id)
    if video:
        video.ingest_status = "aborted"
    db.commit()
    dispatch_job(remove_session_artifacts, keys, uploads, dispatch_id=pending, run_sync=True)
    return {"status": "aborted", "upload_id": up.id}
