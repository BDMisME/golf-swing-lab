"""
Golf Tracer Studio R4 — Background & Inline Worker Tasks (`apps/worker/tracer_tasks.py`).
負責執行：
1. `ensure_tracer_model_registry`: 盤點本機模型權重雜湊與可用狀態，寫入 `tracer_model_registry`。
2. `run_tracer_analysis_job`: 對 `TracerProject` 對應之高解析原始影片執行 `SwingTracerEngine` 與 `ShotTracerEngine`。
3. `run_tracer_export_job`: 執行單球或 1–10 球批次特效影片匯出 (`export_single_tracer_clip` / `export_batch_tracer_compilation`) 與 `.tracer.json` Sidecar 驗證。
"""

from dataclasses import asdict
from datetime import UTC, datetime
import hashlib
import logging
from pathlib import Path
import tempfile
from typing import Any, TypedDict

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from apps.api.db import SessionLocal
from apps.api.models import (
    PoseArtifact,
    PracticeSession,
    SwingEvent,
    SwingSegment,
    TracerAnchorRevision,
    TracerExportJob,
    TracerJob,
    TracerModelRegistry,
    TracerProject,
    TracerRenderRecipe,
    TracerTrackRevision,
    Video,
)
from packages.analysis.tracer.artifact_cache import (
    load_track_revision_artifact,
    save_track_revision_artifact,
)
from packages.analysis.tracer.clubhead_detector import (
    DEFAULT_CLUBHEAD_MODEL_PATH,
    ClubheadDetector,
)
from packages.analysis.tracer.contracts import (
    CanonicalTrackPoint,
    ShotTrackMode,
    SwingTrackStatus,
    TrackQualitySummary,
    TrackType,
)
from packages.analysis.tracer.fx_schema import (
    AudioMode,
    ExportAspectRatio,
    RenderRecipeV1,
    get_preset_recipe,
)
from packages.analysis.tracer.segment_context import (
    ResolvedSegmentContext,
    SourceUnavailableError,
    resolve_segment_context,
)
from packages.analysis.tracer.shot_detector import (
    DEFAULT_GOLF_BALL_MODEL_PATH,
    ShotBallDetector,
)
from packages.analysis.tracer.shot_tracker import ShotTracerEngine
from packages.analysis.tracer.studio_exporter import (
    ClipExportSpec,
    export_batch_tracer_compilation,
    export_single_tracer_clip,
)
from packages.analysis.tracer.swing_tracker import SwingTracerEngine
from packages.storage.s3_client import get_storage_service

logger = logging.getLogger(__name__)

DEFAULT_POSE_MODEL_PATH = (
    Path.home()
    / "Library"
    / "Application Support"
    / "GolfSwingLab"
    / "models"
    / "yolov8x-pose.pt"
)


def _now() -> datetime:
    return datetime.now(UTC)


def _file_sha256_or_none(path: Path) -> str | None:
    if not path.exists() or path.stat().st_size == 0:
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class _ModelSpec(TypedDict):
    id: str
    model_role: str
    display_name: str
    path: Path
    license_spdx: str
    missing_status: str
    notes: str


def ensure_tracer_model_registry(db: Session) -> list[TracerModelRegistry]:
    """盤點並更新本機 3 個核心 CV 模型之 SHA256 與可用狀態。"""
    specs: list[_ModelSpec] = [
        {
            "id": "golf_ball_yolov8n",
            "model_role": "ball_detector",
            "display_name": "Golf Ball YOLOv8n Detector (Shot Tracer)",
            "path": DEFAULT_GOLF_BALL_MODEL_PATH,
            "license_spdx": "AGPL-3.0-or-later",
            "missing_status": "MODEL_UNAVAILABLE",
            "notes": "專用於高解析度原片之小白球偵測 (classes={0: 'golf_ball'})",
        },
        {
            "id": "yolov8x_pose",
            "model_role": "pose_detector",
            "display_name": "YOLOv8x-Pose 2D Keypoints (ROI & Anchor Prior)",
            "path": DEFAULT_POSE_MODEL_PATH,
            "license_spdx": "AGPL-3.0-or-later",
            "missing_status": "MODEL_UNAVAILABLE",
            "notes": "用於雙手 ROI 引導與揮桿事件定位（絕不直接以手腕冒充桿頭）",
        },
        {
            "id": "swingtrace_yolo11m",
            "model_role": "clubhead_detector",
            "display_name": "SwingTrace YOLO11m Clubhead & Grip Detector",
            "path": DEFAULT_CLUBHEAD_MODEL_PATH,
            "license_spdx": "AGPL-3.0-or-later",
            "missing_status": "BLOCKED_GATED_WEIGHTS",
            "notes": "HuggingFace nishsm/golf-club-detection-swingtrace 處於 Gated 狀態 (HTTP 401)，缺權重時退回桿身幾何端點估算並標記 NEEDS_REVIEW",
        },
    ]

    entries: list[TracerModelRegistry] = []
    for sp in specs:
        p: Path = sp["path"]
        sha = _file_sha256_or_none(p)
        status = "READY" if sha is not None else sp["missing_status"]
        rec = db.get(TracerModelRegistry, sp["id"])
        meta = {
            "exists": p.exists(),
            "size_bytes": p.stat().st_size if p.exists() else 0,
            "notes": sp["notes"],
        }
        if rec is None:
            rec = TracerModelRegistry(
                id=sp["id"],
                model_role=sp["model_role"],
                display_name=sp["display_name"],
                weights_path=str(p),
                weights_sha256=sha,
                license_spdx=sp["license_spdx"],
                availability_status=status,
                metadata_json=meta,
            )
            db.add(rec)
        else:
            rec.weights_path = str(p)
            rec.weights_sha256 = sha
            rec.availability_status = status
            rec.metadata_json = meta
            rec.updated_at = _now()
        entries.append(rec)

    db.commit()
    return entries


def _load_segment_context_from_db(
    db: Session,
    segment_id: str,
    project: TracerProject | None = None,
    snapshot: dict[str, Any] | None = None,
) -> tuple[ResolvedSegmentContext, SwingSegment, Video]:
    segment = db.get(SwingSegment, segment_id)
    if segment is None:
        raise ValueError(f"找不到揮桿片段: {segment_id}")
    video = db.get(Video, segment.video_id)
    if video is None:
        raise ValueError(f"找不到原始影片記錄: {segment.video_id}")

    if project and (project.video_id != video.id or project.owner_id != segment.owner_id or project.owner_id != video.owner_id):
        raise ValueError("Studio 與原片歸屬不符")
    if snapshot and (
        snapshot["version"] != 1 or snapshot["segment_id"] != segment.id or snapshot["video_id"] != video.id
        or snapshot["source_sha256"] != video.sha256 or snapshot["source_storage_key"] != video.storage_key
    ):
        raise ValueError("匯出原片已變更，請重新建立匯出")

    events = list(
        db.scalars(select(SwingEvent).where(SwingEvent.segment_id == segment.id)).all()
    )
    event_dicts = [
        {"event_name": ev.event_name, "time_ms": ev.time_ms, "confidence": ev.confidence}
        for ev in events
    ]
    pose_art = db.scalar(select(PoseArtifact).where(PoseArtifact.segment_id == segment.id))
    keyframes = list(pose_art.keyframes_json) if (pose_art and pose_art.keyframes_json) else []
    q_meta = dict(pose_art.quality_metadata) if (pose_art and pose_art.quality_metadata) else {}
    sess = db.get(PracticeSession, video.session_id)

    view_angle = str(q_meta.get("view_angle") or (sess.camera_angle if sess else None) or "DTL")
    handedness = str(q_meta.get("handedness") or (sess.handedness if sess else None) or "right")

    # P1-2: 若專案已有作用中之 TracerAnchorRevision，傳入 anchor_override 使重新分析使用 Studio 修正之 Impact/Top/Launch 錨點
    anchor_override: dict[str, Any] | None = None
    if project is not None:
        active_anchor = db.scalar(
            select(TracerAnchorRevision).where(
                TracerAnchorRevision.project_id == project.id,
                TracerAnchorRevision.revision == (snapshot["anchor_revision"] if snapshot else project.active_anchor_revision),
            )
        )
        if active_anchor is not None:
            a_json = dict(active_anchor.anchors_json or {})
            anchor_override = {
                "id": active_anchor.id,
                "revision": active_anchor.revision,
                "created_by": active_anchor.created_by,
                "address_pts_us": active_anchor.address_pts_us,
                "top_pts_us": active_anchor.top_pts_us,
                "impact_pts_us": active_anchor.impact_pts_us,
                "finish_pts_us": active_anchor.finish_pts_us,
                "launch_pts_us": active_anchor.launch_pts_us,
                "launch_xy_norm": a_json.get("launch_xy_norm"),
            }

    ctx = resolve_segment_context(
        segment_id=segment.id,
        video_id=video.id,
        source_storage_key=video.storage_key,
        proxy_storage_key=video.proxy_storage_key,
        source_sha256=video.sha256,
        start_ms=snapshot["start_ms"] if snapshot else segment.start_ms,
        end_ms=snapshot["end_ms"] if snapshot else segment.end_ms,
        events=snapshot["events"] if snapshot else event_dicts,
        pose_keyframes=keyframes,
        view_angle=view_angle,
        handedness=handedness,
        anchor_override=anchor_override,
    )
    return ctx, segment, video


def run_tracer_analysis_job(
    job_id: str,
    project_id: str,
    run_swing: bool = True,
    run_shot: bool = True,
    club_detector: ClubheadDetector | None = None,
    ball_detector: ShotBallDetector | None = None,
) -> dict[str, Any]:
    """
    執行單一 `TracerProject` 之自動 Swing Tracer 與 Shot Tracer 觀測推論。
    """
    with SessionLocal() as db:
        job = db.get(TracerJob, job_id)
        project = db.get(TracerProject, project_id)
        if job is None or project is None or job.project_id != project.id or job.owner_id != project.owner_id:
            return {"status": "failed", "error": "PROJECT_NOT_FOUND"}
        claim = db.execute(update(TracerJob).where(
            TracerJob.id == job_id, TracerJob.state == "queued"
        ).values(state="running", progress_pct=10.0, stage_message="正在檢驗原片與解碼時鐘"))
        db.commit()
        if getattr(claim, "rowcount", 0) != 1:
            db.refresh(job)
            return {"status": job.state}
        ensure_tracer_model_registry(db)

        project.status = "analyzing"
        db.commit()

        try:
            ctx, _seg, video = _load_segment_context_from_db(db, project.segment_id, project=project)
        except SourceUnavailableError as exc:
            project.status = "source_unavailable"
            project.swing_status = SwingTrackStatus.MODEL_UNAVAILABLE.value
            project.shot_mode = ShotTrackMode.UNAVAILABLE.value
            if job is not None:
                job.state = "failed"
                job.error_code = exc.code
                job.error_message = str(exc)
                job.stage_message = str(exc)
            db.commit()
            return {"status": "source_unavailable", "error_code": exc.code, "message": str(exc)}
        except Exception as exc:
            project.status = "failed"
            if job is not None:
                job.state = "failed"
                job.error_code = "CONTEXT_RESOLVE_ERROR"
                job.error_message = str(exc)
            db.commit()
            return {"status": "failed", "error": str(exc)}

        project.source_video_sha256 = ctx.source_sha256 or video.sha256 or ""
        project.metadata_json = {
            **(project.metadata_json or {}),
            "geometry": {
                "coded_width": ctx.geometry.coded_width,
                "coded_height": ctx.geometry.coded_height,
                "rotation_deg": ctx.geometry.rotation_deg,
                "upright_width": ctx.geometry.upright_width,
                "upright_height": ctx.geometry.upright_height,
                "fps": ctx.timeline.nominal_fps if ctx.timeline is not None else 30.0,
                "is_vfr": ctx.timeline.is_vfr if ctx.timeline is not None else False,
            },
            "clip_start_pts_us": ctx.start_pts_us,
            "clip_end_pts_us": ctx.end_pts_us,
            "view_angle": ctx.view_angle,
            "handedness": ctx.handedness,
            "top_source": ctx.top_source,
            "impact_source": ctx.impact_source,
            "anchor_source": ctx.anchor_source,
        }

        # 確保有初始錨點修訂版 (Revision 1)，但不覆蓋使用者已建立之 Revision > 1
        active_anchor_row = db.scalar(
            select(TracerAnchorRevision).where(
                TracerAnchorRevision.project_id == project.id,
                TracerAnchorRevision.revision == project.active_anchor_revision,
            )
        )
        if active_anchor_row is None:
            active_anchor_row = TracerAnchorRevision(
                project_id=project.id,
                revision=1,
                address_pts_us=ctx.address_pts_us,
                top_pts_us=ctx.top_pts_us,
                impact_pts_us=ctx.impact_pts_us,
                finish_pts_us=ctx.finish_pts_us,
                launch_pts_us=ctx.impact_pts_us,
                apex_pts_us=None,
                landing_pts_us=None,
                anchors_json={
                    "artistic_extension_enabled": False,
                    "launch_xy_norm": None,
                    "apex_xy_norm": None,
                    "landing_xy_norm": None,
                },
                created_by="system",
            )
            db.add(active_anchor_row)
            project.active_anchor_revision = 1
            db.commit()

        initial_swing_rev = project.active_swing_revision
        initial_shot_rev = project.active_shot_revision
        initial_anchor_rev = project.active_anchor_revision

        # 1. 執行 Swing Tracer
        swing_summary_dict: dict[str, Any] = {}
        if run_swing:
            if job is not None:
                job.progress_pct = 35.0
                job.stage_message = "正在執行 Swing Tracer 桿頭/桿身幾何追蹤..."
                db.commit()

            swing_engine = SwingTracerEngine(club_detector=club_detector)
            swing_res = swing_engine.trace_segment(ctx)
            if swing_res.status == SwingTrackStatus.AUTO_TRACED:
                swing_res.status = SwingTrackStatus.NEEDS_REVIEW
                swing_res.quality_summary.status = SwingTrackStatus.NEEDS_REVIEW.value
                swing_res.quality_summary.end_to_end_eligible = False
                swing_res.quality_summary.rejection_reasons.append("gate_2_not_validated")
            db.refresh(project, with_for_update=True)
            may_promote_swing = (
                project.active_swing_revision == initial_swing_rev
                and project.active_anchor_revision == initial_anchor_rev
                and project.swing_status != SwingTrackStatus.MANUAL_ASSISTED.value
            )
            next_swing_rev = _get_next_track_revision_num(db, project.id, TrackType.CLUB_HEAD.value)
            pts_for_rev = [
                p.model_copy(update={"revision": next_swing_rev}) for p in swing_res.points
            ]
            s_key, s_sha, _s_size = save_track_revision_artifact(
                project_id=project.id,
                track_type=TrackType.CLUB_HEAD.value,
                revision=next_swing_rev,
                points=pts_for_rev,
            )
            swing_summary_dict = swing_res.quality_summary.model_dump(mode="json")
            swing_rev_row = TracerTrackRevision(
                project_id=project.id,
                track_type=TrackType.CLUB_HEAD.value,
                revision=next_swing_rev,
                parent_revision=None,
                status=swing_res.status.value,
                storage_key=s_key,
                artifact_sha256=s_sha,
                point_count=len(pts_for_rev),
                points_inline_json=[p.model_dump(mode="json") for p in pts_for_rev],
                quality_summary_json=swing_summary_dict,
                created_by="model",
                note=swing_res.quality_summary.notes,
            )
            db.add(swing_rev_row)
            if may_promote_swing:
                project.active_swing_revision = next_swing_rev
                project.swing_status = swing_res.status.value
            db.commit()

        # 2. 執行 Shot Tracer
        shot_summary_dict: dict[str, Any] = {}
        if run_shot:
            if job is not None:
                job.progress_pct = 70.0
                job.stage_message = "正在執行高解析度原片 Shot Tracer 飛球初段偵測與光流追蹤..."
                db.commit()

            shot_engine = ShotTracerEngine(ball_detector=ball_detector)
            shot_res = shot_engine.trace_segment(ctx)
            if shot_res.mode in {ShotTrackMode.AUTO_OBSERVED, ShotTrackMode.AUTO_ASSISTED}:
                shot_res.mode = ShotTrackMode.UNAVAILABLE
                shot_res.quality_summary = TrackQualitySummary(
                    track_type=TrackType.BALL, status=ShotTrackMode.UNAVAILABLE.value,
                    total_frames=shot_res.quality_summary.total_frames,
                    rejection_reasons=["gate_3_not_validated"], notes="高速素材與雙人標註尚未通過獨立驗證。",
                )
                shot_res.points = []
            db.refresh(project, with_for_update=True)
            may_promote_shot = (
                project.active_shot_revision == initial_shot_rev
                and project.active_anchor_revision == initial_anchor_rev
                and project.shot_mode not in {ShotTrackMode.MANUAL_ANCHORED.value, ShotTrackMode.ARTISTIC_EXTENSION.value}
            )
            next_shot_rev = _get_next_track_revision_num(db, project.id, TrackType.BALL.value)
            ball_pts_for_rev = [
                p.model_copy(update={"revision": next_shot_rev}) for p in shot_res.points
            ]
            b_key, b_sha, _b_size = save_track_revision_artifact(
                project_id=project.id,
                track_type=TrackType.BALL.value,
                revision=next_shot_rev,
                points=ball_pts_for_rev,
            )
            shot_summary_dict = shot_res.quality_summary.model_dump(mode="json")
            shot_rev_row = TracerTrackRevision(
                project_id=project.id,
                track_type=TrackType.BALL.value,
                revision=next_shot_rev,
                parent_revision=None,
                status=shot_res.mode.value,
                storage_key=b_key,
                artifact_sha256=b_sha,
                point_count=len(ball_pts_for_rev),
                points_inline_json=[p.model_dump(mode="json") for p in ball_pts_for_rev],
                quality_summary_json=shot_summary_dict,
                created_by="model",
                note=shot_res.quality_summary.notes,
            )
            db.add(shot_rev_row)
            if may_promote_shot:
                project.active_shot_revision = next_shot_rev
                project.shot_mode = shot_res.mode.value
            db.commit()

        # 更新專案與任務最終狀態
        if (
            project.swing_status == SwingTrackStatus.AUTO_TRACED.value
            and project.shot_mode == ShotTrackMode.AUTO_OBSERVED.value
        ):
            project.status = "ready"
        else:
            project.status = "needs_review"

        if job is not None:
            job.state = "completed"
            job.progress_pct = 100.0
            job.stage_message = "自動追蹤分析完成"
            job.result_summary_json = {
                "swing_status": project.swing_status,
                "shot_mode": project.shot_mode,
                "swing_quality": swing_summary_dict,
                "shot_quality": shot_summary_dict,
            }
        db.commit()
        return {
            "status": project.status,
            "swing_status": project.swing_status,
            "shot_mode": project.shot_mode,
        }


def _get_next_track_revision_num(db: Session, project_id: str, track_type: str) -> int:
    revs = list(
        db.scalars(
            select(TracerTrackRevision.revision).where(
                TracerTrackRevision.project_id == project_id,
                TracerTrackRevision.track_type == track_type,
            )
        ).all()
    )
    return (max(revs) + 1) if revs else 1


def load_active_track_points(
    db: Session,
    project_id: str,
    track_type: str,
    revision: int,
) -> tuple[list[CanonicalTrackPoint], TrackQualitySummary, TracerTrackRevision | None]:
    row = db.scalar(
        select(TracerTrackRevision).where(
            TracerTrackRevision.project_id == project_id,
            TracerTrackRevision.track_type == track_type,
            TracerTrackRevision.revision == revision,
        )
    )
    if row is None:
        empty_summary = TrackQualitySummary(
            track_type=TrackType(track_type),
            status="UNAVAILABLE" if track_type == TrackType.BALL.value else "NEEDS_REVIEW",
        )
        return [], empty_summary, None

    points: list[CanonicalTrackPoint] = []
    if row.points_inline_json:
        points = [CanonicalTrackPoint.model_validate(item) for item in row.points_inline_json]
    elif row.storage_key:
        points = load_track_revision_artifact(row.storage_key, expected_sha256=row.artifact_sha256)

    q_summary = (
        TrackQualitySummary.model_validate(row.quality_summary_json)
        if row.quality_summary_json
        else TrackQualitySummary(track_type=TrackType(track_type), status=row.status)
    )
    return points, q_summary, row


def run_tracer_export_job(export_id: str) -> dict[str, Any]:
    """
    執行單一或批次 (1–10 球) `TracerExportJob` 渲染匯出任務。
    """
    with SessionLocal() as db:
        exp_job = db.get(TracerExportJob, export_id)
        if exp_job is None:
            return {"status": "failed", "error": "EXPORT_JOB_NOT_FOUND"}

        claim = db.execute(update(TracerExportJob).where(
            TracerExportJob.id == export_id, TracerExportJob.state == "queued"
        ).values(state="running"))
        db.commit()
        if getattr(claim, "rowcount", 0) != 1:
            db.refresh(exp_job)
            return {"status": exp_job.state}

        try:
            proj_ids = list(exp_job.project_ids_json or [])
            if not proj_ids and exp_job.project_id:
                proj_ids = [exp_job.project_id]

            if not proj_ids or len(proj_ids) > 10:
                raise ValueError(f"匯出專案數量必須介於 1 至 10，收到: {len(proj_ids)}")

            clip_specs: list[ClipExportSpec] = []
            override_recipe_dict = dict(exp_job.recipe_snapshot_json or {})

            snapshots = exp_job.clip_snapshots_json
            if snapshots is not None and [clip["project_id"] for clip in snapshots] != proj_ids:
                raise ValueError("匯出版本的專案順序不一致")

            for index, pid in enumerate(proj_ids):
                snapshot = snapshots[index] if snapshots is not None else None
                project = db.get(TracerProject, pid)
                if project is None or project.owner_id != exp_job.owner_id:
                    raise ValueError("找不到可使用的匯出專案")
                ctx, _seg, video = _load_segment_context_from_db(db, project.segment_id, project=project, snapshot=snapshot)
                if ctx.source_video_path is None:
                    raise ValueError(f"找不到專案 {pid} 之原始高解析影片本機路徑")

                swing_pts, swing_q, _ = load_active_track_points(
                    db, project.id, TrackType.CLUB_HEAD.value, snapshot["swing_revision"] if snapshot else project.active_swing_revision
                )
                shot_pts, shot_q, _ = load_active_track_points(
                    db, project.id, TrackType.BALL.value, snapshot["shot_revision"] if snapshot else project.active_shot_revision
                )

                anchor_row = db.scalar(
                    select(TracerAnchorRevision).where(
                        TracerAnchorRevision.project_id == project.id,
                        TracerAnchorRevision.revision == (snapshot["anchor_revision"] if snapshot else project.active_anchor_revision),
                    )
                )
                top_pts_us = anchor_row.top_pts_us if anchor_row else ctx.top_pts_us
                impact_pts_us = anchor_row.impact_pts_us if anchor_row else ctx.impact_pts_us

                if snapshot is not None:
                    recipe = RenderRecipeV1.model_validate(snapshot["recipe"])
                elif override_recipe_dict and "swing_tracer" in override_recipe_dict:
                    recipe = RenderRecipeV1.model_validate(override_recipe_dict)
                elif project.active_recipe_id:
                    rec_row = db.get(TracerRenderRecipe, project.active_recipe_id)
                    recipe = (
                        RenderRecipeV1.model_validate(rec_row.recipe_json)
                        if (rec_row and rec_row.recipe_json)
                        else get_preset_recipe("studio_neon")
                    )
                else:
                    recipe = get_preset_recipe("studio_neon")

                recipe.export_format.aspect_ratio = ExportAspectRatio(exp_job.aspect_ratio)
                recipe.export_format.fps = 30 if exp_job.fps == 30 else 60
                recipe.export_format.audio_mode = AudioMode(exp_job.audio_mode)

                clip_specs.append(
                    ClipExportSpec(
                        project_id=project.id,
                        segment_id=project.segment_id,
                        source_video_id=project.video_id,
                        source_video_path=ctx.source_video_path,
                        source_video_sha256=ctx.source_sha256 or video.sha256,
                        geometry=ctx.geometry,
                        start_pts_us=ctx.start_pts_us,
                        end_pts_us=ctx.end_pts_us,
                        top_pts_us=top_pts_us,
                        impact_pts_us=impact_pts_us,
                        swing_points=swing_pts,
                        shot_points=shot_pts,
                        swing_quality=swing_q,
                        shot_quality=shot_q,
                        recipe=recipe,
                        has_audio_stream=bool(getattr(video, "has_audio", True)),
                    )
                )

            with tempfile.TemporaryDirectory(prefix="gsl_tracer_export_out_") as tmp_dir_str:
                tmp_dir = Path(tmp_dir_str)
                local_mp4 = tmp_dir / f"tracer_export_{exp_job.id}.mp4"
                local_sidecar = tmp_dir / f"tracer_export_{exp_job.id}.tracer.json"

                if len(clip_specs) == 1:
                    artifact = export_single_tracer_clip(
                        spec=clip_specs[0],
                        output_mp4_path=local_mp4,
                        sidecar_json_path=local_sidecar,
                    )
                else:
                    artifact = export_batch_tracer_compilation(
                        clip_specs=clip_specs,
                        output_mp4_path=local_mp4,
                        sidecar_json_path=local_sidecar,
                    )

                storage = get_storage_service()
                mp4_key = f"exports/tracer/{exp_job.owner_id}/{exp_job.id}.mp4"
                sidecar_key = f"exports/tracer/{exp_job.owner_id}/{exp_job.id}.tracer.json"

                storage.put_file(mp4_key, local_mp4, content_type="video/mp4")
                storage.put_file(sidecar_key, local_sidecar, content_type="application/json")

                exp_job.state = "completed"
                exp_job.mp4_storage_key = mp4_key
                exp_job.sidecar_storage_key = sidecar_key
                exp_job.mp4_sha256 = artifact.mp4_sha256
                exp_job.sidecar_sha256 = artifact.sidecar_sha256
                exp_job.size_bytes = artifact.mp4_size_bytes
                exp_job.duration_ms = artifact.duration_ms
                exp_job.output_width = artifact.output_width
                exp_job.output_height = artifact.output_height
                exp_job.has_audio_stream = artifact.has_audio_in_output
                exp_job.parity_report_json = asdict(artifact.parity_report)
                exp_job.sidecar_payload_json = artifact.sidecar_payload
                exp_job.updated_at = _now()
                db.commit()

                return {
                    "status": "completed",
                    "export_id": exp_job.id,
                    "mp4_sha256": artifact.mp4_sha256,
                    "parity": asdict(artifact.parity_report),
                }
        except Exception as exc:
            logger.exception("Tracer 匯出任務失敗 (%s): %s", export_id, exc)
            exp_job.state = "failed"
            exp_job.error_message = str(exc)
            exp_job.updated_at = _now()
            db.commit()
            return {"status": "failed", "error": str(exc)}
