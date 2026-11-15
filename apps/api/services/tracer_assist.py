from av.error import FFmpegError
from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from apps.api.auth import APIError
from apps.api.models import TracerManualEdit, TracerProject, TracerTrackRevision, User
from apps.api.schemas_tracer import TracerAssistRequest, TracerAssistResponse
from apps.worker.tracer_tasks import _load_segment_context_from_db, load_active_track_points
from packages.analysis.tracer.artifact_cache import save_track_revision_artifact
from packages.analysis.tracer.assisted_tracking import AssistAnchor, track_from_anchors
from packages.analysis.tracer.contracts import (
    CanonicalTrackPoint, OcclusionState, PositionRole, SwingTrackStatus, TrackSourceType, TrackType,
)
from packages.analysis.tracer.frame_reader import BoundedFrameReader
from packages.analysis.tracer.reliability import recompute_track_quality_summary
from packages.analysis.tracer.segment_context import SourceUnavailableError


def apply_assisted_tracking(
    db: Session, project: TracerProject, payload: TracerAssistRequest, current_user: User
) -> TracerAssistResponse:
    base_revision = project.active_swing_revision
    if payload.expected_revision != base_revision:
        raise APIError(409, "TRACK_REVISION_CONFLICT", "軌跡已更新，請重新載入後再編輯")
    base_anchor = project.active_anchor_revision
    try:
        ctx, _segment, _video = _load_segment_context_from_db(db, project.segment_id, project=project)
        if ctx.source_video_path is None or ctx.timeline is None or ctx.timeline.clock_source != "ffprobe_pts":
            raise SourceUnavailableError("缺少可靠的原片影格時間碼")
        reader = BoundedFrameReader(
            source_path=ctx.source_video_path, timeline=ctx.timeline, geometry=ctx.geometry, max_cache_frames=4,
        )
        suggestions = track_from_anchors(
            reader, [AssistAnchor(a.source_pts_us, a.x_norm, a.y_norm) for a in payload.anchors],
            ctx.start_pts_us, ctx.end_pts_us,
        )
    except (ValueError, SourceUnavailableError, OSError, FFmpegError) as exc:
        raise APIError(422, "ASSIST_SOURCE_UNAVAILABLE", "引導點未對齊原片影格，或原片無法解碼") from exc

    points = [
        CanonicalTrackPoint(
            track_id=f"assist_{project.id[:12]}", track_type=TrackType.CLUB_HEAD,
            segment_id=project.segment_id, source_video_id=project.video_id,
            source_pts_us=p.pts_us, source_frame_index=p.frame_index, x_norm=p.x, y_norm=p.y,
            confidence=1.0 if p.manual else 0.5,
            source_type=TrackSourceType.MANUALLY_ANNOTATED if p.manual else TrackSourceType.OPTICAL_FLOW_ESTIMATED,
            position_role=PositionRole.MANUAL_ANCHOR if p.manual else PositionRole.ESTIMATED_PATH,
            occlusion_state=OcclusionState.VISIBLE if p.manual else OcclusionState.UNOBSERVABLE,
            uncertainty_px=p.error_px, evidence_frame_sha256=p.evidence_sha, linked_pts_us=p.linked_pts_us,
            error_flags=["assisted_anchor_v1"] if p.manual else ["assisted_flow_v1", "not_direct_observation"],
            created_by="user" if p.manual else "optical_flow", revision=base_revision,
        )
        for p in suggestions
    ]
    response = TracerAssistResponse(points=points, proposed_count=sum(not p.manual for p in suggestions))
    if not payload.apply:
        return response
    db.refresh(project, with_for_update=True)
    if project.active_swing_revision != base_revision or project.active_anchor_revision != base_anchor:
        raise APIError(409, "TRACK_REVISION_CONFLICT", "軌跡或錨點在預覽後已變更，請重新預覽")
    existing, prior, base_row = load_active_track_points(db, project.id, TrackType.CLUB_HEAD.value, base_revision)
    if base_row is None:
        db.add(TracerTrackRevision(
            project_id=project.id, track_type=TrackType.CLUB_HEAD.value, revision=base_revision,
            status=SwingTrackStatus.NEEDS_REVIEW.value, point_count=0, points_inline_json=[],
            quality_summary_json=prior.model_dump(mode="json"), created_by="system",
        ))
        db.flush()
    new_revision = (db.scalar(select(TracerTrackRevision.revision).where(
        TracerTrackRevision.project_id == project.id,
        TracerTrackRevision.track_type == TrackType.CLUB_HEAD.value,
    ).order_by(desc(TracerTrackRevision.revision)).limit(1)) or 0) + 1

    by_pts = {p.source_pts_us: p for p in existing}
    for point in points:
        if point.source_type == TrackSourceType.MANUALLY_ANNOTATED or point.source_pts_us not in by_pts:
            by_pts[point.source_pts_us] = point
    merged = [by_pts[pts].model_copy(update={"revision": new_revision}) for pts in sorted(by_pts)]
    summary = recompute_track_quality_summary(
        points=merged, track_type=TrackType.CLUB_HEAD, total_frames=max(len(merged), prior.total_frames),
        view_angle=ctx.view_angle, handedness=ctx.handedness,
    )
    summary.end_to_end_eligible = False
    key, sha, _ = save_track_revision_artifact(
        project_id=project.id, track_type=TrackType.CLUB_HEAD.value, revision=new_revision, points=merged,
    )
    db.add(TracerTrackRevision(
        project_id=project.id, track_type=TrackType.CLUB_HEAD.value, revision=new_revision,
        parent_revision=base_revision, status=SwingTrackStatus.MANUAL_ASSISTED.value,
        storage_key=key, artifact_sha256=sha, point_count=len(merged),
        points_inline_json=[p.model_dump(mode="json") for p in merged],
        quality_summary_json=summary.model_dump(mode="json"), created_by="user", note="採用桿頭人工引導與局部光流",
    ))
    db.add(TracerManualEdit(
        project_id=project.id, owner_id=current_user.id, track_type=TrackType.CLUB_HEAD.value,
        base_revision=base_revision, new_revision=new_revision,
        operations_json=[a.model_dump(mode="json") for a in payload.anchors], note="人工接受桿頭輔助追蹤",
    ))
    project.active_swing_revision = new_revision
    project.swing_status = SwingTrackStatus.MANUAL_ASSISTED.value
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise APIError(409, "TRACK_REVISION_CONFLICT", "軌跡已由另一個工作更新，請重新載入") from exc
    return response
