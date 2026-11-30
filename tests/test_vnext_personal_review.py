"""復盤的資料資格、同球桿基準、逐影片證據及單場重算。"""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from apps.api.auth import create_session_token
from apps.api.db import Base, build_engine, get_db
from apps.api.main import app
from apps.api.models import (
    PracticeSession,
    SwingEvent,
    SwingMetric,
    SwingScore,
    SwingSegment,
    User,
    Video,
)
from apps.api.services.personal_tempo import refresh_session_tempo
from packages.analysis.scoring.engine import compute_swing_score


@pytest.fixture
def review(monkeypatch):
    engine = build_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, autoflush=False)

    def override():
        with sessions() as sql:
            yield sql

    monkeypatch.setitem(app.dependency_overrides, get_db, override)
    with sessions() as db:
        golfer = User(email="player@example.test", username="球友", password_hash="unused")
        other = User(email="other@example.test", username="同場球友", password_hash="unused")
        db.add_all([golfer, other])
        db.commit()
        client = TestClient(
            app, headers={"Authorization": "Bearer " + create_session_token(golfer)}
        )
        yield client, db, golfer, other
    engine.dispose()


def practice(db, owner, date, club="7I"):
    session = PracticeSession(owner_id=owner.id, date=date, club=club)
    db.add(session)
    db.flush()
    return session


def video(db, session, name="fixture.mp4"):
    item = Video(
        owner_id=session.owner_id,
        session_id=session.id,
        original_name=name,
        mime="video/mp4",
        storage_key=name,
        duration_ms=15000,
        ingest_status="ready",
    )
    db.add(item)
    db.flush()
    return item


def segment(
    db, vid, ratio, score=50.0, seq=1, review_status="auto_accepted", confidence=0.9, flags=None
):
    item = SwingSegment(
        video_id=vid.id,
        owner_id=vid.owner_id,
        start_ms=1000,
        end_ms=3000,
        sequence_no=seq,
        review_status=review_status,
        review_flags_json=flags or [],
    )
    db.add(item)
    db.flush()
    db.add(
        SwingMetric(
            segment_id=item.id,
            metric_key="backswing_downswing_ratio",
            value=ratio,
            confidence=confidence,
        )
    )
    db.add(
        SwingEvent(segment_id=item.id, event_name="impact_estimated", time_ms=2210, confidence=0.9)
    )
    db.add(
        SwingScore(
            segment_id=item.id,
            overall_nullable=67.7,
            score_version="score-v2.3",
            subscores_json={
                "head_stability": {"score": score, "raw_value": 0.2, "confidence": 0.9}
            },
        )
    )
    return item


def test_same_club_and_real_event_in_second_video(review):
    client, db, golfer, other = review
    past = video(db, practice(db, golfer, "2026-11-01", " 7i "))
    for ratio in [1.9, 2, 2.1]:
        segment(db, past, ratio)
    for who, club, day in [
        (other, "7I", "2026-11-01"),
        (golfer, "Driver", "2026-11-01"),
        (golfer, "7I", "2026-12-01"),
    ]:
        segment(db, video(db, practice(db, who, day, club)), 9)
    session = practice(db, golfer, "2026-11-02")
    a, b = video(db, session, "a.mp4"), video(db, session, "b.mp4")
    b.created_at = a.created_at + timedelta(seconds=1)
    segment(db, a, 2, score=40)
    representative = segment(db, b, 2, score=50)
    segment(db, b, 2, score=60, seq=2)
    segment(db, b, 8, review_status="rejected")
    segment(db, b, 8, score=None, confidence=0.2)
    segment(db, b, 8, flags=["camera_motion"])
    db.commit()
    data = client.get(f"/api/sessions/{session.id}/report").json()
    tempo = data["summary"]["personal_tempo"]
    assert tempo["current"] == dict(count=3, median=2.0, minimum=2.0, maximum=2.0)
    assert tempo["prior"] == dict(count=3, median=2.0, minimum=1.9, maximum=2.1)
    focus = data["review_focus"]
    assert (focus["video_id"], focus["time_ms"]) == (b.id, 2210)
    assert focus["segment_id"] == representative.id


def test_relabel_manual_create_and_scoped_recalculation(review):
    client, db, golfer, _ = review
    a, b = (video(db, practice(db, golfer, day)) for day in ("2026-11-01", "2026-11-02"))
    first, control = segment(db, a, 2), segment(db, b, 4)
    db.commit()
    report_url = f"/api/sessions/{a.session_id}/report"
    assert client.get(report_url).json()["session"]["average_score"] == 67.7
    patched = client.patch(f"/api/swings/{first.id}", json={"label": "practice_swing"}).json()
    assert (
        patched["overall_score"] is None
        and not patched["subscores"]
        and not patched["action_differences"]
    )
    report = client.get(report_url).json()
    assert report["session"]["average_score"] is None and report["review_focus"] is None
    assert not any(report["rankings"].values())
    assert client.get(f"/api/videos/{a.id}/swings").json()["items"][0]["overall_score"] is None
    assert client.get(f"/api/swings/{first.id}").json()["overall_score"] is None
    created = client.post(f"/api/videos/{a.id}/swings", json={"start_ms": 4500, "end_ms": 5600})
    assert created.status_code == 201
    assert (created.json()["ball_strike_status"], created.json()["review_status"]) == (
        "strike_unknown",
        "needs_review",
    )
    saved = client.put(
        "/api/settings", json={"handedness": "left", "score_weights": {"tempo_consistency": 30}}
    )
    assert saved.json()["recalculated_segments"] == 0
    recalculated = client.put("/api/settings", json={"recalculate_session_id": a.session_id})
    assert (
        recalculated.json()["recalculated_segments"] == 2
        and recalculated.json()["handedness"] == "left"
    )
    assert (
        db.scalar(
            select(func.count()).select_from(SwingScore).where(SwingScore.segment_id == control.id)
        )
        == 1
    )


def test_third_clip_backfills_tempo_for_previous_two_in_same_session(review):
    _, db, golfer, _ = review
    session = practice(db, golfer, "2026-11-02")
    rows = []
    for i in range(3):
        vid = video(db, session, f"clip{i}.mp4")
        row = SwingSegment(video_id=vid.id, owner_id=golfer.id, start_ms=0, end_ms=2000)
        db.add(row)
        db.flush()
        metric = dict(metric_key="backswing_downswing_ratio", value=2.0, confidence=0.9)
        db.add(SwingMetric(segment_id=row.id, **metric))
        result = compute_swing_score([metric])
        db.add(
            SwingScore(
                segment_id=row.id,
                score_version=result.score_version,
                subscores_json=result.subscores,
            )
        )
        rows.append(row.id)
        refresh_session_tempo(db, vid)
        db.commit()
    for sid in rows:
        scores = db.scalars(
            select(SwingScore).where(SwingScore.segment_id == sid).order_by(SwingScore.computed_at)
        ).all()
        assert len(scores) == 2
        assert scores[-1].subscores_json["tempo_consistency"]["score"] == 100
        assert scores[-1].subscores_json["tempo_consistency"]["baseline_count"] == 3
    refresh_session_tempo(db, vid)
    db.commit()
    assert db.scalar(select(func.count()).select_from(SwingScore)) == 6


def test_mixed_versions_or_two_scores_do_not_create_session_trend(review):
    client, db, golfer, _ = review
    vid = video(db, practice(db, golfer, "2026-11-02"))
    for i in range(2):
        segment(db, vid, 2, seq=i + 1)
    db.commit()
    url = f"/api/sessions/{vid.session_id}/report"
    assert client.get(url).json()["summary"]["trend_delta"] is None
    for i in range(2, 6):
        last = segment(db, vid, 2, seq=i + 1)
    db.commit()
    same = client.get(url).json()["summary"]
    assert same["trend_delta"] == 0 and same["trend_sample_count"] == 6
    old = db.scalar(select(SwingScore).where(SwingScore.segment_id == last.id))
    old.score_version = "score-v2.2"
    db.commit()
    mixed = client.get(url).json()
    assert mixed["session"]["average_score"] is None and mixed["summary"]["trend_delta"] is None
    assert all(v is None for v in mixed["summary"]["subscore_averages"].values())
