"""以 macOS 原生 WKWebView 驗證場次雙球播放的 30 秒漂移。"""

import argparse
from itertools import pairwise
import json
import math
import os
from pathlib import Path
import subprocess
from uuid import uuid4

import AppKit
import Foundation
import WebKit

from apps.api.auth import create_browser_session
from apps.api.db import SessionLocal
from apps.api.models import PracticeSession, SwingEvent, SwingSegment, User, Video
from packages.analysis.probe import probe_video_file
from packages.storage.s3_client import get_storage_service
from scripts.verify_r4_webkit import eval_js_sync, is_port_in_use, pump_runloop, wait_http


def seed_comparison(fixture: Path, work_dir: Path) -> tuple[str, str, str, str]:
    sources = []
    for fps in (30, 60):
        proxy = work_dir / f"comparison-{fps}.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-ss", "1", "-i", str(fixture), "-t", "40",
            "-vf", f"scale=480:-2,fps={fps}", "-c:v", "libx264", "-preset", "fast",
            "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart", "-y", str(proxy),
        ], check=True)
        sources.append(proxy)
    with SessionLocal.begin() as db:
        user = User(email=f"{uuid4().hex}@r5.fixture", username="雙球驗收", password_hash="unused", role="user")
        db.add(user)
        db.flush()
        practice = PracticeSession(owner_id=user.id, title="比較驗收", date="2026-11-16")
        db.add(practice)
        db.flush()
        ids = []
        for number, source in enumerate(sources, 1):
            meta = probe_video_file(source)
            assert meta.duration_ms >= 38000
            key = f"raw/{user.id}/{practice.id}/{source.name}"
            get_storage_service().put_file(key, source, "video/mp4")
            video = Video(owner_id=user.id, session_id=practice.id, storage_key=key, original_name=source.name,
                          mime="video/mp4", size_bytes=source.stat().st_size, duration_ms=meta.duration_ms,
                          fps_num=meta.fps_num, fps_den=meta.fps_den, ingest_status="ready")
            db.add(video)
            db.flush()
            start_ms = number * 1000
            swing = SwingSegment(owner_id=user.id, video_id=video.id, start_ms=start_ms,
                                 end_ms=start_ms + 35000, sequence_no=number)
            db.add(swing)
            db.flush()
            db.add(SwingEvent(segment_id=swing.id, event_name="top", time_ms=start_ms + 500,
                              detection_source="ui_test_fixture"))
            ids.append(swing.id)
        return practice.id, ids[0], ids[1], create_browser_session(db, user)


def measure(url: str, cookie: str) -> dict:
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
    rect = Foundation.NSMakeRect(0, 0, 420, 880)
    window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        rect, AppKit.NSWindowStyleMaskTitled, AppKit.NSBackingStoreBuffered, False,
    )
    configuration = WebKit.WKWebViewConfiguration.alloc().init()
    configuration.setWebsiteDataStore_(WebKit.WKWebsiteDataStore.nonPersistentDataStore())
    configuration.setMediaTypesRequiringUserActionForPlayback_(0)
    content = WebKit.WKUserContentController.alloc().init()
    script = WebKit.WKUserScript.alloc().initWithSource_injectionTime_forMainFrameOnly_(
        f"document.cookie='gsl_session=' + {json.dumps(cookie)} + '; path=/; SameSite=Lax';",
        WebKit.WKUserScriptInjectionTimeAtDocumentStart, True,
    )
    content.addUserScript_(script)
    configuration.setUserContentController_(content)
    view = WebKit.WKWebView.alloc().initWithFrame_configuration_(rect, configuration)
    window.setContentView_(view)
    window.makeKeyAndOrderFront_(None)
    view.loadRequest_(Foundation.NSURLRequest.requestWithURL_(Foundation.NSURL.URLWithString_(url)))
    for _ in range(24):
        pump_runloop(0.5)
        ready = eval_js_sync(view, """(() => {
          const area = document.querySelector('#comparison-section');
          const videos = [...(area?.querySelectorAll('video') ?? [])];
          const play = [...(area?.querySelectorAll('button') ?? [])]
            .find(button => button.textContent.trim() === '同步播放');
          if (videos.length !== 2 || videos.some(v => v.readyState < 2) || !play || play.disabled) return false;
          play.scrollIntoView({block: 'center'});
          window.lastPresented = [null, null];
          videos.forEach((video, i) => {
            function record(_now, metadata) {
              window.lastPresented[i] = [metadata.mediaTime, metadata.presentedFrames];
              video.requestVideoFrameCallback(record);
            }
            video.requestVideoFrameCallback(record);
          });
          play.click();
          return true;
        })()""")
        if ready:
            break
    else:
        raise RuntimeError("場次比較沒有載入兩支可播放影片")
    samples = []
    for _ in range(30):
        pump_runloop(1)
        for _ in range(4):
            observed = eval_js_sync(view, """JSON.stringify([...document.querySelectorAll('#comparison-section video')]
              .map((v, i) => [window.lastPresented[i], v.paused, v.seeking, v.readyState, v.currentTime]))""")
            sample = json.loads(str(observed))
            if len(sample) == 2 and all(v[0] and abs(v[0][0] - v[4]) < .2 for v in sample):
                samples.append(sample)
                break
            pump_runloop(.05)
        else:
            raise RuntimeError("兩支影片未在取樣點呈現新影格")
    assert all(len(sample) == 2 and all(v[0] and not v[1] and not v[2] and v[3] >= 2 for v in sample) for sample in samples), samples
    for i in range(2):
        assert samples[-1][i][0][0] - samples[0][i][0][0] >= 28, samples
        assert all(after[i][0][1] > before[i][0][1] for before, after in pairwise(samples)), samples
    drift = sorted(abs((right[0][0] - 2.5) - (left[0][0] - 1.5)) * 1000 for left, right in samples)
    p95 = round(drift[math.ceil(len(drift) * .95) - 1], 2)
    return {"status": "PASS" if p95 <= 100 else "FAIL", "samples": len(drift),
            "p95_ms": p95, "max_ms": round(drift[-1], 2), "fps": [30, 60], "alignment": "top",
            "sample_clock": "requestVideoFrameCallback.mediaTime"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if os.environ.get("GSL_ISOLATED_WEBKIT_TEST") != "1":
        raise RuntimeError("請指定隔離驗收環境")
    api, web = 28000, 23000
    if any(is_port_in_use(port) for port in (api, web)):
        raise RuntimeError("驗收連接埠已在使用中")
    session, left, right, cookie = seed_comparison(args.source, args.output.parent)
    env = {**os.environ, "API_UPSTREAM_URL": f"http://127.0.0.1:{api}"}
    commands = [
        [".venv/bin/uvicorn", "apps.api.main:app", "--host", "127.0.0.1", "--port", str(api)],
        ["apps/web/node_modules/.bin/next", "start", "apps/web", "-H", "127.0.0.1", "-p", str(web)],
    ]
    processes = []
    with args.output.with_suffix(".log").open("w") as log:
        try:
            for command in commands:
                processes.append(subprocess.Popen(command, env=env, stdout=log, stderr=log))
            assert wait_http(f"http://127.0.0.1:{api}/healthz")
            assert wait_http(f"http://127.0.0.1:{web}/")
            report = measure(f"http://127.0.0.1:{web}/sessions/{session}?compare={left},{right}&align=top", cookie)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            if report["status"] != "PASS":
                raise SystemExit(1)
        finally:
            for process in processes:
                process.terminate()
            for process in processes:
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
