"""
儲存層路徑遍歷防護與 `/api/storage/file` 跨用戶 IDOR 隔離回歸測試。
使用獨立暫存目錄與 SQLite 記憶體/檔案資料庫，無須依賴外部 PostgreSQL。
"""

from pathlib import Path
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from apps.api.auth import APIError, create_session_token, hash_password
from apps.api.db import Base, get_db
from apps.api.main import api_error_handler, get_storage_file
from apps.api.models import ExportJob, PracticeSession, ReferenceSwing, TracerExportJob, User, Video, utcnow
from packages.storage.s3_client import LocalStorageService


def test_local_storage_rejects_path_traversal(tmp_path: Path) -> None:
    """驗證 LocalStorageService._resolve 嚴格拒絕 .. 跳脫與根目錄外部路徑。"""
    storage_dir = tmp_path / "storage"
    svc = LocalStorageService(base_dir=storage_dir)

    valid = svc._resolve("raw/user1/clip.mp4")
    assert valid == (storage_dir.resolve() / "raw/user1/clip.mp4")

    for bad_key in ["", "/", "../../etc/passwd", "../secret.txt", "raw/../../escape", "a\x00b"]:
        with pytest.raises(ValueError):
            svc._resolve(bad_key)

    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("secret", encoding="utf-8")
    symlink_path = storage_dir / "link_outside.txt"
    symlink_path.symlink_to(outside_file)
    with pytest.raises(ValueError):
        svc._resolve("link_outside.txt")


def test_storage_file_endpoint_idor_and_traversal_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """驗證 /api/storage/file 強制驗證擁有權與路徑合法性。"""
    db_path = tmp_path / "storage_sec.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    TestingSession = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    Base.metadata.create_all(bind=engine)

    storage_dir = tmp_path / "local_store"
    storage_svc = LocalStorageService(base_dir=storage_dir)
    monkeypatch.setattr("apps.api.main.get_storage_service", lambda: storage_svc)

    with TestingSession() as db:
        owner_a = User(
            id="user-a-001",
            email="a@test.local",
            username="UserA",
            password_hash=hash_password("PassA!2026"),
            role="user",
        )
        owner_b = User(
            id="user-b-002",
            email="b@test.local",
            username="UserB",
            password_hash=hash_password("PassB!2026"),
            role="user",
        )
        db.add_all([owner_a, owner_b])
        db.flush()
        db.add(PracticeSession(id="sess1", owner_id=owner_a.id, title="fixture", date="2026-11-15"))
        db.flush()
        db.add_all([
            Video(
                id="vid1", owner_id=owner_a.id, session_id="sess1", ingest_status="ready",
                storage_key="raw/user-a-001/sess1/vid1/clip.mp4", original_name="clip.mp4", mime="video/mp4",
            ),
            ExportJob(
                owner_id=owner_a.id, storage_key="exports/user-a-001/exp1/out.mp4",
                state="completed", expires_at=utcnow() + timedelta(days=1),
            ),
            TracerExportJob(
                owner_id=owner_a.id, mp4_storage_key="exports/tracer/user-a-001/texp1.mp4", state="completed",
            ),
            ReferenceSwing(club_type="7I", title="fixture", storage_key="references/7i/demo.mp4"),
        ])
        db.commit()
        token_a = create_session_token(owner_a)
        token_b = create_session_token(owner_b)

    storage_svc.put_bytes("raw/user-a-001/sess1/vid1/clip.mp4", b"video-bytes-a", "video/mp4")
    storage_svc.put_bytes("exports/user-a-001/exp1/out.mp4", b"export-bytes-a", "video/mp4")
    storage_svc.put_bytes("exports/tracer/user-a-001/texp1.mp4", b"tracer-bytes-a", "video/mp4")
    storage_svc.put_bytes("references/7i/demo.mp4", b"ref-bytes", "video/mp4")
    storage_svc.put_bytes("raw/user-a-001/orphan.mp4", b"unlinked-bytes", "video/mp4")

    test_app = FastAPI()
    test_app.add_exception_handler(APIError, api_error_handler)
    test_app.get("/api/storage/file")(get_storage_file)

    def _override_db():
        with TestingSession() as db:
            yield db

    test_app.dependency_overrides[get_db] = _override_db

    with TestClient(test_app) as client:
        # 1. 未登入應回傳 401
        r_unauth = client.get("/api/storage/file", params={"key": "raw/user-a-001/sess1/vid1/clip.mp4"})
        assert r_unauth.status_code == 401

        # 2. User A 可正常讀取自己的原始檔、匯出檔與公開示範庫
        hdr_a = {"Authorization": f"Bearer {token_a}"}
        assert client.get("/api/storage/file", params={"key": "raw/user-a-001/sess1/vid1/clip.mp4"}, headers=hdr_a).status_code == 200
        assert client.get("/api/storage/file", params={"key": "exports/user-a-001/exp1/out.mp4"}, headers=hdr_a).status_code == 200
        assert client.get("/api/storage/file", params={"key": "exports/tracer/user-a-001/texp1.mp4"}, headers=hdr_a).status_code == 200
        assert client.get("/api/storage/file", params={"key": "references/7i/demo.mp4"}, headers=hdr_a).status_code == 200

        assert client.get("/api/storage/file", params={"key": "raw/user-a-001/orphan.mp4"}, headers=hdr_a).status_code == 403

        # 3. User B 試圖跨帳戶存取 User A 檔案與未知私密鍵值必須被 403 攔截
        hdr_b = {"Authorization": f"Bearer {token_b}"}
        assert client.get("/api/storage/file", params={"key": "raw/user-a-001/sess1/vid1/clip.mp4"}, headers=hdr_b).status_code == 403
        assert client.get("/api/storage/file", params={"key": "exports/user-a-001/exp1/out.mp4"}, headers=hdr_b).status_code == 403
        assert client.get("/api/storage/file", params={"key": "exports/tracer/user-a-001/texp1.mp4"}, headers=hdr_b).status_code == 403
        assert client.get("/api/storage/file", params={"key": "unknown/secret.txt"}, headers=hdr_b).status_code == 403

        # 4. 路徑遍歷必須被 400 攔截
        assert client.get("/api/storage/file", params={"key": "../../etc/passwd"}, headers=hdr_a).status_code == 400
