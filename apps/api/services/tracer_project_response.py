from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.config import get_settings
from apps.api.models import SwingSegment, TracerAnchorRevision, TracerProject, TracerRenderRecipe, Video
from apps.api.schemas_tracer import TracerAnchorRevisionResponse, TracerProjectDetailResponse, TracerTrackRevisionResponse
from apps.worker.tracer_tasks import load_active_track_points
from packages.analysis.tracer.contracts import TrackType
from packages.analysis.tracer.fx_schema import RenderRecipeV1, get_preset_recipe
from packages.storage.s3_client import get_storage_service


def build_track_revision_response(
    db: Session,
    project: TracerProject,
    track_type: str,
    revision: int,
) -> TracerTrackRevisionResponse | None:
    pts, summary, row = load_active_track_points(db, project.id, track_type, revision)
    if row is None:
        return None
    return TracerTrackRevisionResponse(
        id=row.id,
        project_id=row.project_id,
        track_type=row.track_type,
        revision=row.revision,
        parent_revision=row.parent_revision,
        status=row.status,
        point_count=len(pts),
        points=pts,
        quality_summary=summary,
        created_by=row.created_by,
        note=row.note,
        created_at=row.created_at,
    )


def build_project_detail_response(
    db: Session,
    project: TracerProject,
) -> TracerProjectDetailResponse:
    video = db.get(Video, project.video_id)
    segment = db.get(SwingSegment, project.segment_id)

    anchor_row = db.scalar(
        select(TracerAnchorRevision).where(
            TracerAnchorRevision.project_id == project.id,
            TracerAnchorRevision.revision == project.active_anchor_revision,
        )
    )
    anchor_resp = (
        TracerAnchorRevisionResponse(
            id=anchor_row.id,
            project_id=anchor_row.project_id,
            revision=anchor_row.revision,
            address_pts_us=anchor_row.address_pts_us,
            top_pts_us=anchor_row.top_pts_us,
            impact_pts_us=anchor_row.impact_pts_us,
            finish_pts_us=anchor_row.finish_pts_us,
            launch_pts_us=anchor_row.launch_pts_us,
            apex_pts_us=anchor_row.apex_pts_us,
            landing_pts_us=anchor_row.landing_pts_us,
            anchors_json=dict(anchor_row.anchors_json or {}),
            created_by=anchor_row.created_by,
            created_at=anchor_row.created_at,
        )
        if anchor_row
        else None
    )

    recipe = get_preset_recipe("studio_neon")
    if project.active_recipe_id:
        rec_row = db.get(TracerRenderRecipe, project.active_recipe_id)
        if rec_row and rec_row.recipe_json:
            recipe = RenderRecipeV1.model_validate(rec_row.recipe_json)

    swing_resp = build_track_revision_response(
        db, project, TrackType.CLUB_HEAD.value, project.active_swing_revision
    )
    shot_resp = build_track_revision_response(
        db, project, TrackType.BALL.value, project.active_shot_revision
    )

    meta = dict(project.metadata_json or {})
    geom = dict(meta.get("geometry") or {})
    if not geom and video is not None:
        rot = int(video.rotation or 0) % 360
        cw = int(video.width or 0)
        ch = int(video.height or 0)
        uw, uh = (ch, cw) if rot in (90, 270) else (cw, ch)
        geom = {
            "coded_width": cw,
            "coded_height": ch,
            "rotation_deg": rot,
            "upright_width": uw,
            "upright_height": uh,
            "fps": float(video.fps_num) / float(video.fps_den) if video.fps_num and video.fps_den else None,
            "is_vfr": bool(video.is_vfr),
        }

    storage = get_storage_service()
    orig_exists = False
    if video and video.storage_key:
        try:
            storage.head_object(video.storage_key)
            orig_exists = True
        except Exception:
            orig_exists = False

    meta["original_video_exists"] = orig_exists
    meta["assist_enabled"] = get_settings().enable_tracer_assist
    orig_stream_url = (
        f"/api/videos/{project.video_id}/stream?source=original"
        if orig_exists
        else None
    )

    clip_start_us = int(meta.get("clip_start_pts_us") or ((segment.start_ms if segment else 0) * 1000))
    clip_end_us = int(meta.get("clip_end_pts_us") or ((segment.end_ms if segment else 3000) * 1000))

    return TracerProjectDetailResponse(
        id=project.id,
        owner_id=project.owner_id,
        session_id=project.session_id,
        video_id=project.video_id,
        segment_id=project.segment_id,
        title=project.title,
        status=project.status,
        swing_status=project.swing_status,
        shot_mode=project.shot_mode,
        active_swing_revision=project.active_swing_revision,
        active_shot_revision=project.active_shot_revision,
        active_anchor_revision=project.active_anchor_revision,
        active_recipe_id=project.active_recipe_id,
        source_video_sha256=project.source_video_sha256,
        coordinate_space_version=project.coordinate_space_version,
        video_stream_url=f"/api/videos/{project.video_id}/stream",
        original_video_stream_url=orig_stream_url,
        clip_start_pts_us=clip_start_us,
        clip_end_pts_us=clip_end_us,
        geometry=geom,
        anchors=anchor_resp,
        recipe=recipe,
        swing_track=swing_resp,
        shot_track=shot_resp,
        metadata_json=meta,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )
