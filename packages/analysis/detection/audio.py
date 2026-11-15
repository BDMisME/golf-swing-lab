import logging
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class AudioExtractionResult:
    transients: list[int] = field(default_factory=list)
    status: str = "ok"  # "ok", "no_audio", "timeout", "error", "too_short"
    error_message: str | None = None

    def __iter__(self):
        return iter(self.transients)

    def __len__(self):
        return len(self.transients)

    def __getitem__(self, index):
        return self.transients[index]


def extract_audio_transients(
    video_path: str | Path,
    start_ms: int | None = None,
    duration_ms: int | None = None,
    timeout: int | None = None,
) -> AudioExtractionResult:
    """
    從影片音訊軌抽取短時能量脈衝時間碼 (ms)。
    支援：
    1. 局部時間區間快速抽取 (start_ms, duration_ms)
    2. 動態逾時機制，避免長影片受固定 timeout 影響中斷
    3. 明確回傳解碼狀態與失敗原因 (no_audio, timeout, ffmpeg_error, ok)
    """
    try:
        cmd = ["ffmpeg", "-v", "error"]
        if start_ms is not None and start_ms > 0:
            cmd.extend(["-ss", f"{start_ms / 1000.0:.3f}"])
        if duration_ms is not None and duration_ms > 0:
            cmd.extend(["-t", f"{duration_ms / 1000.0:.3f}"])

        cmd.extend([
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "8000",
            "-f",
            "s16le",
            "-",
        ])

        # 動態計算逾時時間：至少 15 秒，若是局部區間則 8 秒，長片則給予充足餘裕
        actual_timeout = timeout
        if actual_timeout is None:
            if duration_ms is not None:
                actual_timeout = max(8, int(duration_ms / 1000.0 * 0.5) + 5)
            else:
                actual_timeout = 25  # 預設長片全量抽取上限提高至 25 秒

        proc = subprocess.run(cmd, capture_output=True, timeout=actual_timeout)
        if proc.returncode != 0:
            stderr_str = proc.stderr.decode("utf-8", errors="ignore")
            if "does not contain any stream" in stderr_str or "matches no streams" in stderr_str:
                return AudioExtractionResult([], status="no_audio", error_message="影片無音訊軌道")
            return AudioExtractionResult([], status="error", error_message=f"FFmpeg 解碼失敗: {stderr_str.strip()[:120]}")

        if not proc.stdout:
            return AudioExtractionResult([], status="no_audio", error_message="未讀取到音訊數據")

        audio_data = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32)
        if len(audio_data) < 8000 * 0.15:
            return AudioExtractionResult([], status="too_short", error_message="音訊數據長度過短 (<150ms)")

        window_size = int(8000 * 0.05)  # 50ms
        hop_size = int(8000 * 0.02)  # 20ms
        energies: list[float] = []
        timestamps: list[int] = []
        time_offset_ms = start_ms if start_ms is not None else 0

        for i in range(0, len(audio_data) - window_size, hop_size):
            chunk = audio_data[i : i + window_size]
            rms = float(np.sqrt(np.mean(chunk**2)))
            energies.append(rms)
            timestamps.append(time_offset_ms + int(round(i * 1000.0 / 8000.0)))

        if not energies:
            return AudioExtractionResult([], status="ok", error_message=None)

        arr_e = np.array(energies)
        diff_e = np.diff(arr_e, prepend=arr_e[0])
        thresh = float(np.percentile(diff_e, 94))
        transients: list[int] = []
        for k in range(1, len(diff_e) - 1):
            if diff_e[k] > thresh and diff_e[k] > diff_e[k - 1] and diff_e[k] > diff_e[k + 1]:
                transients.append(timestamps[k])

        return AudioExtractionResult(transients, status="ok", error_message=None)
    except subprocess.TimeoutExpired:
        logger.warning(f"音訊抽取逾時 ({actual_timeout}s): {video_path}")
        return AudioExtractionResult([], status="timeout", error_message=f"音訊解碼逾時超過 {actual_timeout} 秒")
    except Exception as exc:
        logger.warning(f"音訊抽取異常: {exc}")
        return AudioExtractionResult([], status="error", error_message=str(exc))
