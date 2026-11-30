from datetime import UTC, datetime, timedelta
from pathlib import Path
import os
import subprocess
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from apps.api.auth import create_session_token
from apps.api.config import get_settings
from apps.api.db import Base, build_engine
from apps.api.main import app
from apps.api.models import ExportJob, PracticeSession, User, Video
from apps.api.services import media_retention
from packages.analysis.probe import generate_proxy_and_thumbnail
from packages.analysis.proxy_frame_map import load_proxy_pts
from packages.analysis.tracer.media_clock import extract_clip_pts_timeline
from packages.storage import s3_client


def test_proxy_tracks_original_pts_with_nonzero_origin(tmp_path: Path) -> None:
    source, proxy = tmp_path / "source.mp4", tmp_path / "proxy.mp4"
    mapping = tmp_path / "map.json.gz"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x120:r=60:d=0.5",
        "-output_ts_offset", "3", "-c:v", "libx264", str(source),
    ], check=True)
    generate_proxy_and_thumbnail(source, proxy, tmp_path / "thumb.jpg", frame_map_path=mapping)
    if not mapping.exists():
        with pytest.raises(FileNotFoundError):
            load_proxy_pts(mapping, [0])
        pytest.skip("本機 FFmpeg 無法記錄輸入 PTS")
    # 不使用原始錄影的名義 fps 推導對應。測試實際取得的影格 PTS。
    source_pts = {frame.source_pts_us for frame in extract_clip_pts_timeline(source, 0, 3500).entries}
    proxy_pts = [frame.source_pts_us for frame in extract_clip_pts_timeline(proxy, 0, 3500).entries]
    matched = load_proxy_pts(mapping, proxy_pts)
    assert len(matched) >= 12 and all(value in source_pts for value in matched)
    assert matched[0] == 3_000_000
    assert len(source_pts) > len(proxy_pts)
    assert load_proxy_pts(mapping, [1]) == [None]


def test_reserved_capacity_and_expiry_are_enforced(tmp_path: Path, monkeypatch) -> None:
    from apps.api.db import get_db

    engine = build_engine(f"sqlite:///{tmp_path / 'quota.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    future = datetime.now(UTC) + timedelta(hours=1)
    past = future - timedelta(hours=2)
    with Session(engine) as db:
        actor = User(email="quota-r5@example.test", username="測試", password_hash="unused", role="user")
        db.add(actor)
        db.flush()
        practice = PracticeSession(owner_id=actor.id, title="輸出期限", date="2026-11-16")
        db.add(practice)
        db.flush()
        db.add(Video(owner_id=actor.id, session_id=practice.id, storage_key=f"raw/{actor.id}/clip.mp4",
                     original_name="clip.mp4", mime="video/mp4", size_bytes=100, ingest_status="uploading"))
        exp = ExportJob(owner_id=actor.id, state="completed",
                        storage_key=f"exports/{actor.id}/clip.mp4", expires_at=past)
        db.add(exp)
        db.flush()
        sid, eid, token = practice.id, exp.id, create_session_token(actor)
        db.commit()

    def deps():
        with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, deps)
    monkeypatch.setattr(get_settings(), "max_owner_video_bytes", 150)
    monkeypatch.setattr(media_retention, "SessionLocal", sessions)
    erased = []
    monkeypatch.setattr(media_retention, "dispatch_job", lambda operation, keys, *_args, **_kw: erased.extend(keys))
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}
    upload = client.post("/api/uploads/initiate", headers=headers, json={
        "session_id": sid, "filename": "another.mp4", "size_bytes": 51,
    })
    assert upload.status_code == 413 and upload.json()["code"] == "VIDEO_QUOTA_EXCEEDED"
    assert client.get(f"/api/exports/{eid}/download", headers=headers).status_code == 410
    summary = client.get(f"/api/exports/{eid}", headers=headers).json()
    assert summary["state"] == "expired" and summary["presigned_url"] is None
    listing = client.get("/api/exports", headers=headers).json()["items"]
    assert listing[0]["state"] == "expired" and listing[0]["download_url"] is None
    media_retention.expire_media()
    media_retention.expire_media()
    with sessions() as db:
        assert db.get(ExportJob, eid).state == "expired"
    assert len(erased) == 1
    engine.dispose()


@pytest.mark.skipif(os.environ.get("GSL_MINIO_E2E") != "1", reason="需隔離的 MinIO")
@pytest.mark.parametrize("attempt", range(1, 21))
def test_real_minio_multipart_commit_range_and_delete(tmp_path: Path, attempt: int) -> None:
    storage = s3_client.S3StorageService()
    assert storage.ensure_bucket()
    key = f"raw/minio-fixture/{uuid4().hex}-{attempt}.mp4"
    body = b"golf-minio-r5" * 410_000
    upload_id = storage.create_multipart_upload(key, "video/mp4")
    try:
        p1 = storage.put_part_bytes(key, upload_id, 1, body)
        p2 = storage.put_part_bytes(key, upload_id, 2, b"end")
        parts = [{"part_number": 1, "etag": p1["etag"]}, {"part_number": 2, "etag": p2["etag"]}]
        with pytest.raises(ClientError) as failed:
            storage.complete_multipart_upload(key, upload_id, [parts[0], {"part_number": 2, "etag": "0" * 32}])
        assert failed.value.response["Error"]["Code"] == "InvalidPart"
        committed = storage.complete_multipart_upload(key, upload_id, parts)
        assert committed["size_bytes"] == len(body) + 3
        assert storage.complete_multipart_upload(key, upload_id, parts) == committed
        response = storage.get_object_range(key, len(body), len(body) + 2)
        with response["body"] as stream:
            assert stream.read() == b"end"
        downloaded = storage.download_to_path(key, tmp_path / "artifact.mp4")
        assert downloaded.stat().st_size == len(body) + 3
    finally:
        storage.abort_multipart_upload(key, upload_id)
        storage.delete_object(key)
    with pytest.raises(ClientError) as error:
        storage.head_object(key)
    assert error.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404


@pytest.mark.parametrize("seconds", [600, 1800])
@pytest.mark.skipif(os.environ.get("GSL_LONG_MEDIA_E2E") != "1", reason="需隔離 PostgreSQL、Redis、MinIO，並明確啟用耗時案例")
def test_long_multipart_resumes_confirmed_parts_only(tmp_path: Path, seconds: int) -> None:
    import hashlib

    from apps.api.db import SessionLocal
    from packages.analysis.probe import probe_video_file

    clip = tmp_path / "derived.mp4"
    # 產生具真實時間長度的傳輸壓力素材。僅用於續傳與容器時長檢查。
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=256x144:r=6:d=8",
        "-c:v", "libx264", "-b:v", "300k", "-g", "12", str(clip),
    ], check=True)
    movie = tmp_path / f"duration-{seconds}.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-stream_loop", "-1", "-i", str(clip), "-t",
        str(seconds - 0.6), "-c", "copy", str(movie),
    ], check=True)
    assert probe_video_file(movie).duration_ms <= seconds * 1000
    byte_count = movie.stat().st_size
    part_size = 5 * 1024 * 1024
    assert byte_count > 2 * part_size
    with movie.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()

    with SessionLocal.begin() as db:
        actor = User(email=f"resume-{seconds}-{uuid4().hex}@r5.test", username="續傳測試",
                     password_hash="unused", role="user")
        db.add(actor)
        db.flush()
        headers = {"Authorization": f"Bearer {create_session_token(actor)}"}

    first = TestClient(app)
    sid = first.post("/api/sessions", headers=headers, json={"title": "長片壓力測試"}).json()["id"]
    plan = {
        "session_id": sid, "filename": movie.name, "size_bytes": byte_count, "sha256": digest,
        "part_size_bytes": part_size, "idempotency_key": f"gsl-{sid}",
    }
    opening = first.post("/api/uploads/initiate", headers=headers, json=plan)
    assert opening.status_code == 200, opening.text
    upload = opening.json()
    path = f"/api/uploads/{upload['upload_id']}"
    with movie.open("rb") as source:
        assert first.put(f"{path}/parts/1/content", headers=headers, content=source.read(part_size)).status_code == 200
        broken = first.put(f"{path}/parts/2/content", headers=headers, content=source.read(12_000))
        assert broken.status_code == 422
    first.close()

    resumed = TestClient(app)
    retry = resumed.post("/api/uploads/initiate", headers=headers, json=plan).json()
    assert retry["upload_id"] == upload["upload_id"] and retry["idempotent_reused"] is True
    assert [p["part_number"] for p in retry["uploaded_parts"]] == [1]
    with movie.open("rb") as source:
        source.seek(part_size)
        finished_parts = retry["uploaded_parts"]
        for number in range(2, upload["total_parts"] + 1):
            response = resumed.put(f"{path}/parts/{number}/content", headers=headers, content=source.read(part_size))
            assert response.status_code == 200, response.text
            finished_parts.append(response.json())
    if seconds == 1800:
        from apps.api.models import Upload

        # 重現物件已合併、API 交易尚未提交的中斷點。
        with SessionLocal() as db:
            record = db.get(Upload, upload["upload_id"])
            assert record is not None
            assert s3_client.get_storage_service().complete_multipart_upload(
                record.storage_key, record.s3_upload_id, finished_parts
            )["size_bytes"] == byte_count
    done = resumed.post(f"{path}/complete", headers=headers, json={})
    assert done.status_code == 200, done.text
    assert abs(done.json()["duration_ms"] - seconds * 1000) <= 1000
    again = resumed.post(f"{path}/complete", headers=headers, json={})
    assert again.json()["idempotent_reused"] is True
    assert probe_video_file(movie).duration_ms == done.json()["duration_ms"]
    resumed.close()
