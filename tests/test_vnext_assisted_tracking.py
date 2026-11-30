from pathlib import Path

import cv2
import numpy as np
import pytest

from packages.analysis.tracer.assisted_tracking import AssistAnchor, track_from_anchors
from packages.analysis.tracer.frame_reader import BoundedFrameReader, DecodedUprightFrame
from packages.analysis.tracer.transforms import FrameGeometry


class FixtureFrameReader(BoundedFrameReader):
    def __init__(self, *, blank_tail: bool = False) -> None:
        rng = np.random.default_rng(51)
        texture = rng.integers(0, 255, size=(21, 21, 3), dtype=np.uint8)
        geometry = FrameGeometry(coded_width=160, coded_height=120)
        self.frames = []
        for i in range(5):
            bgr = np.zeros((120, 160, 3), dtype=np.uint8)
            if not blank_tail or i < 3:
                bgr[49:70, 61 + i:82 + i] = texture
            self.frames.append(DecodedUprightFrame(i, i * 20_000, bgr, geometry, str(i)))

    def iter_frames(self, start_pts_us: int, end_pts_us: int, pad_before_us: int = 0, pad_after_us: int = 0):
        return (f for f in self.frames if start_pts_us <= f.source_pts_us <= end_pts_us)


def test_local_flow_honors_seed_and_bounds() -> None:
    points = track_from_anchors(FixtureFrameReader(), [AssistAnchor(40_000, 73 / 160, 59 / 120)], 0, 80_000)
    assert [p.pts_us for p in points] == [0, 20_000, 40_000, 60_000, 80_000]
    assert sum(p.manual for p in points) == 1
    assert all(p.evidence_sha == str(p.frame_index) for p in points)
    assert max(abs(p.x * 160 - (71 + p.frame_index)) for p in points) < 0.25
    assert points[3].linked_pts_us == 40_000


def test_local_flow_abstains_on_missing_texture() -> None:
    points = track_from_anchors(FixtureFrameReader(blank_tail=True), [AssistAnchor(40_000, 73 / 160, 59 / 120)], 0, 80_000)
    assert max(p.pts_us for p in points) == 40_000
    with pytest.raises(ValueError, match="原片影格"):
        track_from_anchors(FixtureFrameReader(), [AssistAnchor(39_999, 0.5, 0.5)], 0, 80_000)


def test_reader_uses_decoded_frame_pts_on_240fps(tmp_path: Path) -> None:
    import subprocess

    original = tmp_path / "fixture240.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=240",
        "-t", "0.25", "-c:v", "libx264", "-y", str(original),
    ], check=True)
    reader = BoundedFrameReader(original)
    frames = list(reader.iter_frames(40_000, 72_000))
    assert [f.source_pts_us for f in frames] == [41667, 45833, 50000, 54167, 58333, 62500, 66667, 70833]
    assert reader.read_frame_at_pts(58_333).frame_sha256 == frames[4].frame_sha256
    assert cv2.countNonZero(cv2.cvtColor(frames[4].frame_bgr, cv2.COLOR_BGR2GRAY)) > 0
