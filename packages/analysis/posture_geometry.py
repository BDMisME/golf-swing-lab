from __future__ import annotations

import math
from typing import Any


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        v = float(val)
        return v if not (math.isnan(v) or math.isinf(v)) else None
    except (ValueError, TypeError):
        return None


def _get_lm_xyv(pt: Any) -> tuple[float, float, float] | None:
    """提取關鍵點 (x, y, visibility)。"""
    if not pt or not isinstance(pt, dict):
        return None
    x = _safe_float(pt.get("x"))
    y = _safe_float(pt.get("y"))
    v = _safe_float(pt.get("visibility"))
    if v is None:
        v = _safe_float(pt.get("confidence", 0.8))
    if x is None or y is None:
        return None
    return (x, y, v if v is not None else 0.5)


def _extract_display_dimensions_and_aspect(
    swing: dict[str, Any],
) -> tuple[int | None, int | None, float | None]:
    """
    從揮桿資料字典提取影像顯示寬高與長寬比 (Aspect Ratio = Display Width / Display Height)。
    統一資料契約：
    1. 若已提供 display_width / display_height，或標註 is_display_dimensions=True，直接採納。
    2. 若已提供 aspect_ratio 且與現有 (w / h) 相符，直接採納，嚴禁因 rotation 重複交換。
    3. 若僅提供原始編碼尺寸 (coded_width, coded_height) 或未校正之尺寸，才依據 rotation (90°/270°) 交換一次。
    """
    if not isinstance(swing, dict):
        return None, None, None

    calib = swing.get("calibration_params") or {}
    q_meta = swing.get("quality_metadata") or {}
    vid_meta = swing.get("video") or {}

    # 1. 檢查是否有已明確宣告的 display 尺寸
    disp_w = _safe_float(swing.get("display_width") or calib.get("display_width"))
    disp_h = _safe_float(swing.get("display_height") or calib.get("display_height"))
    disp_aspect = _safe_float(
        swing.get("display_aspect_ratio")
        or swing.get("aspect_ratio")
        or calib.get("display_aspect_ratio")
        or calib.get("aspect_ratio")
    )

    if disp_w and disp_h and disp_w > 0 and disp_h > 0:
        w_int = int(round(disp_w))
        h_int = int(round(disp_h))
        aspect = disp_aspect or round(w_int / h_int, 4)
        return w_int, h_int, aspect

    # 2. 檢查是否標註為已套用旋轉之顯示尺寸 (is_display_dimensions)
    is_already_display = bool(
        swing.get("is_display_dimensions")
        or calib.get("is_display_dimensions")
        or calib.get("is_aspect_corrected")
    )

    # 3. 提取一般寬高與旋轉
    coded_w = _safe_float(swing.get("coded_width") or vid_meta.get("width"))
    coded_h = _safe_float(swing.get("coded_height") or vid_meta.get("height"))

    w = (
        coded_w
        or _safe_float(swing.get("video_width"))
        or _safe_float(calib.get("video_width"))
        or _safe_float(q_meta.get("video_width"))
    )
    h = (
        coded_h
        or _safe_float(swing.get("video_height"))
        or _safe_float(calib.get("video_height"))
        or _safe_float(q_meta.get("video_height"))
    )
    rot = (
        _safe_float(swing.get("video_rotation"))
        or _safe_float(calib.get("video_rotation"))
        or _safe_float(vid_meta.get("rotation"))
        or 0.0
    )

    if w and h and w > 0 and h > 0:
        w_int = int(round(w))
        h_int = int(round(h))
        rot_int = int(round(rot))

        # 若已標註為 display dimensions，絕不重複交換
        if is_already_display:
            aspect = disp_aspect or round(w_int / h_int, 4)
            return w_int, h_int, aspect

        # 若已提供 aspect_ratio，且現有 (w_int / h_int) 已經與 aspect_ratio 吻合（誤差 < 0.01）
        # 說明此寬高已經是顯示尺寸，絕不能再交換！
        if disp_aspect and disp_aspect > 0:
            current_ratio = w_int / h_int
            if abs(current_ratio - disp_aspect) < 0.01:
                return w_int, h_int, round(disp_aspect, 4)
            swapped_ratio = h_int / w_int
            if abs(swapped_ratio - disp_aspect) < 0.01:
                return h_int, w_int, round(disp_aspect, 4)

        # 未標示且無明確長寬比對齊時，依 rotation (90/270) 執行一次旋轉校正
        if rot_int in (90, 270, -90, -270):
            w_int, h_int = h_int, w_int

        aspect = round(w_int / h_int, 4)
        return w_int, h_int, aspect

    if disp_aspect and disp_aspect > 0:
        return None, None, round(disp_aspect, 4)

    return None, None, None


def _make_isotropic_landmarks(
    lm_dict: dict[str, Any] | None,
    aspect_ratio: float | None,
) -> dict[str, tuple[float, float, float]] | None:
    """
    將 MediaPipe / YOLO 歸一化 [0, 1] 關鍵點轉換為以影像高度為基準的等比例 (Isotropic) 2D 座標。
    x_iso = x_norm * (W / H) = x_norm * aspect_ratio
    y_iso = y_norm
    若缺少長寬比資訊，回傳 None（標記幾何資訊不足，不推算 2D 差異）。
    """
    if not lm_dict or not aspect_ratio or aspect_ratio <= 0:
        return None
    iso_dict: dict[str, tuple[float, float, float]] = {}
    for k, v in lm_dict.items():
        if isinstance(v, dict):
            pt = _get_lm_xyv(v)
            if pt is not None:
                iso_dict[k] = (pt[0] * aspect_ratio, pt[1], pt[2])
    return iso_dict if iso_dict else None


def _midpoint_xyv(
    lm_dict: dict[str, tuple[float, float, float]],
    k1: str,
    k2: str,
) -> tuple[float, float, float] | None:
    """計算兩個等比例關鍵點之中點座標與可見度。"""
    p1 = lm_dict.get(k1)
    p2 = lm_dict.get(k2)
    if not p1 and not p2:
        return None
    if p1 and not p2:
        return p1 if p1[2] >= 0.25 else None
    if p2 and not p1:
        return p2 if p2[2] >= 0.25 else None
    assert p1 is not None and p2 is not None
    w1 = max(0.01, p1[2])
    w2 = max(0.01, p2[2])
    tot = w1 + w2
    mx = (p1[0] * w1 + p2[0] * w2) / tot
    my = (p1[1] * w1 + p2[1] * w2) / tot
    mv = (p1[2] * w1 + p2[2] * w2) / tot
    return (mx, my, mv)


def _compute_torso_length(lm_dict: dict[str, tuple[float, float, float]]) -> tuple[float | None, float]:
    """計算雙肩中點至雙髖中點在等比例座標系下之 2D 歐氏長度 (作為正規化尺標)。"""
    sh = _midpoint_xyv(lm_dict, "left_shoulder", "right_shoulder")
    hp = _midpoint_xyv(lm_dict, "left_hip", "right_hip")
    if not sh or not hp:
        return None, 0.0
    dx = sh[0] - hp[0]
    dy = sh[1] - hp[1]
    dist = math.sqrt(dx * dx + dy * dy)
    conf = min(sh[2], hp[2])
    if dist < 0.04:  # 不合常理之軀幹尺度
        return None, 0.0
    return dist, conf


def _compute_spine_tilt_deg(lm_dict: dict[str, tuple[float, float, float]]) -> tuple[float | None, float]:
    """計算肩中點與髖中點連線在等比例座標系下相對於垂直線之 2D DTL 前傾角度。"""
    sh = _midpoint_xyv(lm_dict, "left_shoulder", "right_shoulder")
    hp = _midpoint_xyv(lm_dict, "left_hip", "right_hip")
    if not sh or not hp:
        return None, 0.0
    dx = sh[0] - hp[0]
    dy = hp[1] - sh[1]  # 影像中 y 軸向下，dy 為髖在肩下方的高度差
    if dy <= 1e-4:
        return None, 0.0
    angle = math.degrees(math.atan2(abs(dx), max(1e-4, dy)))
    conf = min(sh[2], hp[2])
    return angle, conf


def _compute_wrist_height_ratio(
    lm_dict: dict[str, tuple[float, float, float]],
    torso_len: float,
) -> tuple[float | None, float]:
    """計算雙手手腕中點相對於雙髖中點在等比例座標系下之垂直高度比 (% of torso)。"""
    wr = _midpoint_xyv(lm_dict, "left_wrist", "right_wrist")
    hp = _midpoint_xyv(lm_dict, "left_hip", "right_hip")
    if not wr or not hp or torso_len <= 0.04:
        return None, 0.0
    vert_delta = hp[1] - wr[1]
    ratio = (vert_delta / torso_len) * 100.0
    conf = min(wr[2], hp[2])
    return ratio, conf


def _compute_head_displacement_pct(
    addr_lms: dict[str, tuple[float, float, float]],
    target_lms: dict[str, tuple[float, float, float]],
    torso_len: float,
) -> tuple[float | None, float]:
    """計算目標階段頭部 (nose) 相對站姿頭部在等比例座標系下之 2D 歐氏位移比例 (% of torso)。"""
    n1 = addr_lms.get("nose")
    n2 = target_lms.get("nose")
    if not n1 or not n2 or torso_len <= 0.04:
        return None, 0.0
    dx = n2[0] - n1[0]
    dy = n2[1] - n1[1]
    dist = math.sqrt(dx * dx + dy * dy)
    pct = (dist / torso_len) * 100.0
    conf = min(n1[2], n2[2])
    return pct, conf


def _compute_hip_displacement_pct(
    addr_lms: dict[str, tuple[float, float, float]],
    impact_lms: dict[str, tuple[float, float, float]],
    torso_len: float,
) -> tuple[float | None, float]:
    """
    計算擊球瞬間相較準備姿勢時雙髖中點在等比例座標系下之 2D 平面位移比 (% of torso)。
    【最高誠信原則與運動學說明】：
    本指標僅計算 2D 影像投影平面上雙髖中點之歐氏位移距離 (Euclidean Distance)，
    無法推論 3D 空間之骨盆旋轉角度 (Pelvis Rotation)，亦無法單由平面位移大小區分
    臀部是向後退開清出擊球通道 (Hip Clearance) 抑或向前頂出 (Early Extension)。
    嚴禁將此歐氏位移距離直接當作骨盆旋轉度數或具方向性之後退量。
    """
    hp1 = _midpoint_xyv(addr_lms, "left_hip", "right_hip")
    hp2 = _midpoint_xyv(impact_lms, "left_hip", "right_hip")
    if not hp1 or not hp2 or torso_len <= 0.04:
        return None, 0.0
    dx = hp2[0] - hp1[0]
    dy = hp2[1] - hp1[1]
    dist = math.sqrt(dx * dx + dy * dy)
    pct = (dist / torso_len) * 100.0
    conf = min(hp1[2], hp2[2])
    return pct, conf


_compute_hip_clearance_pct = _compute_hip_displacement_pct


# =========================================================================
# 影格檢索：嚴格時序邊界與事件對齊（P0-C）
# =========================================================================

def _find_user_landmarks_for_phase(
    keyframes: list[dict[str, Any]],
    target_time_ms: int | None,
    phase_name: str,
    min_time_ms: int | None = None,
    max_time_ms: int | None = None,
    forbidden_times: set[int] | None = None,
    max_tolerance_ms: int = 250,
) -> tuple[dict[str, Any] | None, int | None, float, int | None]:
    """
    從使用者 keyframes_json 找到最接近目標時間碼且符合階段時序邊界的真實 landmarks。
    回傳: (landmarks_dict, frame_time_ms, pose_confidence, frame_time_error_ms)
    """
    if not keyframes or target_time_ms is None or target_time_ms <= 0:
        return None, None, 0.0, None

    forbidden = forbidden_times or set()
    best_kf = None
    best_diff = float("inf")

    for kf in keyframes:
        t_val = kf.get("time_ms")
        if t_val is None:
            continue
        try:
            t = int(t_val)
        except (ValueError, TypeError):
            continue

        if t in forbidden:
            continue
        if min_time_ms is not None and t < min_time_ms:
            continue
        if max_time_ms is not None and t > max_time_ms:
            continue

        diff = abs(t - target_time_ms)
        if diff < best_diff:
            best_diff = diff
            best_kf = kf

    if best_kf is not None and best_diff <= max_tolerance_ms:
        lms = best_kf.get("landmarks") or best_kf.get("keypoints") or {}
        conf = float(best_kf.get("pose_confidence", 0.8))
        f_time = int(best_kf.get("time_ms", target_time_ms))
        return lms, f_time, conf, int(best_diff)

    return None, None, 0.0, None


def _find_ref_landmarks_for_phase(
    ref_pose_artifact: dict[str, Any],
    target_time_ms: int | None,
    phase_name: str,
    min_time_ms: int | None = None,
    max_time_ms: int | None = None,
    forbidden_times: set[int] | None = None,
    max_tolerance_ms: int = 250,
) -> tuple[dict[str, Any] | None, int | None, float, int | None]:
    """
    從示範影片 pose_artifact 找到最接近目標時間碼且符合階段時序邊界的真實 landmarks。
    回傳: (landmarks_dict, frame_time_ms, pose_confidence, frame_time_error_ms)
    """
    if not ref_pose_artifact or target_time_ms is None or target_time_ms <= 0:
        return None, None, 0.0, None

    forbidden = forbidden_times or set()
    lms_dict = ref_pose_artifact.get("landmarks")
    if isinstance(lms_dict, dict) and lms_dict:
        best_k = None
        best_diff = float("inf")
        for k_str, _val in lms_dict.items():
            try:
                t = int(k_str)
            except (ValueError, TypeError):
                continue

            if t in forbidden:
                continue
            if min_time_ms is not None and t < min_time_ms:
                continue
            if max_time_ms is not None and t > max_time_ms:
                continue

            diff = abs(t - target_time_ms)
            if diff < best_diff:
                best_diff = diff
                best_k = k_str

        if best_k is not None and best_diff <= max_tolerance_ms:
            pts = lms_dict[best_k]
            vis_list = [p.get("visibility", 1.0) for p in pts.values() if isinstance(p, dict)]
            avg_vis = float(sum(vis_list) / len(vis_list)) if vis_list else 0.9
            return pts, int(best_k), avg_vis, int(best_diff)

    # 亦支援 keyframes 列表格式
    kfs = ref_pose_artifact.get("keyframes")
    if isinstance(kfs, list) and kfs:
        return _find_user_landmarks_for_phase(
            kfs,
            target_time_ms=target_time_ms,
            phase_name=phase_name,
            min_time_ms=min_time_ms,
            max_time_ms=max_time_ms,
            forbidden_times=forbidden,
            max_tolerance_ms=max_tolerance_ms,
        )

    return None, None, 0.0, None
