from pathlib import Path

from sqlalchemy.orm import Session

from apps.api.db import Base, build_engine
from apps.api.models import PracticeSession, SwingSegment, TracerProject, TracerRenderRecipe, User, Video
from apps.api.services.swing_preservation import replaceable_segments
from apps.api.services.tracer_exports import snapshot_tracer_clip
from packages.analysis.tracer.fx_schema import get_preset_recipe


def test_reanalysis_preserves_studio_segment_and_export_is_bound_to_submission(tmp_path: Path) -> None:
    engine = build_engine(f"sqlite:///{tmp_path / 'data.sqlite'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user = User(email="u@example.test", username="球友", password_hash="unused", role="user")
        db.add(user)
        db.flush()
        session = PracticeSession(owner_id=user.id, title="測試", date="2026-11-15")
        db.add(session)
        db.flush()
        video = Video(owner_id=user.id, session_id=session.id, storage_key="raw/fixture.mp4", original_name="fixture.mp4", mime="video/mp4")
        db.add(video)
        db.flush()
        keep = SwingSegment(owner_id=user.id, video_id=video.id, sequence_no=1, start_ms=10, end_ms=500)
        replace = SwingSegment(owner_id=user.id, video_id=video.id, sequence_no=2, start_ms=520, end_ms=950)
        db.add_all([keep, replace])
        db.flush()
        project = TracerProject(
            owner_id=user.id, video_id=video.id, session_id=session.id, segment_id=keep.id,
            active_anchor_revision=3, active_swing_revision=4,
        )
        db.add(project)
        db.flush()
        recipe = TracerRenderRecipe(
            project_id=project.id, owner_id=user.id, preset_id="studio_neon", name="預設",
            recipe_json=get_preset_recipe("studio_neon").model_dump(mode="json"),
        )
        db.add(recipe)
        db.flush()
        project.active_recipe_id = recipe.id
        db.flush()

        preserved, replaceable = replaceable_segments(db, video)
        assert [row.id for row in preserved] == [keep.id]
        assert [row.id for row in replaceable] == [replace.id]
        snap = snapshot_tracer_clip(db, project, user.id, {})
        project.active_anchor_revision = 5
        project.active_swing_revision = 8
        keep.start_ms = 100
        changed = snapshot_tracer_clip(db, project, user.id, {})
        assert (snap["start_ms"], snap["anchor_revision"], snap["swing_revision"]) == (10, 3, 4)
        assert (changed["start_ms"], changed["anchor_revision"], changed["swing_revision"]) == (100, 5, 8)
    engine.dispose()


def test_assist_preview_apply_and_rollback(tmp_path: Path, monkeypatch) -> None:
    import subprocess

    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    from apps.api.auth import create_session_token
    from apps.api.config import get_settings
    from apps.api.db import get_db
    from apps.api.main import app
    from packages.storage.s3_client import get_storage_service

    settings = get_settings()
    monkeypatch.setattr(settings, "enable_tracer_assist", True)
    monkeypatch.setattr(settings, "storage_provider", "local")
    monkeypatch.setattr(settings, "local_storage_dir", str(tmp_path / "storage"))
    get_storage_service.cache_clear()
    video_file = tmp_path / "cadence.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=60",
        "-t", "0.4", "-c:v", "libx264", "-y", str(video_file),
    ], check=True)
    media_key = "raw/assist-fixture.mp4"
    get_storage_service().put_file(media_key, video_file, "video/mp4")
    engine = build_engine(f"sqlite:///{tmp_path / 'assist.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    with sessions.begin() as db:
        user = User(email="u@example.test", username="球友", password_hash="unused", role="user")
        db.add(user)
        db.flush()
        session = PracticeSession(owner_id=user.id, title="測試", date="2026-11-15")
        db.add(session)
        db.flush()
        video = Video(owner_id=user.id, session_id=session.id, storage_key=media_key, original_name="cadence.mp4", mime="video/mp4")
        db.add(video)
        db.flush()
        swing = SwingSegment(owner_id=user.id, video_id=video.id, sequence_no=1, start_ms=0, end_ms=350)
        db.add(swing)
        db.flush()
        token, swing_id = create_session_token(user), swing.id

    def db_dependency():
        with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, db_dependency)
    try:
        client = TestClient(app)
        headers = {"Authorization": f"Bearer {token}"}
        project = client.post("/api/tracer/projects", headers=headers, json={"segment_id": swing_id, "auto_analyze": False})
        assert project.status_code == 200, project.text
        project_id = project.json()["id"]
        url = f"/api/tracer/projects/{project_id}"
        anchor = {"anchors": [{"source_pts_us": 100_000, "x_norm": 0.5, "y_norm": 0.5}], "expected_revision": 1}
        preview = client.post(f"{url}/assist", headers=headers, json=anchor)
        assert preview.status_code == 200, preview.text
        pts = preview.json()["points"]
        assert any(p["source_type"] == "manually_annotated" for p in pts)
        assert all(p["source_type"] in {"manually_annotated", "optical_flow_estimated"} for p in pts)
        assert client.get(url, headers=headers).json()["swing_track"] is None

        accepted = client.post(f"{url}/assist", headers=headers, json={**anchor, "apply": True})
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["project"]["swing_status"] == "MANUAL_ASSISTED"
        assert accepted.json()["project"]["active_swing_revision"] == 2
        assert client.post(f"{url}/assist", headers=headers, json={**anchor, "apply": True}).status_code == 409
        rollback = client.post(f"{url}/tracks/club_head/rollback/1", headers=headers)
        assert rollback.status_code == 200, rollback.text
        assert rollback.json()["active_swing_revision"] == 1
    finally:
        get_storage_service.cache_clear()
        engine.dispose()
