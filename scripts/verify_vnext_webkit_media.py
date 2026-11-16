"""在原生 macOS WKWebView 驗證旋轉、VFR 逐幀與 Studio 來源降級。"""

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path
from uuid import uuid4

import AppKit
import Foundation
import numpy as np
import WebKit
from fastapi.testclient import TestClient

from apps.api.auth import create_browser_session, create_session_token
from apps.api.config import get_settings
from apps.api.db import SessionLocal
from apps.api.main import app
from apps.api.models import PracticeSession, SwingSegment, User, Video
from packages.analysis.probe import generate_proxy_and_thumbnail, probe_video_file
from packages.analysis.tracer.media_clock import extract_clip_pts_timeline
from packages.storage.s3_client import get_storage_service
from scripts.verify_r4_webkit import eval_js_sync, is_port_in_use, pump_runloop, wait_http

STATE_JS = """(() => {
  const v = document.querySelector('video');
  const badge = document.querySelector('[data-testid="badge-video-source"]');
  const step = document.querySelector('[data-testid="btn-step-next-1"]');
  const text = document.querySelector('[data-testid="current-pts-display"]')?.textContent;
  return JSON.stringify({
    source: badge?.textContent?.trim(), url: v?.currentSrc, ready: v?.readyState,
    width: v?.videoWidth, height: v?.videoHeight, clock: v?.currentTime, seeking: v?.seeking,
    step_disabled: step?.disabled, pts: Number(text?.match(/\\((\\d+) us\\)/)?.[1]),
  });
})()"""


def wait_state(view, predicate, description: str) -> dict:
    for _ in range(100):
        observed = json.loads(str(eval_js_sync(view, STATE_JS)))
        if predicate(observed):
            return observed
        pump_runloop(.08)
    raise RuntimeError(f"{description}：{observed}")


def build_media(source: Path, work: Path, rotation: int) -> tuple[Path, Path, Path]:
    content = work / "vfr.mp4"
    if not content.exists():
        # 用八格灰階序號區分相鄰影格，方便驗收實際畫面。
        filters = ["scale=480:-2", "select='not(mod(n,3))+not(mod(n,7))'",
                   "drawbox=x=0:y=0:w=480:h=120:c=black:t=fill"]
        filters.extend(
            f"drawbox=x={bit * 60}:y=0:w=60:h=120:c=white:t=fill:enable='mod(floor(n/{2 ** bit}),2)'"
            for bit in range(8)
        )
        subprocess.run([
            "ffmpeg", "-v", "error", "-i", str(source), "-t", "5", "-an",
            "-vf", ",".join(filters),
            "-fps_mode", "vfr", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(content),
        ], check=True)
    original, proxy, mapping = (work / f"{stem}-{rotation}{extension}" for stem, extension in (
        ("original", ".mp4"), ("proxy", ".mp4"), ("map", ".json.gz"),
    ))
    subprocess.run([
        "ffmpeg", "-v", "error", "-display_rotation:v:0", str(rotation), "-i", str(content),
        "-map", "0:v", "-c", "copy", "-movflags", "+faststart", str(original),
    ], check=True)
    generate_proxy_and_thumbnail(original, proxy, work / f"thumb-{rotation}.jpg", frame_map_path=mapping)
    return original, proxy, mapping


def seed(original: Path, proxy: Path, mapping: Path, rotation: int) -> tuple[str, str, Path, dict, list[int]]:
    media = probe_video_file(original, collect_pts=True)
    assert media.rotation % 360 == rotation and media.is_vfr
    assert probe_video_file(proxy).rotation == 0
    with original.open("rb") as source:
        sha = hashlib.file_digest(source, "sha256").hexdigest()
    with SessionLocal.begin() as db:
        actor = User(email=f"{uuid4().hex}@rotation.fixture", username="旋轉驗收", password_hash="unused")
        db.add(actor)
        db.flush()
        practice = PracticeSession(owner_id=actor.id, title="旋轉驗收", date="2026-11-16")
        db.add(practice)
        db.flush()
        raw = f"raw/{actor.id}/{practice.id}/fixture.mp4"
        proxy_key = f"proxies/{actor.id}/{practice.id}/proxy.mp4"
        map_key = f"proxies/{actor.id}/{practice.id}/proxy-map.json.gz"
        store = get_storage_service()
        for key, file, mime in ((raw, original, "video/mp4"), (proxy_key, proxy, "video/mp4"),
                                (map_key, mapping, "application/gzip")):
            store.put_file(key, file, mime)
        video = Video(owner_id=actor.id, session_id=practice.id, storage_key=raw, proxy_storage_key=proxy_key,
                      proxy_map_storage_key=map_key, original_name="fixture.mp4", mime="video/mp4", sha256=sha,
                      duration_ms=media.duration_ms, width=media.width, height=media.height, rotation=rotation,
                      fps_num=media.fps_num, fps_den=media.fps_den, is_vfr=True, ingest_status="ready")
        db.add(video)
        db.flush()
        swing = SwingSegment(owner_id=actor.id, video_id=video.id, sequence_no=1, start_ms=400, end_ms=4300)
        db.add(swing)
        db.flush()
        segment, bearer, cookie = swing.id, create_session_token(actor), create_browser_session(db, actor)
    with TestClient(app) as client:
        auth = {"Authorization": f"Bearer {bearer}"}
        project = client.post("/api/tracer/projects", headers=auth, json={
            "segment_id": segment, "preset_id": "clean_analysis", "auto_analyze": False,
        })
        assert project.is_success, project.text
        project_id = project.json()["id"]
        clock = client.get(f"/api/swings/{segment}/frame-timeline?source=original", headers=auth).json()
        proxy_clock = client.get(f"/api/swings/{segment}/frame-timeline?source=proxy", headers=auth).json()
        assert clock["clock"] == proxy_clock["clock"] == "observed_pts"
        pts = clock["frame_pts_us"]
        assert len(pts) > 35 and len({right - left for left, right in zip(pts, pts[1:], strict=False)}) > 3
        matched = [stamp for stamp in proxy_clock["original_pts_us"] if stamp is not None]
        # 比對完整對照表時，片段前後的最後幾格可能映到片段外的實際原片。
        assert len(matched) >= 100 and set(matched[3:-3]).issubset(pts)
    path = Path(get_settings().local_storage_dir).resolve() / raw
    metrics = {"rotation": rotation, "source_sha256": sha, "dimensions": [media.height, media.width],
               "proxy_pairs": len(matched), "playback_origin_pts_us": clock["playback_origin_pts_us"]}
    return project_id, cookie, path, metrics, pts


def decoded_frames(original: Path) -> dict[int, np.ndarray]:
    duration = probe_video_file(original).duration_ms
    stamps = extract_clip_pts_timeline(original, 0, duration).entries
    gray = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", str(original), "-vf", "scale=96:54,format=gray",
        "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1",
    ])
    frames = np.frombuffer(gray, dtype=np.uint8).reshape(-1, 96 * 54)
    assert len(stamps) == len(frames)
    return {stamp.source_pts_us: np.asarray(pixels, dtype=np.int16) for stamp, pixels in zip(stamps, frames, strict=True)}


def sample_in_browser(url: str, cookie: str, raw: Path, metrics: dict, pts: list[int], frames: dict[int, np.ndarray]) -> dict:
    rect = Foundation.NSMakeRect(0, 0, 990, 920)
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
    request = Foundation.NSURLRequest.requestWithURL_(Foundation.NSURL.URLWithString_(url))
    view.loadRequest_(request)

    def original(s: dict) -> bool:
        return s.get("source") == "Source: ORIGINAL" and (s.get("ready") or 0) >= 2 and not s.get("step_disabled", True)

    state = wait_state(view, original, "原片或 VFR 時間表未就緒")
    assert [state["width"], state["height"]] == metrics["dimensions"], state
    samples = []
    origin = metrics["playback_origin_pts_us"]
    start = pts.index(state["pts"])
    for target in pts[start + 1:start + 11]:
        assert eval_js_sync(view, """(() => {
          document.querySelector('[data-testid="btn-step-next-1"]').click();
          return true;
        })()""")
        stepped = wait_state(view, lambda s, target=target: s.get("pts") == target and not s.get("seeking")
                             and -2 <= round(s["clock"] * 1_000_000) + origin - target <= 1002,
                             "播放器未定位選取的原片影格")
        pixels = eval_js_sync(view, """(() => {
          const canvas = document.createElement('canvas');
          canvas.width = 96;
          canvas.height = 54;
          const context = canvas.getContext('2d');
          context.drawImage(document.querySelector('video'), 0, 0, 96, 54);
          const rgba = context.getImageData(0, 0, 96, 54).data;
          const gray = [];
          for (let i = 0; i < rgba.length; i += 4) {
            gray.push(Math.round(.299 * rgba[i] + .587 * rgba[i + 1] + .114 * rgba[i + 2]));
          }
          return JSON.stringify(gray);
        })()""")
        observed = np.asarray(json.loads(str(pixels)), dtype=np.int16)
        ranked = sorted((float(np.mean(np.abs(reference - observed))), stamp)
                        for stamp, reference in frames.items())
        error, displayed = ranked[0]
        assert displayed == target and ranked[1][0] > error, (target, stepped, ranked[:3])
        samples.append(round(ranked[1][0] - error, 3))
    assert len(samples) == 10
    parked = raw.with_suffix(".unavailable")
    raw.rename(parked)
    try:
        # 以新 URL 發出真正的原片請求，避免重用 WebKit 的影片緩衝。
        assert eval_js_sync(view, """(() => {
          const video = document.querySelector('video');
          const url = new URL(video.currentSrc);
          url.searchParams.set('fixture_reload', '1');
          video.src = url.toString();
          video.load();
          return true;
        })()""")
        state = wait_state(view, lambda s: s.get("source") == "Source: PROXY_FALLBACK" and (s.get("ready") or 0) >= 2
                           and "source=original" not in s.get("url", ""), "未切到可播放的代理")
        assert state["step_disabled"], state
        assert eval_js_sync(view, "document.body.innerText.includes('目前只能預覽')")
    finally:
        parked.rename(raw)
    view.loadRequest_(request)
    wait_state(view, original, "原片恢復後未重新開放編修")
    window.orderOut_(None)
    return {**metrics, "frame_samples": len(samples), "exact_decoded_frame_matches": len(samples),
            "min_gray_mae_margin": min(samples),
            "fallback_read_only": True, "original_restored": True}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    settings = get_settings()
    if (os.environ.get("GSL_ISOLATED_WEBKIT_TEST") != "1" or settings.storage_provider != "local"
            or not settings.database_url.startswith("sqlite:///")):
        raise RuntimeError("需明確啟用隔離的 SQLite／本機物件驗收環境")
    args.output = args.output.resolve()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    api, web = 28000, 23000
    if any(is_port_in_use(port) for port in (api, web)):
        raise RuntimeError("驗收連接埠已在使用中")
    wk_app = AppKit.NSApplication.sharedApplication()
    wk_app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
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
            assert wait_http(f"http://127.0.0.1:{api}/healthz") and wait_http(f"http://127.0.0.1:{web}/")
            report = []
            for rotation in (90, 270):
                media = build_media(args.source, args.output.parent, rotation)
                project, cookie, raw, metrics, pts = seed(*media, rotation)
                url = f"http://127.0.0.1:{web}/tracer-studio/{project}?pts={pts[4]}"
                report.append(sample_in_browser(url, cookie, raw, metrics, pts, decoded_frames(media[0])))
            args.output.write_text(json.dumps({"status": "PASS", "cases": report}, ensure_ascii=False, indent=2) + "\n")
        finally:
            for process in processes:
                process.terminate()
            for process in processes:
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
