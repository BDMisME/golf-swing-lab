from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apps.api.auth import APIError
from apps.api.config import get_settings
from apps.api.db import SessionLocal
from apps.api.models import ExportJob, TracerExportJob, Upload, UserSetting, Video
from apps.api.services.jobs import dispatch_job, stage_dispatch
from apps.api.services.session_deletion import remove_session_artifacts


def reserve_upload_capacity(db: Session, owner_id: str, upload_bytes: int) -> None:
    # 所有新增預留都與同帳號其他上傳序列化。未完成分片也算入已用容量。
    reserved = db.scalar(select(func.coalesce(func.sum(Video.size_bytes), 0)).where(
        Video.owner_id == owner_id, Video.ingest_status.not_in(["aborted", "expired"]),
    )) or 0
    if reserved + upload_bytes > get_settings().max_owner_video_bytes:
        raise APIError(413, "VIDEO_QUOTA_EXCEEDED", "已達帳號影片容量上限，請先清理不需要的場次")


def export_expiry(db: Session, owner_id: str) -> datetime:
    days = db.scalar(select(UserSetting.data_retention_days).where(UserSetting.owner_id == owner_id))
    return datetime.now(UTC) + timedelta(days=max(1, days or get_settings().data_retention_days))


def seconds_until_expiry(expires_at: datetime) -> float:
    return (expires_at.replace(tzinfo=expires_at.tzinfo or UTC) - datetime.now(UTC)).total_seconds()


def visible_export_state(state: str, expires_at: datetime | None) -> str:
    if state == "completed" and expires_at is not None and seconds_until_expiry(expires_at) <= 0:
        return "expired"
    return state


def require_unexpired(expires_at: datetime | None) -> None:
    if expires_at is not None and seconds_until_expiry(expires_at) <= 0:
        raise APIError(410, "MEDIA_EXPIRED", "這筆上傳或短片的保留期限已到")


def expire_media() -> None:
    """回收過期的未驗證上傳與完成匯出。原片與 Studio 修訂由使用者保留。"""
    now = datetime.now(UTC)
    with SessionLocal() as db:
        keys: list[str] = []
        uploads: list[list[str]] = []
        pending_uploads = db.scalars(
            select(Upload).where(
                Upload.state.in_(["initiated", "uploading", "failed"]), Upload.expires_at <= now,
            ).order_by(Upload.expires_at).limit(30).with_for_update(skip_locked=True)
        )
        for upload in pending_uploads:
            upload.state = "expired"
            video = db.get(Video, upload.video_id)
            if video is not None and video.owner_id == upload.owner_id:
                if video.ingest_status in {"uploading", "corrupt", "rejected_duration"}:
                    video.ingest_status = "expired"
            if upload.storage_key.startswith(f"raw/{upload.owner_id}/"):
                keys.append(upload.storage_key)
                if upload.s3_upload_id:
                    uploads.append([upload.storage_key, upload.s3_upload_id])

        for model in (ExportJob, TracerExportJob):
            expired = db.scalars(
                select(model).where(model.state == "completed", model.expires_at <= now)
                .order_by(model.expires_at).limit(30).with_for_update(skip_locked=True)
            )
            for row in expired:
                item = cast(ExportJob | TracerExportJob, row)
                candidates = (item.storage_key,) if isinstance(item, ExportJob) else (
                    item.mp4_storage_key, item.sidecar_storage_key,
                )
                keys.extend(
                    key for key in candidates if key and key.startswith(
                        (f"exports/{item.owner_id}/", f"exports/tracer/{item.owner_id}/")
                    )
                )
                item.state = "expired"
        dispatch_id = stage_dispatch(db, "gsl-maintenance", remove_session_artifacts, keys, uploads) if keys or uploads else None
        db.commit()
    if keys or uploads:
        dispatch_job(remove_session_artifacts, keys, uploads, dispatch_id=dispatch_id)
