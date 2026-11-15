from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.models import AnalysisFeedback, ExportJob, Favorite, SwingSegment, TracerProject, Video


def replaceable_segments(db: Session, video: Video) -> tuple[list[SwingSegment], list[SwingSegment]]:
    """在鎖住來源影片的交易內區分可重掃與有下游依賴的片段。"""
    segments = list(db.scalars(select(SwingSegment).where(SwingSegment.video_id == video.id)))
    ids = [segment.id for segment in segments]
    protected = set(db.scalars(select(TracerProject.segment_id).where(TracerProject.segment_id.in_(ids))))
    protected.update(db.scalars(select(Favorite.segment_id).where(Favorite.segment_id.in_(ids))))
    protected.update(db.scalars(select(AnalysisFeedback.segment_id).where(AnalysisFeedback.segment_id.in_(ids))))
    for export_ids in db.scalars(select(ExportJob.segment_ids).where(ExportJob.owner_id == video.owner_id)):
        protected.update(export_ids or [])
    keep = [segment for segment in segments if segment.manual_override or segment.id in protected]
    drop = [segment for segment in segments if not segment.manual_override and segment.id not in protected]
    return keep, drop
