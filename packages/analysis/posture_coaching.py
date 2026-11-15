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
        if not (c.is_comparable and c.is_reliable):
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
    delta_val = top_diff.delta or 0.0

    actionable_drill = None
    retest_metric_target = None

    if top_diff.id == "address_spine_tilt":
        if delta_val < 0:
            priority_fix_summary = (
                f"在準備姿勢（Address）經長寬比等比例校正後，軀幹前傾角為 {u_str}（示範選手為 {r_str}，偏直立 {d_str}）。"
                f"此為站姿幾何設定差異，建議檢視髖部後推（Hip Hinge）幅度，使胸部自然罩住球位。"
            )
        else:
            priority_fix_summary = (
                f"在準備姿勢（Address）經長寬比等比例校正後，軀幹前傾角為 {u_str}（示範選手為 {r_str}，前傾較深 {d_str}）。"
                f"建議確認重心分布，避免身體過度前傾壓迫腳趾。"
            )
        actionable_drill = {
            "name": "站姿髖關節鉸鏈（Hip Hinge）前傾設定 Drill",
            "preparation": "雙腳與肩同寬自然站立，雙手橫握球桿貼於大腿前側。",
            "execution": "膝蓋微曲保持彈性，感受髖部向後推動讓桿身順大腿下滑至膝蓋上方，上半身自然前傾約 35°~40°。",
            "checkpoint": "以 0.25× 慢動作停格檢視準備姿勢，背部維持平直延伸，非彎腰弓背或過度站直。",
        }
        retest_metric_target = "下次練習 5 球，目標：站姿軀幹前傾角調整至 35.0°~42.0° 參考區間。"

    elif top_diff.id == "top_spine_retention":
        priority_fix_summary = (
            f"在上桿頂點（Top）觀測到前傾維持變化為 {u_str}（示範選手為 {r_str}，變化偏大 {d_str}）。"
            f"顯示上桿至頂點時胸部前傾軸心有所抬起，建議在換向過程維持後背角度。"
        )
        actionable_drill = {
            "name": "臀部貼牆維持前傾軸心 Drill",
            "preparation": "站姿就位時，右臀後方輕觸球包或牆面（距離約 2 公分）。",
            "execution": "上桿時感受右臀輕貼，維持骨盆深度與軀幹前傾角度，避免頂點提早起立。",
            "checkpoint": "錄影對照 0.25× 慢動作，頂點瞬間胸口依然朝向球位。",
        }
        retest_metric_target = "下次練習 5 球，目標：頂點前傾維持變化量控制在 ≤3.5° 內。"

    elif top_diff.id == "top_head_displacement":
        priority_fix_summary = (
            f"在上桿頂點（Top）觀測到頭部相對位移比為 {u_str}（示範選手為 {r_str}，位移偏大 {d_str}）。"
            f"上桿過程頭部空間位移較大，建議運用慢動作觀察頂點頭部軸心穩定度。"
        )
        actionable_drill = {
            "name": "定點視線鎖定 Drill",
            "preparation": "在球位後方 5 公分處設定一固定地面視覺標記點。",
            "execution": "揮桿全程視線專注於該標記，上桿至頂點維持頭部空間定位。",
            "checkpoint": "以 0.25× 慢動作檢視，上桿頂點頭部高度與站姿保持一致，無下沉或拔起。",
        }
        retest_metric_target = "下次練習 5 球，目標：頂點頭部位移比控制在 ≤8.0% 身長內。"

    elif top_diff.id == "impact_spine_delta":
        priority_fix_summary = (
            f"在擊球瞬間（Impact）觀測到前傾角度變化為 {u_str}（示範選手為 {r_str}，變化偏大 {d_str}）。"
            f"下桿至觸球瞬間前傾角度變化偏大，顯示有提早起立或脫離原始旋轉平面的傾向。"
        )
        actionable_drill = {
            "name": "擊球維持胸口罩球 Drill",
            "preparation": "胸前抱一球桿橫放於雙肩，進入標準站姿。",
            "execution": "啟動下桿轉身至擊球瞬間，確保桿身持續指向球位前方地面，感受前傾維持。",
            "checkpoint": "對照 0.25× 慢動作，擊球瞬間脊椎角度與站姿相比變化不超過 3.5°。",
        }
        retest_metric_target = "下次練習 5 球，目標：擊球前傾角度變化控制在 ≤3.5° 內。"

    elif top_diff.id == "swing_tempo_ratio":
        if delta_val > 0:
            priority_fix_summary = (
                f"在擊球瞬間（Impact）上下桿節奏時間比為 {u_str}（示範選手為 {r_str}，比例偏大 {d_str}）。"
                f"上桿耗時相對於下桿較長，轉換啟動偏慢，建議運用慢動作對照頂點換向節奏。"
            )
        else:
            priority_fix_summary = (
                f"在擊球瞬間（Impact）上下桿節奏時間比為 {u_str}（示範選手為 {r_str}，比例偏小 {d_str}）。"
                f"上桿轉換過於急促，建議在上桿頂點給予充足時間完成蓄力。"
            )
        actionable_drill = {
            "name": "三拍默數節奏轉換 Drill",
            "preparation": "正常站姿，心中默念節奏口訣「1-2 上桿... 3 啟動釋放」。",
            "execution": "頂點給予 0.1 秒的從容過渡感，避免雙手急躁下砸。",
            "checkpoint": "錄影確認上桿頂點有清晰的換向過渡軌跡，非急促折返。",
        }
        retest_metric_target = "下次練習 5 球，目標：上下桿時間比維持於 2.7:1 至 3.3:1 區間。"

    elif top_diff.id == "impact_hip_clearance":
        priority_fix_summary = (
            f"在擊球瞬間（Impact）觀測到骨盆2D平面相對位移比為 {u_str}（示範選手為 {r_str}，差異 {d_str}）。"
            f"此指標為 2D 影像雙髖中點在投影平面之歐氏位移距離，無法推論 3D 骨盆旋轉角度或臀部後退方向，"
            f"不配發單向 Drill，降級為純客觀幾何觀察。"
        )
        actionable_drill = None
        retest_metric_target = "建議在 0.25× 慢動作停格檢視擊球瞬間骨盆平面位置與重心維持。"

    elif top_diff.id == "finish_spine_angle":
        priority_fix_summary = (
            f"在收桿平衡（Finish）觀測到軀幹直立角為 {u_str}（示範選手為 {r_str}，差異 {d_str}）。"
            f"收桿結束時身體未完全隨動力自然站直，可能影響動作平衡與完整性。"
        )
        actionable_drill = {
            "name": "3 秒雕像收桿平衡 Drill",
            "preparation": "正常全揮桿練習。",
            "execution": "揮桿結束後維持胸口朝向目標、右腳鞋底垂直離地的收桿姿勢，心中默數 1-2-3 不移動雙腳。",
            "checkpoint": "身體平穩站定，不前後晃動或提早收力放桿。",
        }
        retest_metric_target = "下次練習 5 球，目標：收桿完全站定直立，前傾角保持在 12.0° 內。"

    elif top_diff.id == "address_wrist_height":
        if delta_val < 0:
            priority_fix_summary = (
                f"在準備姿勢（Address）觀測到雙手手腕基準高度為 {u_str}（示範選手為 {r_str}，偏低 {d_str}）。"
                f"此為個人站姿與手臂自然垂放設定差異，不代表動作缺陷。建議透過慢放跳轉檢視手腕與大腿間距是否自然舒展。"
            )
        else:
            priority_fix_summary = (
                f"在準備姿勢（Address）觀測到雙手手腕基準高度為 {u_str}（示範選手為 {r_str}，偏高 {d_str}）。"
                f"此為個人站姿設定差異，顯示手臂向前伸展幅度較大，可對照示範選手觀察站位距離。"
            )
        actionable_drill = None
        retest_metric_target = "建議在 0.25× 慢動作播放器中對照示範選手的準備站姿手腕距離，視擊球舒適度自行微調。"

    else:
        priority_fix_summary = (
            f"在 {top_diff.phase_zh or top_diff.phase} 觀測到 {top_diff.metric_name or top_diff.name_zh} 為 {u_str}（示範選手為 {r_str}，差異 {d_str}）。"
            f"建議使用 0.25× 慢動作同步比對兩者在該影格的姿勢特徵。"
        )
        actionable_drill = None
        retest_metric_target = f"建議透過慢放跳轉至 {top_diff.phase_zh or top_diff.phase} 觀察動作差異。"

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
