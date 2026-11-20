"""依據 2D 指標證據選擇一項改善重點與練習。"""

from packages.analysis.posture_contracts import PostureMetricComparison, PriorityFixItem


def _metric_severity_score(m: PostureMetricComparison) -> float:
    """
    無量綱標準化嚴重度評分（Normalized Defect Severity）。
    杜絕將度數（°）、百分比（%）、節奏比例（ratio）之原始絕對值混排。
    """
    tol = m.moderate_tol if m.moderate_tol > 0 else 1.0
    abs_d = abs(m.delta or 0.0)
    norm_ratio = abs_d / tol
    status_weight = 2.0 if m.status in ("significant_diff", "significant_difference") else 1.0
    return status_weight * norm_ratio * m.confidence


ACTIONABLE_DRILL_METRICS = {
    "address_spine_tilt",
    "top_spine_retention",
    "top_head_displacement",
    "impact_spine_delta",
    "swing_tempo_ratio",
    "finish_spine_angle",
}
OBSERVATION_ONLY_METRICS = {
    "address_wrist_height",
    "impact_hip_clearance",
}


def _build_priority_fix(
    comparisons: list[PostureMetricComparison],
    overall_reliability: str = "high",
    is_aspect_corrected: bool = True,
    is_angle_compatible: bool = True,
    comparable_count: int = 8,
) -> PriorityFixItem | None:
    """
    Priority Fix 唯一改善重點選擇。
    【運動學與診斷可行動性原則】：
    1. 優先篩選具備有效 2D Actionable Drill 且確實構成動作缺陷的候選項目（如站姿前傾、節奏、脊椎維持）。
    2. 若指標屬於越小越好（如頂點前傾維持、頂點頭部位移），且使用者數值小於或等於示範（delta <= 0），
       代表使用者維持度優於示範，絕不得作為優先「動作缺陷」誤導使用者修正。
    3. 骨盆平面位移比與手腕高度屬於純 2D 幾何觀察指標，無法推論 3D 骨盆旋轉或站位舒適度，
       若選中則安全降級為客觀觀察（actionable_drill = None），嚴禁配發方向性假 Drill。
    4. 若所有指標皆在容許相容區間內或無可靠缺陷，回傳 None。
    """
    if not (comparisons and overall_reliability in ("high", "moderate") and is_aspect_corrected and is_angle_compatible):
        return None

    # 篩選具備改善建議資格（Coaching Eligibility）的真實動作缺陷
    real_defects = []
    for c in comparisons:
        if not (c.is_comparable and c.is_reliable and c.confidence >= 0.65):
            continue
        # 【P0 守衛】：若使用者數值落在實驗性參考區間內 (within_benchmark)，
        # 即使與示範選手有差異，亦代表個人風格差異，絕不得視為使用者動作缺陷，嚴禁配發 Drill！
        if c.benchmark_status == "within_benchmark":
            continue
        # 若為 lower_better 且 delta <= 0（使用者數值小於或等於示範），使用者維持更佳，絕非動作缺陷
        if c.id in ("top_spine_retention", "top_head_displacement", "impact_spine_delta", "finish_spine_angle") and (c.delta or 0.0) <= 0:
            continue
        # 若差異極小（abs_d <= optimal_tol），差距在允許誤差內，非顯著缺陷
        if c.delta is not None and abs(c.delta) <= c.optimal_tol:
            continue
        # 必須具有偏離狀態（significant_diff 或 moderate_diff）
        if c.status in ("significant_diff", "moderate_diff", "significant_difference", "needs_attention") or c.relative_status in ("significant_diff", "moderate_diff"):
            real_defects.append(c)

    # 分離具備 Actionable Drill 之診斷指標與純觀察指標
    actionable_candidates = [c for c in real_defects if c.id in ACTIONABLE_DRILL_METRICS]
    observation_candidates = [c for c in real_defects if c.id in OBSERVATION_ONLY_METRICS]

    actionable_candidates.sort(key=_metric_severity_score, reverse=True)
    observation_candidates.sort(key=_metric_severity_score, reverse=True)

    # 優先選取具備可行動改善方案之指標；若無，再考慮純觀察指標
    if actionable_candidates:
        top_diff = actionable_candidates[0]
    elif observation_candidates:
        top_diff = observation_candidates[0]
    elif real_defects:
        real_defects.sort(key=_metric_severity_score, reverse=True)
        top_diff = real_defects[0]
    else:
        return None

    obs_item = f"{top_diff.phase_zh or top_diff.phase} — {top_diff.metric_name or top_diff.name_zh}"
    u_str = top_diff.user_value_display or f"{top_diff.user_value}{top_diff.unit}"
    r_str = top_diff.ref_value_display or f"{top_diff.ref_value}{top_diff.unit}"
    d_str = top_diff.delta_display or f"{'+' if (top_diff.delta or 0) > 0 else ''}{top_diff.delta}{top_diff.unit}"

    actionable_drill = None
    retest_metric_target = None

    priority_fix_summary = (
        f"{top_diff.phase_zh or top_diff.phase} 的 {top_diff.metric_name or top_diff.name_zh}，"
        f"使用者為 {u_str}，示範為 {r_str}，差異為 {d_str}。"
        "請先核對關鍵影格與同鏡位的其他球，再決定是否練習調整。"
    )
    names_and_cues = {
        "address_spine_tilt": (
            "站姿髖關節鉸鏈與準備影格核對",
            "以舒適的髖部彎曲幅度準備，讓手臂自然垂放，對照自己的站姿是否每球一致。",
        ),
        "top_spine_retention": (
            "頂點肩髖連線核對",
            "慢速揮桿至頂點，觀察肩髖連線的變化方向，保持舒適幅度。",
        ),
        "impact_spine_delta": (
            "準備與擊球影格核對",
            "慢速半揮桿，並排檢視準備與推估擊球時的肩髖連線。",
        ),
        "top_head_displacement": (
            "頭部投影位移核對",
            "讓頭頸自然隨身體轉動，以慢放觀察位移是否在多球重複出現。",
        ),
        "swing_tempo_ratio": (
            "個人節奏重複練習",
            "保持自己的自然節拍，分別比較上桿和下桿耗時，觀察同一組內的變動。",
        ),
        "finish_spine_angle": (
            "自然收桿觀察",
            "以舒適速度揮桿，讓身體自然轉動至站定，再放下球桿。",
        ),
    }
    if top_diff.id in names_and_cues:
        drill_name, cue = names_and_cues[top_diff.id]
        actionable_drill = {
            "name": drill_name,
            "preparation": "固定同一球桿與鏡位，先錄 3 球作為個人基準。",
            "execution": cue,
            "checkpoint": "完成 5 次舒適速度練習後，再錄 3 球正常揮桿，核對原片、量測範圍與觸球感受。",
        }
        retest_metric_target = "比較自己的前後兩組中位數與變動範圍，並確認實際觸球感受。"
    else:
        priority_fix_summary += "此項先保留為畫面位置觀察。"
        if top_diff.id == "impact_hip_clearance":
            priority_fix_summary += "單一骨盆投影位移無法推論 3D 骨盆旋轉或腳底壓力分布。"
        retest_metric_target = f"慢放核對 {top_diff.phase_zh or top_diff.phase} 的影格與拍攝條件。"

    return PriorityFixItem(
        focus_area=obs_item,
        metric_id=top_diff.id,
        user_value=u_str,
        ref_value=r_str,
        delta=d_str,
        summary=priority_fix_summary,
        drill=actionable_drill,
        target=retest_metric_target,
        confidence=top_diff.confidence,
    )


_determine_priority_fix = _build_priority_fix
