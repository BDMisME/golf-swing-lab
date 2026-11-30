"""依場次日期、球友及球桿取得個人節奏樣本。"""

from typing import TYPE_CHECKING

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, selectinload

from apps.api.config import get_settings
from apps.api.models import (
    PoseArtifact,
    PracticeSession,
    SwingMetric,
    SwingScore,
    SwingSegment,
    Video,
)
from packages.analysis.coach import coaching_eligible
from packages.analysis.scoring.engine import DEFAULT_WEIGHTS, compute_swing_score
from packages.analysis.tempo import TempoSample, candidate_tempo_ratios, measured_tempo

if TYPE_CHECKING:
    from packages.analysis.detection.scanner import CandidateSegmentResult


def club_tempo_ratios(
    db: Session,
    session: PracticeSession,
    *,
    exclude_segment_id: str | None = None,
) -> tuple[list[float], list[float]]:
    prior: list[float] = []
    current: list[float] = []
    query = (
        select(
            PracticeSession.id,
            SwingSegment.id,
            SwingSegment.review_flags_json,
            PoseArtifact.quality_metadata,
            SwingMetric.value,
            SwingMetric.confidence,
        )
        .select_from(SwingMetric)
        .join(SwingSegment, SwingMetric.segment_id == SwingSegment.id)
        .join(Video, SwingSegment.video_id == Video.id)
        .join(PracticeSession, Video.session_id == PracticeSession.id)
        .outerjoin(PoseArtifact, PoseArtifact.segment_id == SwingSegment.id)
        .where(
            PracticeSession.owner_id == session.owner_id,
            func.upper(func.trim(PracticeSession.club)) == session.club.strip().upper(),
            or_(
                PracticeSession.date < session.date,
                and_(
                    PracticeSession.date == session.date,
                    PracticeSession.created_at <= session.created_at,
                ),
            ),
            SwingSegment.label == "valid_swing",
            SwingSegment.review_status.not_in(["needs_review", "rejected"]),
            SwingMetric.metric_key == "backswing_downswing_ratio",
            SwingMetric.confidence >= 0.65,
        )
    )
    for session_id, segment_id, flags, quality, value, confidence in db.execute(query):
        if segment_id == exclude_segment_id:
            continue
        if not coaching_eligible(
            {"label": "valid_swing", "review_flags": flags, "quality_metadata": quality}
        ):
            continue
        ratio = measured_tempo(value, confidence)
        if ratio is not None:
            (current if session_id == session.id else prior).append(ratio)
    return prior, current


def scoring_tempo_sample(
    db: Session,
    video: Video,
    candidates: list["CandidateSegmentResult"],
    *,
    exclude_segment_id: str | None = None,
) -> TempoSample:
    session = db.get(PracticeSession, video.session_id)
    if session is None:
        return TempoSample.from_ratios([])
    prior, current = club_tempo_ratios(db, session, exclude_segment_id=exclude_segment_id)
    if len(prior) >= 3:
        return TempoSample.from_ratios(prior)
    return TempoSample.from_ratios(current + candidate_tempo_ratios(candidates))


def lock_tempo_session(db: Session, session_id: str) -> None:
    # Two videos may finish together. Publish their scores against one session sample.
    db.execute(
        select(PracticeSession.id).where(PracticeSession.id == session_id).with_for_update()
    ).scalar_one()


def rescore_segment(
    db: Session, seg: SwingSegment, weights: dict[str, float] | None, sample: TempoSample
) -> None:
    art = seg.pose_artifact
    quality = art.quality_metadata if art else {}
    metrics = [
        {
            "metric_key": m.metric_key,
            "value": m.value,
            "unit": m.unit,
            "confidence": m.confidence,
            "source": m.source,
            "observability": m.observability,
        }
        for m in seg.metrics
        if m.metric_key != "head_displacement_ratio" or quality.get("head_coverage_checked")
    ]
    result = compute_swing_score(
        metrics,
        quality,
        weights,
        get_settings().scoring_version,
        label=seg.label,
        tempo_sample=sample,
    )
    db.add(
        SwingScore(
            segment_id=seg.id,
            score_version=result.score_version,
            overall_nullable=result.overall_nullable,
            ig_visual_score=result.ig_visual_score,
            partial_score=result.partial_score,
            subscores_json=result.subscores,
            coverage=result.coverage,
            confidence=result.confidence,
            explanation=result.explanation,
        )
    )


def refresh_session_tempo(db: Session, video: Video) -> None:
    """In the same transaction, update current-version scores whose personal baseline changed."""
    db.flush()
    sample = scoring_tempo_sample(db, video, [])
    query = (
        select(SwingSegment)
        .join(Video)
        .where(Video.session_id == video.session_id, SwingSegment.label == "valid_swing")
        .options(
            selectinload(SwingSegment.scores),
            selectinload(SwingSegment.metrics),
            selectinload(SwingSegment.pose_artifact),
        )
        .execution_options(populate_existing=True)
    )
    version = get_settings().scoring_version
    for seg in db.scalars(query):
        score = max(seg.scores, key=lambda row: (row.computed_at, row.id), default=None)
        if not score or (
            score.score_version != version and not score.score_version.startswith(version + "-")
        ):
            continue
        tempo = (score.subscores_json or {}).get("tempo_consistency") or {}
        if measured_tempo(tempo.get("raw_value"), tempo.get("confidence")) is None:
            continue
        if (tempo.get("baseline_ratio"), tempo.get("baseline_count")) == (
            sample.median,
            sample.count if sample.median is not None else None,
        ):
            continue
        weights = {
            key: item["weight"]
            for key, item in score.subscores_json.items()
            if key in DEFAULT_WEIGHTS and "weight" in item
        }
        rescore_segment(db, seg, weights, sample)
