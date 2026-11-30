from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.auth import APIError
from apps.api.models import (
    AnalysisJob, ExportJob, PracticeSession, SwingSegment, TracerExportJob, TracerJob,
    TracerProject, TracerTrackRevision, Upload, Video,
)
from packages.storage.s3_client import get_storage_service


def collect_session_artifacts(db: Session, session: PracticeSession) -> tuple[list[str], list[list[str]]]:
    """列出場次專有的物件並撤銷相關匯出的下載權。"""
    videos = list(db.scalars(select(Video).where(
        Video.session_id == session.id, Video.owner_id == session.owner_id
    ).order_by(Video.id).with_for_update()))
    video_ids = {video.id for video in videos}
    project_ids = set(db.scalars(select(TracerProject.id).where(
        TracerProject.video_id.in_(video_ids), TracerProject.owner_id == session.owner_id,
    ).order_by(TracerProject.id).with_for_update()))
    segment_ids = set(db.scalars(select(SwingSegment.id).where(
        SwingSegment.video_id.in_(video_ids), SwingSegment.owner_id == session.owner_id,
    )))
    active_analysis = db.scalar(select(AnalysisJob.id).where(
        AnalysisJob.video_id.in_(video_ids), AnalysisJob.status.in_(["queued", "running"]),
    ).limit(1))
    active_tracer = db.scalar(select(TracerJob.id).where(
        TracerJob.project_id.in_(project_ids), TracerJob.state.in_(["queued", "running"]),
    ).limit(1))
    if active_analysis or active_tracer:
        raise APIError(409, "SESSION_IN_USE", "請先取消或等候場次分析完成，再刪除場次。")

    keys = {key for video in videos for key in [
        video.storage_key, video.proxy_storage_key, video.thumbnail_storage_key, video.proxy_map_storage_key,
    ] if key}
    keys.update(key for key in db.scalars(select(TracerTrackRevision.storage_key).where(
        TracerTrackRevision.project_id.in_(project_ids)
    )) if key)
    for export in db.scalars(select(ExportJob).where(ExportJob.owner_id == session.owner_id)):
        if not (video_ids.intersection(export.video_ids) or segment_ids.intersection(export.segment_ids)):
            continue
        if export.state in {"queued", "processing", "running"}:
            raise APIError(409, "SESSION_IN_USE", "請等候短片匯出完成後，再刪除場次。")
        if export.storage_key:
            keys.add(export.storage_key)
        db.delete(export)
    for tracer_export in db.scalars(select(TracerExportJob).where(TracerExportJob.owner_id == session.owner_id)):
        if not (
            project_ids.intersection(tracer_export.project_ids_json)
            or segment_ids.intersection(tracer_export.segment_ids_json)
            or tracer_export.project_id in project_ids
        ):
            continue
        if tracer_export.state in {"queued", "running"}:
            raise APIError(409, "SESSION_IN_USE", "請等候軌跡匯出完成後，再刪除場次。")
        keys.update(key for key in (tracer_export.mp4_storage_key, tracer_export.sidecar_storage_key) if key)
        db.delete(tracer_export)

    allowed_prefixes = ("raw/", "proxies/", "thumbnails/", "videos/", "tracer/tracks/", "exports/")
    pending_uploads = [
        [upload.storage_key, upload.s3_upload_id]
        for upload in db.scalars(select(Upload).where(
            Upload.session_id == session.id, Upload.owner_id == session.owner_id,
            Upload.state.not_in(["completed", "aborted"]),
        ).with_for_update())
        if upload.storage_key.startswith("raw/") and upload.s3_upload_id
    ]
    return sorted(key for key in keys if key.startswith(allowed_prefixes)), pending_uploads


def remove_session_artifacts(keys: list[str], uploads: list[list[str]]) -> None:
    storage = get_storage_service()
    for key, upload_id in uploads:
        storage.abort_multipart_upload(key, upload_id)
    for key in keys:
        storage.delete_object(key)
