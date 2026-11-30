from collections.abc import Iterator
from dataclasses import dataclass

import cv2
import numpy as np

from packages.analysis.tracer.frame_reader import BoundedFrameReader, DecodedUprightFrame


@dataclass(frozen=True)
class AssistAnchor:
    pts_us: int
    x: float
    y: float


@dataclass(frozen=True)
class AssistPoint:
    pts_us: int
    frame_index: int
    evidence_sha: str
    linked_pts_us: int | None
    x: float
    y: float
    manual: bool
    error_px: float


@dataclass(frozen=True)
class _FlowFrame:
    pts_us: int
    index: int
    sha: str
    gray: np.ndarray

    @classmethod
    def from_source(cls, frame: DecodedUprightFrame) -> "_FlowFrame":
        ratio = min(1.0, 1280 / max(frame.width, frame.height))
        gray = cv2.cvtColor(frame.image_bgr, cv2.COLOR_BGR2GRAY)
        if ratio < 1:
            gray = cv2.resize(gray, (round(frame.width * ratio), round(frame.height * ratio)), interpolation=cv2.INTER_AREA)
        return cls(frame.source_pts_us, frame.source_frame_index, frame.frame_sha256, gray)


def _walk(
    frames: list[_FlowFrame], origin: np.ndarray, max_error: float
) -> Iterator[AssistPoint]:
    previous = frames[0].gray
    point = origin
    for frame_a, frame_b in zip(frames[:-1], frames[1:], strict=True):
        if abs(frame_b.pts_us - frame_a.pts_us) > 50_000:
            break
        current = frame_b.gray
        height, width = current.shape
        patch_size = (21, 21)
        forward, status, _ = cv2.calcOpticalFlowPyrLK(previous, current, point, np.empty_like(point), winSize=patch_size, maxLevel=2)
        if forward is None or status is None or not status[0][0] or not np.isfinite(forward).all():
            break
        x, y = map(float, forward[0][0])
        if not (11 <= x < width - 11 and 11 <= y < height - 11):
            break
        backward, status, _ = cv2.calcOpticalFlowPyrLK(current, previous, forward, np.empty_like(forward), winSize=patch_size, maxLevel=2)
        if backward is None or status is None or not status[0][0]:
            break
        error = float(np.linalg.norm(backward - point))
        if not np.isfinite(error) or error > max_error:
            break
        # 拒絕模糊或低紋理區域，以及突然改變的局部外觀。
        x0, y0 = np.round(point[0][0]).astype(int)
        x1, y1 = int(round(x)), int(round(y))
        before = previous[y0 - 6:y0 + 7, x0 - 6:x0 + 7]
        after = current[y1 - 6:y1 + 7, x1 - 6:x1 + 7]
        if before.shape != (13, 13) or min(float(before.std()), float(after.std())) < 9:
            break
        similarity = float(cv2.matchTemplate(after, before, cv2.TM_CCOEFF_NORMED)[0, 0])
        if not np.isfinite(similarity) or similarity < 0.65:
            break
        yield AssistPoint(frame_b.pts_us, frame_b.index, frame_b.sha, frame_a.pts_us, x / width, y / height, False, error)
        previous, point = current, forward


def track_from_anchors(
    reader: BoundedFrameReader, anchors: list[AssistAnchor], start_us: int, end_us: int
) -> list[AssistPoint]:
    """以真實原片影格向前／向後驗證最多三個人工點，各自最多推估 50 ms。"""
    if not 1 <= len(anchors) <= 3 or len({anchor.pts_us for anchor in anchors}) != len(anchors):
        raise ValueError("請選擇一至三個不同的原片影格")
    collected: dict[int, AssistPoint] = {}
    rejected: set[int] = set()
    for anchor in anchors:
        if not start_us <= anchor.pts_us <= end_us:
            raise ValueError("引導點必須落在此揮桿片段")
        frames = [
            _FlowFrame.from_source(frame) for frame in reader.iter_frames(
                max(start_us, anchor.pts_us - 50_000), min(end_us, anchor.pts_us + 50_000)
            )
        ]
        index = next((i for i, frame in enumerate(frames) if frame.pts_us == anchor.pts_us), None)
        if index is None:
            raise ValueError("找不到引導點的原片影格")
        seeded = frames[index]
        collected[anchor.pts_us] = AssistPoint(seeded.pts_us, seeded.index, seeded.sha, None, anchor.x, anchor.y, True, 0)
        height, width = seeded.gray.shape
        px, py = anchor.x * width, anchor.y * height
        if not (11 <= px < width - 11 and 11 <= py < height - 11):
            continue
        origin = np.array([[[px, py]]], dtype=np.float32)
        limit = 2 * min(width, height) / 1080
        for sequence in (frames[index:], list(reversed(frames[: index + 1]))):
            for point in _walk(sequence, origin, limit):
                pts = point.pts_us
                old = collected.get(pts)
                if old is None or (not old.manual and point.error_px < old.error_px):
                    collected[pts] = point
                if old and not old.manual:
                    dx, dy = (old.x - point.x) * width, (old.y - point.y) * height
                    if np.hypot(dx, dy) > limit * 2:
                        rejected.add(pts)
    return [point for pts, point in sorted(collected.items()) if point.manual or pts not in rejected]
