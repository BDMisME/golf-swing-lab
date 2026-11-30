"""同一球友、球桿的可觀測上下桿時間比。"""

from dataclasses import dataclass
from math import isfinite
from statistics import median
from typing import TYPE_CHECKING, Any

from packages.analysis.coach import coaching_eligible

if TYPE_CHECKING:
    from packages.analysis.detection.scanner import CandidateSegmentResult


@dataclass(frozen=True)
class TempoSample:
    count: int
    median: float | None
    minimum: float | None
    maximum: float | None

    @classmethod
    def from_ratios(cls, ratios: list[float]) -> "TempoSample":
        if len(ratios) < 3:
            return cls(len(ratios), None, None, None)
        return cls(len(ratios), float(median(ratios)), min(ratios), max(ratios))


def measured_tempo(value: Any, confidence: Any) -> float | None:
    if (
        isinstance(value, (float, int))
        and not isinstance(value, bool)
        and isfinite(value)
        and value > 0
    ):
        if (
            isinstance(confidence, (float, int))
            and not isinstance(confidence, bool)
            and 0.65 <= confidence <= 1
        ):
            return float(value)
    return None


def candidate_tempo_ratios(candidates: list["CandidateSegmentResult"]) -> list[float]:
    ratios: list[float] = []
    for candidate in candidates:
        if not coaching_eligible(
            {
                "label": candidate.label,
                "review_status": candidate.review_status,
                "review_flags": candidate.review_flags,
                "quality_metadata": candidate.quality_metadata,
            }
        ):
            continue
        for metric in candidate.metrics:
            if metric["metric_key"] == "backswing_downswing_ratio":
                ratio = measured_tempo(metric.get("value"), metric.get("confidence"))
                if ratio is not None:
                    ratios.append(ratio)
                break
    return ratios
