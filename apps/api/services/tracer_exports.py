from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.models import SwingEvent, SwingSegment, TracerProject, TracerRenderRecipe, Video
from packages.analysis.tracer.fx_schema import get_preset_recipe


def snapshot_tracer_clip(
    db: Session, project: TracerProject, owner_id: str, recipe_override: dict[str, Any]
) -> dict[str, Any]:
    segment = db.get(SwingSegment, project.segment_id)
    video = db.get(Video, project.video_id)
    if (
        segment is None or video is None or segment.video_id != video.id
        or project.owner_id != owner_id or segment.owner_id != owner_id or video.owner_id != owner_id
    ):
        raise ValueError("專案來源已移除或不屬於目前帳號")
    recipe = db.get(TracerRenderRecipe, project.active_recipe_id) if project.active_recipe_id else None
    if recipe and (recipe.project_id != project.id or recipe.owner_id != owner_id):
        raise ValueError("專案與匯出配方不相符")
    events = db.scalars(select(SwingEvent).where(SwingEvent.segment_id == segment.id))
    return {
        "version": 1,
        "project_id": project.id,
        "segment_id": segment.id,
        "video_id": video.id,
        "source_sha256": video.sha256,
        "source_storage_key": video.storage_key,
        "start_ms": segment.start_ms,
        "end_ms": segment.end_ms,
        "events": [
            {"event_name": event.event_name, "time_ms": event.time_ms, "confidence": event.confidence}
            for event in events
        ],
        "swing_revision": project.active_swing_revision,
        "shot_revision": project.active_shot_revision,
        "anchor_revision": project.active_anchor_revision,
        "recipe": recipe_override or (recipe.recipe_json if recipe else get_preset_recipe("studio_neon").model_dump(mode="json")),
    }
