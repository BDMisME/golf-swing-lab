"""離線實拍復盤：保存量測、品質閘門及開發標註對齊，不宣稱獨立準確率。"""

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
import time
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from packages.analysis.coach import RuleBasedCoachProvider, coaching_eligible
from packages.analysis.detection.scanner import CoarseToFineDetector
from packages.analysis.pose.extractor import MODEL_PATH
from packages.analysis.probe import probe_video_file
from packages.analysis.scoring.engine import compute_swing_score
from packages.analysis.tempo import TempoSample, candidate_tempo_ratios


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def development_alignment(source_sha: str, detections: list[dict], annotation: dict | None) -> dict:
    if not annotation or annotation.get("video_sha256") != source_sha:
        return {"status": "NOT_VALIDATED", "reason": "沒有符合原片雜湊的標註"}
    if annotation.get("dataset_role") != "development_set":
        raise ValueError("本工具僅比較開發集；獨立盲測請使用既有 Golden Set 驗收流程。")
    truth = annotation["swings"]
    predictions = [d for d in detections if d["label"] == "valid_swing"]
    pairs = sorted(
        (abs(pred["events"]["impact_estimated"] - gt["impact_ms"]), pi, gi)
        for pi, pred in enumerate(predictions) for gi, gt in enumerate(truth)
        if "impact_estimated" in pred["events"]
    )
    used_pred, used_truth, matches = set(), set(), []
    for distance, pi, gi in pairs:
        if distance > 1500 or pi in used_pred or gi in used_truth:
            continue
        used_pred.add(pi)
        used_truth.add(gi)
        pred, gt = predictions[pi], truth[gi]
        matches.append({
            "annotation_sequence_no": gt["sequence_no"], "candidate_sequence_no": pred["sequence_no"],
            "top_abs_error_ms": abs(pred["events"]["top"] - gt["top_ms"]),
            "impact_abs_error_ms": distance,
        })
    return {
        "status": "DEVELOPMENT_ALIGNMENT_ONLY", "independent_accuracy_status": "NOT_VALIDATED",
        "annotation_dataset_id": annotation["dataset_id"], "match_tolerance_ms": 1500,
        "annotated_count": len(truth), "matched_valid_count": len(matches),
        "unmatched_valid_count": len(predictions) - len(used_pred),
        "unmatched_annotation_count": len(truth) - len(used_truth),
        "top_mae_ms": round(mean(m["top_abs_error_ms"] for m in matches), 1) if matches else None,
        "impact_mae_ms": round(mean(m["impact_abs_error_ms"] for m in matches), 1) if matches else None,
        "top_median_abs_error_ms": median(m["top_abs_error_ms"] for m in matches) if matches else None,
        "impact_median_abs_error_ms": median(m["impact_abs_error_ms"] for m in matches) if matches else None,
        "matches": sorted(matches, key=lambda match: match["annotation_sequence_no"]),
    }


def evaluate_video(path: Path, annotation: dict | None) -> dict:
    meta = probe_video_file(path)
    source_sha = sha256(path)
    started = time.monotonic()
    candidates, quality = CoarseToFineDetector().analyze_video(path, meta.duration_ms)
    tempo_sample = TempoSample.from_ratios(candidate_tempo_ratios(candidates))
    evidence, detections = [], []
    for candidate in candidates:
        score = compute_swing_score(candidate.metrics, candidate.quality_metadata, label=candidate.label, tempo_sample=tempo_sample)
        item = {
            "id": f"sample-{candidate.sequence_no}", "sequence_no": candidate.sequence_no,
            "label": candidate.label, "review_status": candidate.review_status,
            "quality_metadata": candidate.quality_metadata, "review_flags": candidate.review_flags,
            "subscores": score.subscores, "overall_nullable": score.overall_nullable,
            "score_version": score.score_version, "events": [event.to_dict() for event in candidate.events],
        }
        evidence.append(item)
        detections.append({
            "sequence_no": candidate.sequence_no, "start_ms": candidate.start_ms, "end_ms": candidate.end_ms,
            "label": candidate.label, "ball_strike_status": candidate.ball_strike_status,
            "review_status": candidate.review_status, "review_flags": candidate.review_flags,
            "pose_confidence": candidate.confidence, "coaching_eligible": coaching_eligible(item),
            "pose_sources": candidate.quality_metadata.get("pose_sources"),
            "unreliable_for_ranking": candidate.quality_metadata.get("unreliable_for_ranking"),
            "events": {event.event_name: event.time_ms for event in candidate.events},
            "event_evidence": item["events"], "metrics": candidate.metrics, "score": asdict(score),
        })
    coach = asyncio.run(RuleBasedCoachProvider().generate_feedback({}, evidence))
    return {
        "source": path.name, "sha256": source_sha, "duration_ms": meta.duration_ms,
        "fps": meta.fps, "codec": meta.codec, "width": meta.width, "height": meta.height,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "labels": dict(Counter(candidate.label for candidate in candidates)),
        "coaching_eligible_count": sum(coaching_eligible(item) for item in evidence),
        "scored_count": sum(item["overall_nullable"] is not None for item in evidence),
        "quality": quality, "detections": detections, "coach": coach.model_dump(),
        "development_alignment": development_alignment(source_sha, detections, annotation),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", type=Path, action="append", required=True)
    parser.add_argument("--development-annotations", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    annotation = json.loads(args.development_annotations.read_text()) if args.development_annotations else None
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip())
    report = {
        "generated_at_utc": datetime.now(UTC).isoformat(), "base_revision": revision, "working_tree_dirty": dirty,
        "scope": "實拍程式執行與開發標註對齊；不等於獨立盲測或教學成效驗證。",
        "independent_accuracy_status": "NOT_VALIDATED", "coaching_outcome_status": "NOT_VALIDATED",
        "pose_model_sha256": sha256(MODEL_PATH) if MODEL_PATH.exists() else None,
        "llm_provider": "none", "videos": [],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    for path in args.video:
        result = evaluate_video(path, annotation)
        report["videos"].append(result)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{path.name}：{result['labels']}，耗時 {result['elapsed_seconds']} 秒", flush=True)


if __name__ == "__main__":
    main()
