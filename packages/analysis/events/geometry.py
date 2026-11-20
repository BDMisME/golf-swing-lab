import math
from typing import Any

from packages.analysis.pose.extractor import FramePoseResult


def _get_lm_xyv(lm: Any) -> tuple[float, float, float] | None:
    if lm is None:
        return None
    if isinstance(lm, dict):
        return (float(lm["x"]), float(lm["y"]), float(lm.get("visibility", 0.0)))
    return (float(lm.x), float(lm.y), float(getattr(lm, "visibility", 0.0)))


def _midpoint(
    frame: FramePoseResult, left_key: str, right_key: str
) -> tuple[float, float, float] | None:
    """
    計算左右關鍵點之中點，採用平滑可見度加權融合 (Visibility-Weighted Blending)。
    在 DTL (Down-The-Line) 視角中，單側肢體常被身體遮擋；
    若單側可見度極低而另一側清晰，嚴禁等權重平均（防止垃圾座標拉偏真實肢體），
    並以平滑權重無縫過渡，徹底消除單幀遮擋跳動。
    """
    l_xyv = _get_lm_xyv(frame.landmarks.get(left_key))
    r_xyv = _get_lm_xyv(frame.landmarks.get(right_key))
    if not l_xyv and not r_xyv:
        return None
    if l_xyv and not r_xyv:
        return l_xyv if l_xyv[2] >= 0.25 else None
    if r_xyv and not l_xyv:
        return r_xyv if r_xyv[2] >= 0.25 else None

    # l_xyv 與 r_xyv 均存在
    assert l_xyv is not None and r_xyv is not None
    l_vis = l_xyv[2]
    r_vis = r_xyv[2]
    if l_vis < 0.20 and r_vis < 0.20:
        return None

    # 若一側可見度極高且另一側極低，完全以清晰側為準
    if r_vis >= 0.45 and l_vis < 0.25:
        return r_xyv
    if l_vis >= 0.45 and r_vis < 0.25:
        return l_xyv

    # 否則使用可見度平滑加權融合
    w_l = max(0.01, l_vis - 0.15)
    w_r = max(0.01, r_vis - 0.15)
    total_w = w_l + w_r
    merged_x = (l_xyv[0] * w_l + r_xyv[0] * w_r) / total_w
    merged_y = (l_xyv[1] * w_l + r_xyv[1] * w_r) / total_w
    merged_vis = (l_vis * w_l + r_vis * w_r) / total_w
    return (merged_x, merged_y, merged_vis)


def _spine_angle_deg(frame: FramePoseResult) -> tuple[float | None, float]:
    """計算 2D DTL 影像中肩中心與髖中心連線相對於垂直線之前傾角度（度）。"""
    sh = _midpoint(frame, "left_shoulder", "right_shoulder")
    hp = _midpoint(frame, "left_hip", "right_hip")
    if not sh or not hp:
        return None, 0.0
    aspect = frame.image_width / frame.image_height if frame.image_width and frame.image_height else 1.0
    dx = (sh[0] - hp[0]) * aspect
    dy = hp[1] - sh[1]
    if abs(dy) < 1e-4:
        return None, 0.0
    angle = math.degrees(math.atan2(abs(dx), max(1e-4, dy)))
    return angle, min(sh[2], hp[2])
