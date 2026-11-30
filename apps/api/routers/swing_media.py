from statistics import median
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from apps.api.auth import APIError, get_current_user, verify_owner
from apps.api.db import get_db
from apps.api.models import SwingSegment, User, Video
from packages.analysis.probe import VideoProbeError
from packages.analysis.proxy_frame_map import load_proxy_pts
from packages.analysis.tracer.media_clock import extract_clip_pts_timeline
from packages.analysis.tracer.segment_context import SourceUnavailableError, _resolve_local_video_path

router = APIRouter(prefix="/api/swings", tags=["Swing Media"])


class SwingFrameTimeline(BaseModel):
    source: Literal["original", "proxy"]
    clock: Literal["observed_pts", "unavailable"]
    stream_url: str
    frame_pts_us: list[int]
    playback_origin_pts_us: int
    presentation_fps_p50: float | None = None
    capture_rate_verified: bool = False
    original_pts_us: list[int | None] = Field(default_factory=list)


@router.get("/{swing_id}/frame-timeline", response_model=SwingFrameTimeline)
def get_swing_frame_timeline(
    swing_id: str, source: Literal["original", "proxy"] | None = None,
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> SwingFrameTimeline:
    segment = db.get(SwingSegment, swing_id)
    if segment is None:
        raise APIError(404, "SWING_NOT_FOUND", "找不到指定的揮桿片段")
    verify_owner(db, current_user, segment.owner_id, "swing_segment", segment.id)
    video = db.get(Video, segment.video_id)
    if video is None:
        raise APIError(404, "VIDEO_NOT_FOUND", "找不到指定的影片")
    verify_owner(db, current_user, video.owner_id, "video", video.id)
    if video.ingest_status in {"uploading", "uploaded_pending_validation", "corrupt", "rejected_duration", "aborted", "expired"}:
        raise APIError(409, "MEDIA_NOT_READY", "原片尚未通過驗證")
    initial: Literal["original", "proxy"] = source or ("proxy" if video.proxy_storage_key else "original")
    default = SwingFrameTimeline(
        source=initial, clock="unavailable", stream_url=f"/api/videos/{video.id}/stream?source={initial}",
        frame_pts_us=[], playback_origin_pts_us=0,
    )
    for kind, key in (("proxy", video.proxy_storage_key), ("original", video.storage_key)):
        if not key or (source and kind != source):
            continue
        try:
            path = _resolve_local_video_path(key)
            timeline = extract_clip_pts_timeline(path, segment.start_ms, segment.end_ms)
        except (SourceUnavailableError, VideoProbeError, OSError):
            continue
        if timeline.clock_source == "ffprobe_pts":
            pts = [f.source_pts_us for f in timeline.entries if segment.start_ms * 1000 <= f.source_pts_us - timeline.playback_origin_pts_us <= segment.end_ms * 1000]
            if pts:
                intervals = [right - left for left, right in zip(pts[:-1], pts[1:], strict=True) if right > left]
                original_pts: list[int | None] = list(pts) if kind == "original" else []
                if kind == "proxy" and video.proxy_map_storage_key:
                    try:
                        original_pts = load_proxy_pts(_resolve_local_video_path(video.proxy_map_storage_key), pts)
                    except (SourceUnavailableError, OSError, ValueError, KeyError, TypeError):
                        pass
                return SwingFrameTimeline(
                    source="proxy" if kind == "proxy" else "original", clock="observed_pts",
                    stream_url=f"/api/videos/{video.id}/stream?source={kind}",
                    frame_pts_us=pts, playback_origin_pts_us=timeline.playback_origin_pts_us,
                    original_pts_us=original_pts,
                    presentation_fps_p50=float(round(1_000_000 / median(intervals), 2)) if intervals else None,
                )
    return default
