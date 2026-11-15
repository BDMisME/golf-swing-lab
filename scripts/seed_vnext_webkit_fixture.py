"""在隔離資料庫建立實拍素材的 WebKit 驗收場次。時間點僅供測試操作。"""

import os
from pathlib import Path
import sys
from uuid import uuid4

from apps.api.db import SessionLocal
from apps.api.models import PracticeSession, SwingEvent, SwingSegment, User, Video
from packages.analysis.probe import probe_video_file
from packages.storage.s3_client import get_storage_service


def main() -> None:
    if os.environ.get("GSL_ISOLATED_WEBKIT_TEST") != "1":
        raise RuntimeError("請先設定隔離驗收資料庫與 GSL_ISOLATED_WEBKIT_TEST")
    source = Path(sys.argv[1])
    meta = probe_video_file(source)
    if meta.duration_ms < 5200:
        raise ValueError("驗收素材需涵蓋完整操作時間區間")
    with SessionLocal.begin() as db:
        user = User(email=f"{uuid4().hex}@r5.fixture", username="WebKit 驗收", password_hash="unused", role="user")
        db.add(user)
        db.flush()
        session = PracticeSession(owner_id=user.id, title="macOS 原生測試", date="2026-11-16", club="7I")
        db.add(session)
        db.flush()
        key = f"raw/{user.id}/{session.id}/webkit.mov"
        get_storage_service().put_file(key, source, "video/quicktime")
        video = Video(
            owner_id=user.id, session_id=session.id, storage_key=key, original_name="fixture.mov",
            mime="video/quicktime", width=meta.width, height=meta.height, rotation=meta.rotation,
            fps_num=meta.fps_num, fps_den=meta.fps_den, duration_ms=meta.duration_ms,
            size_bytes=source.stat().st_size, codec=meta.codec, has_audio=meta.has_audio, ingest_status="ready",
        )
        db.add(video)
        db.flush()
        swing = SwingSegment(owner_id=user.id, video_id=video.id, start_ms=1000, end_ms=5000, sequence_no=1)
        db.add(swing)
        db.flush()
        for event, time_ms in (("address", 1200), ("top", 1800), ("impact_estimated", 2300), ("finish", 3920)):
            db.add(SwingEvent(segment_id=swing.id, event_name=event, time_ms=time_ms, detection_source="ui_test_fixture"))
        print(swing.id)


if __name__ == "__main__":
    main()
