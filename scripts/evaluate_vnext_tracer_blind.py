"""用已完成雙人標註的留存片段，彙整 2D 覆蓋率、誤畫率與位置誤差。"""

import argparse
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from statistics import median
from typing import Any


def _p90(values: list[float]) -> float | None:
    return round(sorted(values)[math.ceil(0.9 * len(values)) - 1], 2) if values else None


def evaluate(truth: dict[str, Any], predictions: list[dict[str, Any]], mode: str) -> dict[str, Any]:
    clips = truth["clips"]
    if truth.get("split") != "holdout":
        raise ValueError("僅接受事前凍結的驗收集")
    if len({clip["id"] for clip in clips}) != len(clips):
        raise ValueError("驗收集含重複片段")
    prediction_map = {clip["id"]: clip for clip in predictions}
    if len(prediction_map) != len(predictions) or prediction_map.keys() - {clip["id"] for clip in clips}:
        raise ValueError("預測片段重複或不在驗收集")

    groups: dict[str, list[tuple[bool, bool, float | None]]] = defaultdict(list)
    clip_counts: dict[str, int] = defaultdict(int)
    positive_counts: dict[str, int] = defaultdict(int)
    negative_counts: dict[str, int] = defaultdict(int)
    speedups: dict[str, list[float]] = defaultdict(list)
    allowed = {"detector_observed"} if mode == "automatic" else {"optical_flow_estimated", "manually_annotated"}
    for clip in clips:
        if clip.get("annotation_status") != "adjudicated" or len(set(clip.get("annotator_ids", []))) < 2:
            raise ValueError(f"片段 {clip['id']} 缺少獨立雙人標註")
        if not re.fullmatch(r"[0-9a-f]{64}", clip.get("source_sha256", "")):
            raise ValueError(f"片段 {clip['id']} 缺少有效原片 SHA-256")
        width, height = int(clip["upright_width"]), int(clip["upright_height"])
        if min(width, height) <= 0:
            raise ValueError("原片正立畫面尺寸無效")
        group = f"{clip['target']}:{clip['capture_group']}"
        clip_counts[group] += 1
        prediction = prediction_map.get(clip["id"])
        if prediction and prediction.get("source_sha256") != clip["source_sha256"]:
            raise ValueError(f"片段 {clip['id']} 來源雜湊不符")
        points = prediction.get("points", []) if prediction else []
        observed = {point["source_pts_us"]: point for point in points if point["source_type"] in allowed}
        if len(observed) != sum(point["source_type"] in allowed for point in points):
            raise ValueError("有效預測中含重複 PTS")
        visible_clip = any(frame["visibility"] == "visible" for frame in clip["frames"])
        if visible_clip:
            positive_counts[group] += 1
        elif any(frame["visibility"] == "not_visible" for frame in clip["frames"]):
            negative_counts[group] += 1
        if mode == "assisted" and prediction:
            manual = prediction.get("manual_seconds")
            guided = prediction.get("guided_seconds")
            if isinstance(manual, (int, float)) and isinstance(guided, (int, float)):
                if not (math.isfinite(manual) and math.isfinite(guided) and manual > 0 and guided > 0):
                    raise ValueError("人工與輔助採用耗時必須為正數")
                speedups[group].append(1 - guided / manual)
        usable_truth = {frame["source_pts_us"]: frame for frame in clip["frames"]}
        if len(usable_truth) != len(clip["frames"]):
            raise ValueError("驗收影格含重複 PTS")
        if observed.keys() - usable_truth.keys():
            raise ValueError("待評估的預測含未標註時間點")
        for pts, frame in usable_truth.items():
            if frame["visibility"] not in {"visible", "not_visible", "unassessable"}:
                raise ValueError("未知的可見性標籤")
            if frame["visibility"] == "unassessable":
                continue
            point = observed.get(pts)
            visible = frame["visibility"] == "visible"
            distance = None
            for coordinates in (frame if visible else None, point):
                if coordinates is not None and any(
                    not (isinstance(coordinates[k], (int, float)) and 0 <= coordinates[k] <= 1)
                    for k in ("x_norm", "y_norm")
                ):
                    raise ValueError("標註與預測必須位於正立畫面座標內")
            if visible and point:
                distance = math.hypot(
                    (frame["x_norm"] - point["x_norm"]) * width,
                    (frame["y_norm"] - point["y_norm"]) * height,
                ) * 1080 / min(width, height)
            groups[group].append((visible, point is not None, distance))

    results = {}
    for group in sorted(clip_counts):
        frames = groups[group]
        visible_count = sum(visible for visible, _, _ in frames)
        hidden_count = len(frames) - visible_count
        errors = [error for _, _, error in frames if error is not None]
        results[group] = {
            "clip_count": clip_counts[group],
            "positive_clips": positive_counts[group],
            "negative_clips": negative_counts[group],
            "paired_timing_clips": len(speedups[group]),
            "median_time_reduction": round(median(speedups[group]), 4) if speedups[group] else None,
            "visible_frames": visible_count,
            "negative_frames": hidden_count,
            "coverage": len(errors) / visible_count if visible_count else None,
            "false_mark_rate": sum(not visible and predicted for visible, predicted, _ in frames) / hidden_count if hidden_count else None,
            "error_p50_1080_px": round(median(errors), 2) if errors else None,
            "error_p90_1080_px": _p90(errors),
        }
    return {"mode": mode, "status": "NOT_VALIDATED", "strata": results}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("truth", type=Path)
    parser.add_argument("predictions", type=Path)
    parser.add_argument("--mode", choices=["automatic", "assisted"], default="assisted")
    args = parser.parse_args()
    result = evaluate(json.loads(args.truth.read_text()), json.loads(args.predictions.read_text()), args.mode)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
