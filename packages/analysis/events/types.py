"""揮桿事件與候選假設的資料結構。"""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class DetectedEvent:
    event_name: str
    time_ms: int
    confidence: float
    detection_source: str = "model"
    model_version: str = "pose-v2"
    rationale: str = ""
    uncertainty_ms: int = 33
    detection_sources: list[str] = field(default_factory=list)
    sampling_resolution_ms: int = 33
    event_timing_error_ms: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_name": self.event_name,
            "time_ms": self.time_ms,
            "confidence": round(self.confidence, 3),
            "detection_source": self.detection_source,
            "model_version": self.model_version,
            "rationale": self.rationale,
            "uncertainty_ms": self.uncertainty_ms,
            "detection_sources": self.detection_sources,
            "sampling_resolution_ms": self.sampling_resolution_ms,
            "event_timing_error_ms": self.event_timing_error_ms,
        }


@dataclass
class SwingHypothesis:
    hypothesis_id: str
    top_idx: int
    downswing_idx: int
    impact_idx: int
    addr_idx: int
    takeaway_idx: int
    follow_idx: int
    finish_idx: int
    top_ms: int
    impact_ms: int
    addr_ms: int
    downswing_ms: int
    backswing_ms: int
    stroke_amplitude: float
    downswing_speed_peak: float
    decel_at_impact: float
    follow_amplitude: float
    finish_hold_ms: int
    readdress_calm_ratio: float
    audio_transient_ms: int | None
    audio_diff_ms: float | None
    audio_score: float
    ball_strike_applied: bool
    kinematic_score: float
    follow_through_score: float
    total_score: float
    supporting_evidence: list[str] = field(default_factory=list)
    opposing_evidence: list[str] = field(default_factory=list)
    is_ambiguous: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "top_ms": self.top_ms,
            "impact_ms": self.impact_ms,
            "addr_ms": self.addr_ms,
            "downswing_ms": self.downswing_ms,
            "backswing_ms": self.backswing_ms,
            "stroke_amplitude": round(self.stroke_amplitude, 4),
            "downswing_speed_peak": round(self.downswing_speed_peak, 6),
            "decel_at_impact": round(self.decel_at_impact, 6),
            "follow_amplitude": round(self.follow_amplitude, 4),
            "finish_hold_ms": self.finish_hold_ms,
            "readdress_calm_ratio": round(self.readdress_calm_ratio, 4),
            "audio_transient_ms": self.audio_transient_ms,
            "audio_diff_ms": round(self.audio_diff_ms, 1) if self.audio_diff_ms is not None else None,
            "total_score": round(self.total_score, 2),
            "supporting_evidence": self.supporting_evidence,
            "opposing_evidence": self.opposing_evidence,
            "is_ambiguous": self.is_ambiguous,
        }
