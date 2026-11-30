"""量化姿勢比較的輸出契約。"""

from typing import Any

from pydantic import BaseModel, Field


class PostureMetricComparison(BaseModel):
    id: str
    phase: str
    phase_zh: str = ""
    metric_name: str = ""
    name_zh: str | None = None
    observation: str | None = None
    user_value: float | None = None
    user_value_display: str = ""
    ref_value: float | None = None
    ref_value_display: str = ""
    delta: float | None = None
    delta_display: str = ""
    unit: str = ""
    general_benchmark_range: str = ""  # 實驗性參考區間（獨立欄位，不可冒充示範球員數值）
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    is_reliable: bool = True
    is_comparable: bool = True
    status: str = "optimal"  # optimal | moderate_diff | significant_diff | insufficient_evidence | not_comparable
    evaluation_text: str = ""
    optimal_tol: float = 0.0
    moderate_tol: float = 0.0
    geometry_coord_system: str = "isotropic_height_normalized"
    event_accuracy_ms: int | None = None
    user_evidence: dict[str, Any] = Field(default_factory=dict)
    ref_evidence: dict[str, Any] = Field(default_factory=dict)
    relative_status: str = "aligned"  # aligned | moderate_diff | significant_diff | smaller_than_ref | larger_than_ref
    benchmark_status: str = "unassessed"  # within_benchmark | outside_benchmark | not_applicable
    target_jump_ms: int = 0
    target_jump_phase: str = ""
    recommended_speed: float = 0.5


class PriorityFixItem(BaseModel):
    focus_area: str
    metric_id: str
    user_value: str
    ref_value: str
    delta: str
    summary: str
    drill: dict[str, str] | None = None
    target: str | None = None
    confidence: float = 0.0

    @property
    def actionable_drill(self) -> dict[str, str] | None:
        return self.drill

    @property
    def issue_title(self) -> str:
        return self.focus_area


class QuantitativePostureReport(BaseModel):
    user_swing_id: str
    ref_swing_id: str | None
    club_type: str
    overall_status: str  # ready | reference_missing | not_comparable | insufficient_data
    overall_reliability: str  # high | moderate | low | unreliable
    metrics: list[PostureMetricComparison]
    priority_fix_id: str | None = None
    priority_fix_summary: str | None = None
    actionable_drill: dict[str, str] | None = None
    retest_metric_target: str | None = None
    priority_fix: PriorityFixItem | dict[str, Any] | None = None
    camera_compatibility: dict[str, Any] = Field(default_factory=dict)
    geometry_calibration: dict[str, Any] = Field(default_factory=dict)
    disclaimer: str = (
        "【最高誠信原則說明】本報告所有數值均為 2D DTL 單相機平面幾何量測，"
        "已由畫面長寬比等比例校正（Isotropic Aspect Ratio Correction）並由受測者軀幹長度正規化；"
        "非 3D 空間絕對座標，不推測未量測之球速、距離或桿面角。長寬比校正僅消除影像像素縮放失真，"
        "不消除相機放置高度、透視視角或鏡頭畸變差異。"
    )
    truthfulness_notice: str = (
        "【最高誠信原則說明】本報告所有數值均為 2D DTL 單相機平面幾何量測，"
        "已由畫面長寬比等比例校正（Isotropic Aspect Ratio Correction）並由受測者軀幹長度正規化；"
        "非 3D 空間絕對座標，不推測未量測之球速、距離或桿面角。長寬比校正僅消除影像像素縮放失真，"
        "不消除相機放置高度、透視視角或鏡頭畸變差異。"
    )
    is_offline_mode: bool = True
