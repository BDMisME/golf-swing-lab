"""
Golf Tracer Studio R4 — High-Resolution Bounded Streaming Frame Reader (`frame_reader.py`).
按單球時間窗串流讀取高解析原片，對齊 MediaClockTimeline 之真實 source_pts_us，
並透過有界 LRU 快取控制記憶體峰值，絕不將 30 分鐘長片全量載入 RAM。
"""

import hashlib
from collections import OrderedDict
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from pathlib import Path

import av
import cv2
import numpy as np

from packages.analysis.tracer.media_clock import MediaClockTimeline, extract_clip_pts_timeline
from packages.analysis.tracer.segment_context import SourceUnavailableError
from packages.analysis.tracer.transforms import FrameGeometry, rotate_coded_frame_to_upright


@dataclass
class DecodedUprightFrame:
    source_frame_index: int
    source_pts_us: int
    frame_bgr: np.ndarray
    geometry: FrameGeometry
    frame_sha256: str

    @property
    def image_bgr(self) -> np.ndarray:
        return self.frame_bgr

    @property
    def width(self) -> int:
        return int(self.frame_bgr.shape[1])

    @property
    def height(self) -> int:
        return int(self.frame_bgr.shape[0])


class BoundedFrameReader:
    """高解析度局部區間串流影格讀取器（含 LRU 快取、Proxy 低解析度阻擋與零二次旋轉保證）。"""

    def __init__(
        self,
        video_path: str | Path | None = None,
        timeline: MediaClockTimeline | None = None,
        max_cache_frames: int = 24,
        *,
        source_path: str | Path | None = None,
        geometry: FrameGeometry | None = None,
        require_high_res: bool = False,
    ) -> None:
        resolved_path = source_path if source_path is not None else video_path
        if resolved_path is None:
            raise SourceUnavailableError("未提供原始高解析影片路徑")
        self.video_path = Path(resolved_path)
        if not self.video_path.exists() or self.video_path.stat().st_size == 0:
            raise SourceUnavailableError(
                f"高解析原片不存在或為空檔: {self.video_path}",
                storage_key=str(self.video_path),
            )
        if require_high_res and ("_proxy" in self.video_path.name.lower() or "/proxies/" in self.video_path.as_posix().lower()):
            raise SourceUnavailableError(
                f"拒絕使用低解析度 Proxy 影片執行高畫質追蹤: {self.video_path}",
                storage_key=str(self.video_path),
            )

        self.timeline = timeline
        self._explicit_geometry = geometry
        self.require_high_res = require_high_res
        self.max_cache_frames = max(4, int(max_cache_frames))
        self._cache: OrderedDict[int, DecodedUprightFrame] = OrderedDict()

        if self.require_high_res:
            tl = self._ensure_timeline()
            short_side = min(tl.coded_width, tl.coded_height)
            if short_side < 600:
                raise SourceUnavailableError(
                    f"影片短邊解析度 ({short_side}px) 低於高畫質追蹤門檻 (600px)，拒絕以低畫質來源冒充原片: {self.video_path}",
                    storage_key=str(self.video_path),
                )

    def _ensure_timeline(self, start_ms: int | None = None, end_ms: int | None = None) -> MediaClockTimeline:
        if self.timeline is None:
            self.timeline = extract_clip_pts_timeline(self.video_path, start_ms=start_ms, end_ms=end_ms)
            return self.timeline
        if start_ms is not None and end_ms is not None and self.timeline.entries:
            first_ms = self.timeline.entries[0].source_pts_us // 1000
            last_ms = self.timeline.entries[-1].source_pts_us // 1000
            if start_ms < first_ms - 100 or end_ms > last_ms + 100:
                self.timeline = extract_clip_pts_timeline(self.video_path, start_ms=start_ms, end_ms=end_ms)
        return self.timeline

    @property
    def geometry(self) -> FrameGeometry:
        if self._explicit_geometry is not None:
            return self._explicit_geometry
        tl = self._ensure_timeline()
        return FrameGeometry(
            coded_width=tl.coded_width,
            coded_height=tl.coded_height,
            rotation=tl.rotation,
        )

    def _put_cache(self, pts_us: int, item: DecodedUprightFrame) -> None:
        if pts_us in self._cache:
            self._cache.move_to_end(pts_us)
        self._cache[pts_us] = item
        while len(self._cache) > self.max_cache_frames:
            self._cache.popitem(last=False)

    def iter_frames(
        self,
        start_pts_us: int,
        end_pts_us: int,
        pad_before_us: int = 0,
        pad_after_us: int = 0,
    ) -> Iterator[DecodedUprightFrame]:
        return self.iter_window(
            start_pts_us=start_pts_us,
            end_pts_us=end_pts_us,
            pad_before_us=pad_before_us,
            pad_after_us=pad_after_us,
        )

    def iter_window(
        self,
        start_pts_us: int,
        end_pts_us: int,
        pad_before_us: int = 250_000,
        pad_after_us: int = 250_000,
    ) -> Generator[DecodedUprightFrame, None, None]:
        """
        串流解碼 `[start_pts_us - pad_before_us, end_pts_us + pad_after_us]` 區間內之直立高解析影格。
        每一格皆附帶權威 `source_pts_us` 與 `frame_sha256` 證據雜湊。
        """
        s_us = max(0, int(start_pts_us) - max(0, int(pad_before_us)))
        e_us = int(end_pts_us) + max(0, int(pad_after_us))
        tl = self._ensure_timeline(start_ms=s_us // 1000, end_ms=(e_us // 1000) + 1)
        e_us = min(tl.duration_us, e_us)

        geom = self._explicit_geometry or FrameGeometry(
            coded_width=tl.coded_width,
            coded_height=tl.coded_height,
            rotation=tl.rotation,
        )

        window_entries = tl.slice_window(s_us, e_us, pad_us=0)
        if not window_entries:
            return

        if tl.clock_source != "ffprobe_pts":
            raise SourceUnavailableError("原片缺少可驗證的呈現時間碼")
        index_by_pts = {entry.source_pts_us: entry.source_frame_index for entry in window_entries}
        with av.open(str(self.video_path)) as source:
            stream = source.streams.video[0]
            if stream.time_base and s_us > 0:
                seek_offset = int((s_us / 1_000_000) / stream.time_base)
                source.seek(seek_offset, stream=stream, backward=True)
            last_pts = -1
            for frame in source.decode(stream):
                if frame.pts is None or frame.time_base is None or frame.is_corrupt:
                    continue
                pts_us = round(frame.pts * frame.time_base * 1_000_000)
                if pts_us < s_us or pts_us <= last_pts:
                    continue
                if pts_us > e_us:
                    break
                frame_index = index_by_pts.get(pts_us)
                if frame_index is None:
                    continue
                upright = rotate_coded_frame_to_upright(frame.to_ndarray(format="bgr24"), geom)
                small = cv2.resize(upright, (64, 64), interpolation=cv2.INTER_AREA)
                decoded = DecodedUprightFrame(
                    source_frame_index=frame_index,
                    source_pts_us=pts_us,
                    frame_bgr=upright,
                    geometry=geom,
                    frame_sha256=hashlib.sha256(small.tobytes() + str(pts_us).encode()).hexdigest(),
                )
                self._put_cache(pts_us, decoded)
                last_pts = pts_us
                yield decoded

    def read_frame_at_pts(self, target_pts_us: int) -> DecodedUprightFrame:
        """讀取單一指定 PTS (微秒) 最接近之直立影格，優先命中 LRU 快取。"""
        tl = self._ensure_timeline(
            start_ms=max(0, (target_pts_us // 1000) - 500),
            end_ms=(target_pts_us // 1000) + 500,
        )
        snapped_pts_us, _, _ = tl.snap_ms_to_pts_us(target_pts_us / 1000.0)
        if snapped_pts_us in self._cache:
            self._cache.move_to_end(snapped_pts_us)
            return self._cache[snapped_pts_us]

        frames = self.iter_window(snapped_pts_us, snapped_pts_us, 0, 0)
        try:
            decoded = next(frames, None)
        finally:
            frames.close()
        if decoded is None:
            raise SourceUnavailableError(f"找不到 PTS={snapped_pts_us}us 對應的原片影格")
        return decoded
