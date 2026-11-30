from __future__ import annotations

import math
from typing import Any, TYPE_CHECKING

import numpy as np

from packages.analysis.events.geometry import _get_lm_xyv, _midpoint, _spine_angle_deg
from packages.analysis.pose.extractor import FramePoseResult

if TYPE_CHECKING:
    from packages.analysis.events.state_machine import DetectedEvent


def compute_observable_metrics(
    frames: list[FramePoseResult],
    events: list[DetectedEvent],
    model_version: str = "pose-v2",
    event_frames: dict[str, FramePoseResult] | None = None,
) -> list[dict[str, Any]]:
    """
    依據可見 2D 關鍵點與階段事件計算可追溯之 DTL 動作指標。
    若特定階段關鍵點缺失或信心度 < 0.50，該指標設為 value=None 並誠實標記，絕不捏造數值。
    支援優先使用局部高 FPS 精修之真實影格 (event_frames)。
    若時序存在異常 (unreliable)，節奏與下桿時間明確設為 value=None，絕不虛構分數。
    """
    if not frames or not events:
        return []

    event_map = {e.event_name: e.time_ms for e in events}

    def get_event_frame(ev_name: str) -> tuple[FramePoseResult | None, int]:
        """優先使用精修影格，否則使用最近影格，並回傳影格與時間偏差 (ms)。"""
        if event_frames and ev_name in event_frames:
            ef = event_frames[ev_name]
            target_t = event_map.get(ev_name)
            delta = abs(ef.time_ms - target_t) if target_t is not None else 0
            return ef, delta
        target_t = event_map.get(ev_name)
        if target_t is None:
            return None, 0
        nf = min(frames, key=lambda f: abs(f.time_ms - target_t))
        return nf, abs(nf.time_ms - target_t)

    f_addr, _ = get_event_frame("address")
    f_take, _ = get_event_frame("takeaway")
    f_back, _ = get_event_frame("backswing")
    f_top, _ = get_event_frame("top")
    f_down, _ = get_event_frame("downswing")
    f_imp, _ = get_event_frame("impact_estimated")
    f_fin, _ = get_event_frame("finish")

    metrics: list[dict[str, Any]] = []

    # 1. 軀幹前傾穩定 (spine_tilt_delta_deg)
    angle_addr, conf_addr = _spine_angle_deg(f_addr) if f_addr else (None, 0.0)
    angle_imp, conf_imp = _spine_angle_deg(f_imp) if f_imp else (None, 0.0)
    if angle_addr is not None and angle_imp is not None and min(conf_addr, conf_imp) >= 0.50:
        spine_delta = abs(angle_imp - angle_addr)
        metrics.append(
            {
                "metric_key": "spine_tilt_address_deg",
                "value": round(angle_addr, 2),
                "unit": "deg_2d",
                "confidence": round(conf_addr, 3),
                "source": model_version,
                "observability": "observed_2d",
            }
        )
        metrics.append(
            {
                "metric_key": "spine_tilt_impact_deg",
                "value": round(angle_imp, 2),
                "unit": "deg_2d",
                "confidence": round(conf_imp, 3),
                "source": model_version,
                "observability": "observed_2d",
            }
        )
        metrics.append(
            {
                "metric_key": "spine_tilt_delta_deg",
                "value": round(spine_delta, 2),
                "unit": "deg_2d",
                "confidence": round(min(conf_addr, conf_imp), 3),
                "source": model_version,
                "observability": "observed_2d",
            }
        )
    else:
        metrics.append(
            {
                "metric_key": "spine_tilt_delta_deg",
                "value": None,
                "unit": "deg_2d",
                "confidence": 0.0,
                "source": model_version,
                "observability": "observed_2d",
            }
        )

    # 2. 頭部相對位移 (head_displacement_ratio)
    head_ratio: float | None = None
    head_conf = 0.0
    if f_addr and f_imp and "nose" in f_addr.landmarks:
        sh = _midpoint(f_addr, "left_shoulder", "right_shoulder")
        hp = _midpoint(f_addr, "left_hip", "right_hip")
        aspect = f_addr.image_width / f_addr.image_height if f_addr.image_width and f_addr.image_height else 1.0
        torso_len = math.hypot((sh[0] - hp[0]) * aspect, sh[1] - hp[1]) if (sh and hp) else 0.0
        addr_nose = _get_lm_xyv(f_addr.landmarks.get("nose"))
        if addr_nose and sh and hp and torso_len > 1e-4 and min(sh[2], hp[2], addr_nose[2]) >= 0.50:
            # 精修端點可能也在一般取樣中。依原片時間去重，兩端都需要可見。
            window = {f.time_ms: f for f in frames if f_addr.time_ms <= f.time_ms <= f_imp.time_ms}
            window.update({f_addr.time_ms: f_addr, f_imp.time_ms: f_imp})
            visible = [(t, point) for t, fr in sorted(window.items())
                       if (point := _get_lm_xyv(fr.landmarks.get("nose"))) and point[2] >= 0.50]
            if (len(visible) >= 3 and visible[0][0] == f_addr.time_ms and visible[-1][0] == f_imp.time_ms
                    and len(visible) >= 0.7 * len(window)
                    and all(b[0] - a[0] <= 250 for a, b in zip(visible, visible[1:], strict=False))):
                head_ratio = round(max(math.hypot((point[0] - addr_nose[0]) * aspect,
                                                  point[1] - addr_nose[1]) for _, point in visible) / torso_len, 4)
                head_conf = round(min(sh[2], hp[2], float(np.mean([point[2] for _, point in visible]))), 3)

    metrics.append(
        {
            "metric_key": "head_displacement_ratio",
            "value": head_ratio,
            "unit": "torso_ratio",
            "confidence": head_conf,
            "source": model_version,
            "observability": "observed_2d",
        }
    )

    # 3. 手部上下桿路徑平面差距 (單球 single_swing_plane_gap_ratio) 與相容指標 (hand_path_deviation_ratio)
    plane_gap: float | None = None
    plane_conf = 0.0
    if f_back and f_down:
        w_back = _midpoint(f_back, "left_wrist", "right_wrist")
        w_down = _midpoint(f_down, "left_wrist", "right_wrist")
        if w_back and w_down and min(w_back[2], w_down[2]) >= 0.50:
            plane_gap = round(math.hypot(w_back[0] - w_down[0], (w_back[1] - w_down[1]) * 0.5), 4)
            plane_conf = round(min(w_back[2], w_down[2]), 3)

    metrics.append(
        {
            "metric_key": "single_swing_plane_gap_ratio",
            "value": plane_gap,
            "unit": "ratio",
            "confidence": plane_conf,
            "source": model_version,
            "observability": "observed_2d",
        }
    )
    metrics.append(
        {
            "metric_key": "hand_path_deviation_ratio",
            "value": plane_gap,
            "unit": "ratio",
            "confidence": plane_conf,
            "source": model_version,
            "observability": "observed_2d",
        }
    )

    # 4. 上下桿節奏比 (backswing_downswing_ratio) 與 P0-3 異常時序保護
    top_ev = next((e for e in events if e.event_name == "top"), None)
    imp_ev = next((e for e in events if "impact" in e.event_name), None)
    takeaway_ev = next((e for e in events if e.event_name == "takeaway"), None)
    addr_ev = next((e for e in events if e.event_name == "address"), None)
    start_ev = takeaway_ev or addr_ev

    is_timing_anomalous = False
    if top_ev and imp_ev:
        cur_ds = imp_ev.time_ms - top_ev.time_ms
        if cur_ds < 180 or cur_ds > 650:
            is_timing_anomalous = True
        if "timing_anomaly_detected" in top_ev.detection_sources or "timing_anomaly_detected" in imp_ev.detection_sources:
            is_timing_anomalous = True
    if start_ev and top_ev and start_ev.time_ms >= top_ev.time_ms:
        is_timing_anomalous = True

    if is_timing_anomalous or not (start_ev and top_ev and imp_ev):
        metrics.append(
            {
                "metric_key": "backswing_ms",
                "value": None,
                "unit": "ms",
                "confidence": 0.0,
                "source": model_version,
                "observability": "estimated",
                "details": {"reason": "揮桿時序異常或不可靠，依誠信原則不予評分", "unreliable": True},
            }
        )
        metrics.append(
            {
                "metric_key": "downswing_ms",
                "value": None,
                "unit": "ms",
                "confidence": 0.0,
                "source": model_version,
                "observability": "estimated",
                "details": {"reason": "揮桿時序異常或不可靠，依誠信原則不予評分", "unreliable": True},
            }
        )
        metrics.append(
            {
                "metric_key": "backswing_downswing_ratio",
                "value": None,
                "unit": "ratio",
                "confidence": 0.0,
                "source": model_version,
                "observability": "estimated",
                "details": {"reason": "揮桿時序異常或不可靠，依誠信原則不予評分", "unreliable": True},
            }
        )
    else:
        # 嚴格以 finalized event timestamps 計算時間型指標 (P0-B: 杜絕混用影格時間產生不同數值)
        bs_ms = top_ev.time_ms - start_ev.time_ms
        ds_ms = imp_ev.time_ms - top_ev.time_ms
        tempo_ratio = round(bs_ms / float(ds_ms), 2)
        tempo_conf = round(min(start_ev.confidence, top_ev.confidence, imp_ev.confidence), 3)

        _, delta_start = get_event_frame("takeaway" if takeaway_ev else "address")
        _, delta_top = get_event_frame("top")
        _, delta_imp = get_event_frame("impact_estimated")

        metrics.append(
            {
                "metric_key": "backswing_ms",
                "value": float(bs_ms),
                "unit": "ms",
                "confidence": tempo_conf,
                "source": model_version,
                "observability": "estimated",
                "details": {
                    "event_start_ms": start_ev.time_ms,
                    "event_top_ms": top_ev.time_ms,
                    "frame_delta_ms": max(delta_start, delta_top),
                },
            }
        )
        metrics.append(
            {
                "metric_key": "downswing_ms",
                "value": float(ds_ms),
                "unit": "ms",
                "confidence": tempo_conf,
                "source": model_version,
                "observability": "estimated",
                "details": {
                    "event_top_ms": top_ev.time_ms,
                    "event_impact_ms": imp_ev.time_ms,
                    "frame_delta_ms": max(delta_top, delta_imp),
                },
            }
        )
        metrics.append(
            {
                "metric_key": "backswing_downswing_ratio",
                "value": tempo_ratio,
                "unit": "ratio",
                "confidence": tempo_conf,
                "source": model_version,
                "observability": "estimated",
                "details": {
                    "formula": "backswing_ms / downswing_ms",
                    "backswing_ms": float(bs_ms),
                    "downswing_ms": float(ds_ms),
                },
            }
        )

    # 5. 收桿姿勢穩定 (finish_hold_ms & finish_sway_ratio)
    finish_hold: float | None = None
    finish_sway: float | None = None
    finish_conf = 0.0
    follow_ms = event_map.get("follow_through")
    if f_fin and follow_ms is not None:
        post_frames = [
            fr for fr in frames if follow_ms <= fr.time_ms <= f_fin.time_ms
        ]
        if len(post_frames) >= 2:
            # 收桿窗口由隨揮至站定結束，只計算連續可見且手部仍維持高位的區間。
            first_wrist = _midpoint(post_frames[0], "left_wrist", "right_wrist")
            stable_frames: list[FramePoseResult] = []
            for fr in post_frames:
                wrist = _midpoint(fr, "left_wrist", "right_wrist")
                hip = _midpoint(fr, "left_hip", "right_hip")
                if (fr.pose_confidence < 0.50 or not wrist or not hip or not first_wrist
                        or min(wrist[2], hip[2]) < 0.50 or wrist[1] > first_wrist[1] + 0.10):
                    break
                if stable_frames and fr.time_ms - stable_frames[-1].time_ms > 200:
                    break
                stable_frames.append(fr)
            hip_xs: list[float] = []
            confs_fin: list[float] = []
            for fr in stable_frames:
                hp = _midpoint(fr, "left_hip", "right_hip")
                if hp:
                    hip_xs.append(hp[0])
                    confs_fin.append(hp[2])
            if len(hip_xs) >= 2:
                finish_hold = float(stable_frames[-1].time_ms - stable_frames[0].time_ms)
                finish_sway = round(float(max(hip_xs) - min(hip_xs)), 4)
                finish_conf = round(float(np.mean(confs_fin)), 3)

    metrics.append(
        {
            "metric_key": "finish_hold_ms",
            "value": finish_hold,
            "unit": "ms",
            "confidence": finish_conf,
            "source": model_version,
            "observability": "observed_2d",
            "details": {"window_start_ms": follow_ms, "window_end_ms": f_fin.time_ms if f_fin else None},
        }
    )
    metrics.append(
        {
            "metric_key": "finish_sway_ratio",
            "value": finish_sway,
            "unit": "ratio",
            "confidence": finish_conf,
            "source": model_version,
            "observability": "observed_2d",
        }
    )

    return metrics
