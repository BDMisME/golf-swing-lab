from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from apps.api.auth import create_session_token, hash_password
from apps.api.config import get_settings
from apps.api.db import Base, get_db
from apps.api.main import app
from apps.api.models import ReferenceSwing, User
from apps.worker import tasks
from apps.api.routers import reference_swings
from apps.api.services.media import byte_range
from packages.storage.s3_client import LocalStorageService


@pytest.fixture
def access_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, str, str]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'test.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    settings = get_settings()
    with sessions.begin() as db:
        admin = User(email=settings.admin_email, username="管理員", password_hash=hash_password("fixture-pass"), role="admin")
        member = User(email="member@example.test", username="球友", password_hash="unused", role="user")
        ref = ReferenceSwing(club_type="7I", title="測試示範", storage_key="references/test.mp4")
        db.add_all([admin, member, ref])
        db.flush()
        token, ref_id = create_session_token(member), ref.id
    storage = LocalStorageService(tmp_path / "media")
    storage.put_bytes("references/test.mp4", b"abcdef", "video/mp4")
    monkeypatch.setattr(reference_swings, "get_storage_service", lambda: storage)
    monkeypatch.setattr("apps.api.main.get_storage_service", lambda: storage)
    monkeypatch.setattr(tasks, "get_storage_service", lambda: storage)
    monkeypatch.setattr(tasks, "SessionLocal", sessions)

    def override_db() -> Iterator[Session]:
        with sessions() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_db, override_db)
    try:
        yield TestClient(app), token, ref_id
    finally:
        engine.dispose()


@pytest.mark.parametrize(("header", "expected"), [
    (None, (0, 5)), ("bytes=1-3", (1, 3)), ("bytes=2-", (2, 5)),
    ("bytes=-3", (3, 5)), ("bytes=-0", None), ("bytes=8-", None),
    ("bytes=3-2", None), ("bytes=0-1,4-5", None), ("bytes=x-", None),
])
def test_media_byte_ranges(header: str | None, expected: tuple[int, int] | None) -> None:
    assert byte_range(header, 6) == expected


def test_media_and_catalog_access(access_client: tuple[TestClient, str, str]) -> None:
    client, token, ref_id = access_client
    stream = f"/api/reference-swings/{ref_id}/stream"
    assert client.get(stream).status_code == 401
    assert client.get(stream, params={"token": token}).status_code == 401
    assert client.get("/api/auth/me", params={"token": token}).status_code == 401
    auth = {"Authorization": f"Bearer {token}"}
    res = client.get(stream, headers={**auth, "Range": "bytes=-2"})
    assert (res.status_code, res.content, res.headers["content-range"]) == (206, b"ef", "bytes 4-5/6")
    assert res.headers["cache-control"] == "private, no-store"
    assert client.get(stream, headers={**auth, "Range": "bytes=n-"}).status_code == 416
    assert client.delete(f"/api/reference-swings/{ref_id}", headers=auth).status_code == 403
    assert client.get("/api/audit/golden-sets", headers=auth).status_code == 403


def test_browser_session_revocation_and_origin(access_client: tuple[TestClient, str, str]) -> None:
    client, _, _ = access_client
    credentials = {"email": get_settings().admin_email, "password": "fixture-pass"}
    bad_origin = {"Origin": "https://untrusted.example"}
    assert client.post("/api/auth/login", json=credentials, headers=bad_origin).status_code == 403
    res = client.post("/api/auth/login", json=credentials)
    assert res.status_code == 200
    cookie = client.cookies["gsl_session"]
    assert "HttpOnly" in res.headers["set-cookie"] and cookie != res.json()["access_token"]
    assert client.get("/api/auth/me").status_code == 200
    assert client.post("/api/auth/logout", headers=bad_origin).status_code == 403
    assert client.post("/api/auth/logout").status_code == 200
    client.cookies.set("gsl_session", cookie)
    assert client.get("/api/auth/me").status_code == 401


def test_deferred_upload_stays_private_until_validated(
    access_client: tuple[TestClient, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, token, _ = access_client
    monkeypatch.setattr(get_settings(), "defer_upload_validation", True)
    monkeypatch.setattr(
        "apps.api.main.dispatch_job", lambda operation, *args, **kwargs: operation(*args),
    )
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/sessions", headers=headers, json={"title": "延後驗證"})
    assert session.status_code == 201
    raw = b"synthetic non-video fixture"
    upload = client.post("/api/uploads/initiate", headers=headers, json={
        "session_id": session.json()["id"], "filename": "fixture.mp4", "size_bytes": len(raw),
    })
    ids = upload.json()
    path = f"/api/uploads/{ids['upload_id']}"
    assert client.put(f"{path}/parts/1/content", headers=headers, content=raw).status_code == 200
    complete = client.post(f"{path}/complete", headers=headers, json={})
    assert complete.json()["validation_pending"] is True
    stream = f"/api/videos/{ids['video_id']}/stream"
    assert client.get(stream, headers=headers).status_code == 409
    assert client.get("/api/storage/file", headers=headers, params={"key": ids["storage_key"]}).status_code == 409
    job = client.post(f"/api/videos/{ids['video_id']}/analyze", headers=headers)
    job_state = client.get(f"/api/jobs/{job.json()['job_id']}", headers=headers).json()
    assert job_state["status"] == "failed"
    assert client.get(stream, headers=headers).status_code == 409
