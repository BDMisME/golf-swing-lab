import hashlib
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from packages.analysis.tempo import TempoSample, measured_tempo

DEFAULT_WEIGHTS: dict[str, float] = {
    "spine_tilt_stability": 25.0,
    "head_stability": 15.0,
    "path_repeatability": 20.0,
    "tempo_consistency": 20.0,
    "finish_balance": 20.0,
}


def _clip(val: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, val))


@dataclass
class ScoreComputeResult:
    score_version: str
    overall_nullable: float | None
    ig_visual_score: float | None
    partial_score: bool
    coverage: float
    confidence: float
    subscores: dict[str, Any]
    explanation: str


def compute_swing_score(
    metrics: list[dict[str, Any]],
    quality_metadata: dict[str, Any] | None = None,
    weights: dict[str, float] | None = None,
    score_version: str = "score-v2.3",
    min_confidence: float = 0.50,
    min_coverage_gate: float = 0.70,
    label: str = "valid_swing",
    tempo_sample: TempoSample | None = None,
) -> ScoreComputeResult:
    """
    計算可解釋、確定性 (deterministic) 之內部 2D DTL 動作指標分數 (score-v2.3)。
    嚴格遵循最高誠信原則：
    1. 動作分類硬門檻 (Classification Gate)：非 valid_swing (如走路、空揮、放球) 嚴禁給分 (overall_nullable=None)。
    2. 使用可追溯的內部參考曲線；與參考值的偏差不等於身體成因或觸球品質。
    3. 不虛構球速、飛行距離或 3D 角度。
    """
    active_weights = dict(DEFAULT_WEIGHTS)
    if weights:
        for k, v in weights.items():
            if k in active_weights and v >= 0:
                active_weights[k] = float(v)

    total_weight = sum(active_weights.values()) or 100.0
    if weights:
        proportions = [round(active_weights[key] / total_weight, 8) for key in DEFAULT_WEIGHTS]
        if proportions != [value / 100 for value in DEFAULT_WEIGHTS.values()]:
            fingerprint = hashlib.sha256(str(proportions).encode()).hexdigest()[:8]
            score_version = f"{score_version}-{fingerprint}"
    q_meta = quality_metadata or {}

    # 1. 動作分類硬門檻：走路、空揮、放球或未分類動作絕對不可給予揮桿動作評分
    effective_label = label if label != "valid_swing" else q_meta.get("label", "valid_swing")
    if effective_label != "valid_swing":
        return ScoreComputeResult(
            score_version=score_version,
            overall_nullable=None,
            ig_visual_score=None,
            partial_score=False,
            coverage=0.0,
            confidence=0.0,
            subscores={
                k: {
                    "label": k,
                    "score": None,
                    "weight": active_weights.get(k, 20.0),
                    "raw_value": None,
                    "unit": "",
                    "confidence": 0.0,
                    "formula": "N/A (非正式擊球)",
                    "how_calculated": f"動作檢測為非正式揮桿（{effective_label}，例如走路/空揮試擺/放球調整），依誠信原則不予動作評分。",
                }
                for k in active_weights
            },
            explanation=f"非正式有效揮桿動作（檢測為 {effective_label}，如走路、撿球或空揮試擺），不予進行揮桿動作技術評分。",
        )

    m_map: dict[str, dict[str, Any]] = {
        m["metric_key"]: m for m in metrics
        if isinstance(m.get("value"), (int, float)) and not isinstance(m["value"], bool) and math.isfinite(m["value"])
        and isinstance(m.get("confidence"), (int, float)) and 0 <= m["confidence"] <= 1
    }
    subscores: dict[str, Any] = {}

    # 1. 軀幹前傾穩定 (spine_tilt_stability, 25%)
    m_spine = m_map.get("spine_tilt_delta_deg")
    if (
        m_spine
        and m_spine.get("value") is not None
        and float(m_spine.get("confidence", 0.0)) >= min_confidence
    ):
        delta_deg = float(m_spine["value"])
        c_spine = float(m_spine["confidence"])
        if delta_deg <= 2.0:
            s_spine = 100.0
        else:
            s_spine = _clip(100.0 - ((delta_deg - 2.0) / 10.0) * 85.0, 15.0, 100.0)
        subscores["spine_tilt_stability"] = {
            "label": "軀幹前傾穩定",
            "score": round(s_spine, 1),
            "weight": active_weights["spine_tilt_stability"],
            "raw_value": round(delta_deg, 2),
            "unit": "deg_2d",
            "confidence": round(c_spine, 3),
            "formula": "clip(100 - max(0, delta_deg - 2.0) / 10.0 * 85, 15, 100)",
            "how_calculated": (
                f"比較準備姿勢 (Address) 與疑似擊球瞬間之 2D 軀幹前傾角度差 Δ={delta_deg:.2f}°；"
                "Δ ≤ 2.0° 得 100 分，超過則隨起身/下沉幅度線性扣分。"
            ),
        }
    else:
        subscores["spine_tilt_stability"] = {
            "label": "軀幹前傾穩定",
            "score": None,
            "weight": active_weights["spine_tilt_stability"],
            "raw_value": None,
            "unit": "deg_2d",
            "confidence": 0.0,
            "formula": "N/A (關鍵點可見度不足)",
            "how_calculated": "肩部或髖部 2D 關鍵點於準備或擊球階段受遮擋或低光影響，不予計分。",
        }

    # 2. 頭部相對位移 (head_stability, 15%)
    m_head = m_map.get("head_displacement_ratio")
    if (
        m_head
        and m_head.get("value") is not None
        and float(m_head.get("confidence", 0.0)) >= min_confidence
    ):
        disp = float(m_head["value"])
        c_head = float(m_head["confidence"])
        if disp <= 0.05:
            s_head = 100.0
        else:
            s_head = _clip(100.0 - ((disp - 0.05) / 0.18) * 85.0, 15.0, 100.0)
        subscores["head_stability"] = {
            "label": "頭部相對位移",
            "score": round(s_head, 1),
            "weight": active_weights["head_stability"],
            "raw_value": round(disp, 4),
            "unit": "torso_ratio",
            "confidence": round(c_head, 3),
            "formula": "clip(100 - max(0, ratio - 0.05) / 0.18 * 85, 15, 100)",
            "how_calculated": (
                f"計算準備至擊球期間頭部相對於軀幹長度之最大 2D 位移比 r={disp:.3f}；"
                "r ≤ 0.05 得 100 分；超過此內部參考值依公式扣分。此投影量無法單獨判斷動作成因。"
            ),
        }
    else:
        subscores["head_stability"] = {
            "label": "頭部相對位移",
            "score": None,
            "weight": active_weights["head_stability"],
            "raw_value": None,
            "unit": "torso_ratio",
            "confidence": 0.0,
            "formula": "N/A (關鍵點可見度不足)",
            "how_calculated": "頭部或軀幹基準長度可見度不足，不予計分。",
        }

    # 3. 手部路徑與重複性 (path_repeatability, 20%)
    # 明確分開：單球上下桿路徑間隙 (single_swing_plane_gap_ratio) 與多球重複性 (session_path_repeatability)
    m_plane = m_map.get("single_swing_plane_gap_ratio") or m_map.get("hand_path_deviation_ratio")
    m_repeat = m_map.get("session_path_repeatability")

    has_plane = (
        m_plane
        and m_plane.get("value") is not None
        and float(m_plane.get("confidence", 0.0)) >= min_confidence
    )
    has_repeat = (
        m_repeat
        and m_repeat.get("value") is not None
        and float(m_repeat.get("confidence", 0.0)) >= min_confidence
    )

    if has_plane and has_repeat:
        dev_plane = float(m_plane["value"])  # type: ignore
        conf_plane = float(m_plane["confidence"])  # type: ignore
        dev_repeat = float(m_repeat["value"])  # type: ignore
        conf_repeat = float(m_repeat["confidence"])  # type: ignore
        s_plane = 100.0 if dev_plane <= 0.05 else _clip(100.0 - ((dev_plane - 0.05) / 0.18) * 80.0, 20.0, 100.0)
        s_repeat = 100.0 if dev_repeat <= 0.04 else _clip(100.0 - ((dev_repeat - 0.04) / 0.15) * 75.0, 25.0, 100.0)
        final_s_path = round(s_plane * 0.60 + s_repeat * 0.40, 1)
        final_conf = round(conf_plane * 0.60 + conf_repeat * 0.40, 3)
        how_calc = (
            f"融合單球上下桿手部平面差距 d={dev_plane:.3f}（佔 60%）與同場多球重複性偏差 r={dev_repeat:.3f}（佔 40%）；"
            "僅衡量手部 2D 投影軌跡，不代表真實桿頭路徑。"
        )
        raw_repr = round(dev_plane, 4)
    elif has_plane:
        dev_plane = float(m_plane["value"])  # type: ignore
        conf_plane = float(m_plane["confidence"])  # type: ignore
        s_plane = 100.0 if dev_plane <= 0.05 else _clip(100.0 - ((dev_plane - 0.05) / 0.18) * 80.0, 20.0, 100.0)
        final_s_path = round(s_plane, 1)
        final_conf = round(conf_plane, 3)
        how_calc = (
            f"評估單球上下桿手腕 2D 平面間隙 gap={dev_plane:.3f}；"
            "gap ≤ 0.05 得 100 分（單球路徑穩定度，未結合多球重複性）。"
        )
        raw_repr = round(dev_plane, 4)
        dev_repeat = None
    elif has_repeat:
        dev_repeat = float(m_repeat["value"])  # type: ignore
        conf_repeat = float(m_repeat["confidence"])  # type: ignore
        s_repeat = 100.0 if dev_repeat <= 0.04 else _clip(100.0 - ((dev_repeat - 0.04) / 0.15) * 75.0, 25.0, 100.0)
        final_s_path = round(s_repeat, 1)
        final_conf = round(conf_repeat, 3)
        how_calc = f"評估同場多球手部中位數路徑重複性偏差 r={dev_repeat:.3f}（缺乏單球平面數據）。"
        raw_repr = round(dev_repeat, 4)
        dev_plane = None
    else:
        final_s_path = None
        final_conf = 0.0
        how_calc = "上下桿手腕關鍵點可見度不足，不予計分。"
        raw_repr = None
        dev_plane = None
        dev_repeat = None

    if final_s_path is not None:
        subscores["path_repeatability"] = {
            "label": "手部路徑間隙與重複性",
            "score": final_s_path,
            "weight": active_weights["path_repeatability"],
            "raw_value": raw_repr,
            "unit": "ratio",
            "confidence": final_conf,
            "formula": "clip(100 - max(0, dev - 0.05) / 0.18 * 80, 20, 100)",
            "how_calculated": how_calc,
            "details": {
                "single_swing_plane_gap": dev_plane,
                "session_repeatability": dev_repeat,
            },
        }
    else:
        subscores["path_repeatability"] = {
            "label": "手部路徑間隙與重複性",
            "score": None,
            "weight": active_weights["path_repeatability"],
            "raw_value": None,
            "unit": "ratio",
            "confidence": 0.0,
            "formula": "N/A (關鍵點可見度不足)",
            "how_calculated": "上下桿手腕關鍵點可見度不足，不予計分。",
        }

    # 4. 上下桿節奏一致性 (tempo_consistency, 20%)
    m_tempo = m_map.get("backswing_downswing_ratio")
    ratio = measured_tempo(m_tempo["value"], m_tempo["confidence"]) if m_tempo else None
    if ratio is not None and m_tempo and m_tempo["confidence"] >= min_confidence and tempo_sample and tempo_sample.median is not None:
        c_tempo = float(m_tempo["confidence"])
        err = abs(ratio - tempo_sample.median)
        if err <= 0.25:
            s_tempo = 100.0
        else:
            s_tempo = _clip(100.0 - ((err - 0.25) / 1.35) * 85.0, 15.0, 100.0)
        subscores["tempo_consistency"] = {
            "label": "上下桿節奏一致性",
            "score": round(s_tempo, 1),
            "weight": active_weights["tempo_consistency"],
            "raw_value": round(ratio, 2),
            "unit": "ratio",
            "confidence": round(c_tempo, 3),
            "baseline_ratio": tempo_sample.median,
            "baseline_count": tempo_sample.count,
            "formula": "clip(100 - max(0, |ratio - baseline_ratio| - 0.25) / 1.35 * 85, 15, 100)",
            "how_calculated": (
                f"依上桿時間與下桿時間比值 ratio={ratio:.2f}:1 與本人同球桿 {tempo_sample.count} 球中位數 {tempo_sample.median:.2f}:1 的差距計算。"
                "差距 ≤ 0.25 得 100 分；請配合原片觀察節奏變化。"
            ),
        }
    else:
        subscores["tempo_consistency"] = {
            "label": "上下桿節奏一致性",
            "score": None,
            "weight": active_weights["tempo_consistency"],
            "raw_value": ratio,
            "unit": "ratio",
            "confidence": m_tempo["confidence"] if ratio is not None and m_tempo else 0.0,
            "formula": "需要可靠的本球時間比與至少三球個人樣本",
            "how_calculated": "請確認換向與推估擊球時間，並累積至少三球同球桿的可靠時間比。",
        }

    # 5. 收桿姿勢穩定 (finish_balance, 20%)
    m_hold = m_map.get("finish_hold_ms")
    m_sway = m_map.get("finish_sway_ratio")
    if (
        m_hold
        and m_sway
        and m_hold.get("value") is not None
        and m_sway.get("value") is not None
        and min(float(m_hold.get("confidence", 0.0)), float(m_sway.get("confidence", 0.0))) >= min_confidence
    ):
        hold_ms = float(m_hold["value"])
        sway = float(m_sway["value"])
        c_fin = min(float(m_hold["confidence"]), float(m_sway["confidence"]))
        hold_score = _clip((hold_ms / 1100.0) * 100.0, 20.0, 100.0)
        sway_penalty = 0.0 if sway <= 0.04 else min(55.0, ((sway - 0.04) / 0.14) * 55.0)
        s_fin = _clip(hold_score - sway_penalty, 15.0, 100.0)
        subscores["finish_balance"] = {
            "label": "收桿姿勢穩定",
            "score": round(s_fin, 1),
            "weight": active_weights["finish_balance"],
            "raw_value": round(sway, 4),
            "hold_ms": round(hold_ms, 0),
            "unit": "sway_ratio",
            "confidence": round(c_fin, 3),
            "formula": "clip(min(100, hold_ms/1100*100) - max(0, sway-0.04)/0.14*55, 15, 100)",
            "how_calculated": (
                f"收桿停留時間 {hold_ms:.0f}ms、下半身 2D 晃動比 {sway:.3f}；"
                "隨揮後連續可見停留超過 1100ms 且晃動 ≤ 0.04 得滿分。"
            ),
        }
    else:
        subscores["finish_balance"] = {
            "label": "收桿姿勢穩定",
            "score": None,
            "weight": active_weights["finish_balance"],
            "raw_value": None,
            "unit": "sway_ratio",
            "confidence": 0.0,
            "formula": "N/A (收桿關鍵點可見度不足)",
            "how_calculated": "收桿階段身體出鏡或關鍵點信心不足，不予計分。",
        }

    # 計算有效覆蓋率與總分
    valid_items = [item for item in subscores.values() if item["score"] is not None]
    valid_weight_sum = sum(float(item["weight"]) for item in valid_items)
    coverage = round(valid_weight_sum / total_weight, 4)

    if not valid_items:
        overall_conf = 0.0
    else:
        overall_conf = round(
            sum(float(item["confidence"]) * float(item["weight"]) for item in valid_items)
            / max(1e-6, valid_weight_sum),
            3,
        )

    partial_score = coverage < 0.999
    if q_meta.get("unreliable_for_ranking") or q_meta.get("is_ambiguous"):
        overall_nullable = None
        explanation = "事件時序或影像品質待確認，暫不彙總動作分數。請先復查候選球與關鍵影格。"
    elif coverage < min_coverage_gate:
        overall_nullable = None
        explanation = (
            f"無法可靠評分：目前有效動作分項權重覆蓋率為 {coverage * 100:.0f}%（低於 70% 安全門檻）。"
            "請確認拍攝光線充足、全身完整入鏡且無遮擋。"
        )
    else:
        weighted_sum = sum(float(item["score"]) * float(item["weight"]) for item in valid_items)
        raw_overall = weighted_sum / valid_weight_sum
        
        # 動態幅度與能量合理性閘門：若無實質揮桿幅度，總分上限封頂
        stroke_amp = q_meta.get("stroke_amplitude")
        if stroke_amp is not None and float(stroke_amp) < 0.08:
            raw_overall = min(raw_overall, 55.0)
            
        overall_nullable = round(raw_overall, 1)
        if partial_score:
            explanation = (
                f"內部動作檢核總分 {overall_nullable} 分（部分評分，有效覆蓋率 {coverage * 100:.0f}%，"
                f"演算法版本 {score_version}）。此分數僅反映 2D 後方視角動作穩定度，不代表實際擊球距離或球路。"
            )
        else:
            explanation = (
                f"內部動作檢核總分 {overall_nullable} 分（完整覆蓋率 100%，演算法版本 {score_version}）。"
                "此分數僅反映 2D 後方視角動作穩定度，不代表實際擊球距離或球路。"
            )

    # 計算獨立之 IG 視覺呈現分數 (ig_visual_score)
    # 畫面完整 (真實入鏡檢核) 30% + 平穩收桿 25% + 節奏觀感 20% + 清晰度 15% + 起迄剪輯完整性 (真實時間碼邊界) 10%
    ig_visual_score: float | None = None

    # 1. 畫面完整度 (framing, 30%): 真實檢查是否頭腳出鏡或邊界遮擋
    oof_flags = q_meta.get("out_of_frame_flags") or []
    oof_penalty = len(oof_flags) * 20.0
    vis_ratio = q_meta.get("body_visibility_ratio")
    if vis_ratio is not None:
        base_framing = float(vis_ratio) * 100.0
        framing_score: float | None = _clip(base_framing - oof_penalty, 20.0, 100.0)
    else:
        framing_score = None

    # 2. 收桿平衡 (finish, 25%) 與 3. 節奏觀感 (tempo, 20%)
    fin_score = subscores["finish_balance"]["score"]
    tempo_score = subscores["tempo_consistency"]["score"]

    # 4. 畫質清晰度與相機晃動 (clarity, 15%)
    if q_meta.get("mean_sharpness") is not None:
        sharpness = float(q_meta["mean_sharpness"])
        cam_motion = float(q_meta.get("max_camera_motion", 0.0))
        clarity_score: float | None = _clip(min(100.0, 60.0 + sharpness * 0.4) - cam_motion * 250.0, 30.0, 100.0)
    else:
        clarity_score = None

    # 5. 起迄剪輯完整性 (clip_margin, 10%): 真實檢查準備動作前與收桿後的緩衝時間 (ms)
    pre_m_raw = q_meta.get("clip_pre_margin_ms") or (m_map.get("pre_margin_ms", {}).get("value"))
    post_m_raw = q_meta.get("clip_post_margin_ms") or (m_map.get("post_margin_ms", {}).get("value"))
    pre_m: float | None = None
    post_m: float | None = None
    margin_score: float | None = None
    if pre_m_raw is not None and post_m_raw is not None:
        p_pre = float(pre_m_raw)
        p_post = float(post_m_raw)
        pre_m = p_pre
        post_m = p_post
        min_margin = min(p_pre, p_post)
        if min_margin >= 300.0:
            margin_score = 100.0
        elif min_margin <= 50.0:
            margin_score = 30.0
        else:
            margin_score = _clip(30.0 + ((min_margin - 50.0) / 250.0) * 70.0, 30.0, 100.0)

    ig_components: list[tuple[str, float | None, float]] = [
        ("framing_30", framing_score, 0.30),
        ("finish_25", fin_score, 0.25),
        ("tempo_20", tempo_score, 0.20),
        ("clarity_15", clarity_score, 0.15),
        ("clip_margin_10", margin_score, 0.10),
    ]

    valid_ig_weight = sum(w for _, s, w in ig_components if s is not None)
    if valid_ig_weight >= 0.70:
        ig_weighted_sum = sum(float(s) * w for _, s, w in ig_components if s is not None)
        ig_visual_score = round(ig_weighted_sum / valid_ig_weight, 1)

    subscores["ig_visual_breakdown"] = {
        "framing_30": round(framing_score, 1) if framing_score is not None else None,
        "finish_25": round(fin_score, 1) if fin_score is not None else None,
        "tempo_20": round(tempo_score, 1) if tempo_score is not None else None,
        "clarity_15": round(clarity_score, 1) if clarity_score is not None else None,
        "clip_margin_10": round(margin_score, 1) if margin_score is not None else None,
        "valid_weight_coverage": round(valid_ig_weight, 2),
        "details": {
            "out_of_frame_flags": oof_flags,
            "pre_margin_ms": round(pre_m, 1) if pre_m is not None else None,
            "post_margin_ms": round(post_m, 1) if post_m is not None else None,
        },
        "note": "IG 精選分數僅評估畫面完整度、收桿平穩、真實剪輯緩衝與視覺流暢度，不代表實際擊球距離或球速。",
    }

    return ScoreComputeResult(
        score_version=score_version,
        overall_nullable=overall_nullable,
        ig_visual_score=ig_visual_score,
        partial_score=partial_score,
        coverage=coverage,
        confidence=overall_conf,
        subscores=subscores,
        explanation=explanation,
    )


def rank_session_swings(
    swing_items: list[dict[str, Any]],
    favorites: list[dict[str, Any]] | None = None,
    top_k: int = 5,
) -> dict[str, list[dict[str, Any]]]:
    """
    對同場有效揮桿進行四大類別獨立排序：
    - posture (姿勢最佳：依 overall_nullable，次要依 spine_tilt_stability)
    - tempo (節奏最佳：依 tempo_consistency 分數)
    - finish (收桿最佳：依 finish_balance 分數)
    - ig (IG 視覺呈現最佳：依 ig_visual_score)
    支援使用者手動排除 (category='excluded') 與手動置頂/指定排名 (rank_override)。
    嚴格過濾：各分類排行榜僅納入具有真實分項數據之球，禁止使用替代分數冒充。
    """
    favs = favorites or []
    excluded_ids = {f["segment_id"] for f in favs if f.get("category") == "excluded"}

    base_eligible = [
        s
        for s in swing_items
        if s.get("id") not in excluded_ids
        and s.get("label") == "valid_swing"
        and s.get("review_status") != "rejected"
    ]

    def get_posture_composite_score(s: dict[str, Any]) -> float | None:
        subs = s.get("subscores") or {}
        spine = (subs.get("spine_tilt_stability") or {}).get("score")
        head = (subs.get("head_stability") or {}).get("score")
        if spine is not None and head is not None:
            return round(float(spine) * 0.60 + float(head) * 0.40, 1)
        elif spine is not None:
            return round(float(spine), 1)
        elif head is not None:
            return round(float(head), 1)
        return None

    def _posture_reason(s: dict[str, Any], score: float | None) -> str:
        subs = s.get("subscores") or {}
        spine = subs.get("spine_tilt_stability") or {}
        head = subs.get("head_stability") or {}
        delta_spine = spine.get("raw_value")
        disp_head = head.get("raw_value")
        parts = []
        if delta_spine is not None:
            parts.append(f"軀幹前傾穩定 Δ={delta_spine:.1f}°")
        if disp_head is not None:
            parts.append(f"頭部位移 r={disp_head:.3f}")
        desc = "、".join(parts) if parts else "軀幹與身體姿態動作評定"
        return f"{desc}，姿勢得分 {score if score is not None else 'N/A'} 分"

    def _tempo_reason(s: dict[str, Any], score: float | None) -> str:
        tempo = ((s.get("subscores") or {}).get("tempo_consistency") or {})
        ratio = tempo.get("raw_value")
        is_subpar = score is not None and score < 50.0
        prefix = "（本場相對最佳）" if is_subpar else ""
        if ratio is not None:
            return f"{prefix}上下桿時間比 {ratio:.2f}:1，節奏得分 {score if score is not None else 'N/A'} 分"
        return f"{prefix}揮桿節奏得分 {score if score is not None else 'N/A'} 分"

    def _finish_reason(s: dict[str, Any], score: float | None) -> str:
        fin = ((s.get("subscores") or {}).get("finish_balance") or {})
        hold = fin.get("hold_ms")
        sway = fin.get("raw_value")
        if hold is not None and sway is not None:
            return f"收桿停頓 {hold:.0f}ms、晃動比 {sway:.3f}，收桿得分 {score or 'N/A'} 分"
        return f"收桿姿勢得分 {score or 'N/A'} 分"

    def _ig_reason(s: dict[str, Any], score: float | None) -> str:
        bd = ((s.get("subscores") or {}).get("ig_visual_breakdown") or {})
        frm = bd.get("framing_30")
        if frm is not None:
            return f"畫面完整度 {frm} 分、收桿平穩，IG 吸睛分 {score or 'N/A'} 分"
        return f"IG 社群短影音推薦分 {score or 'N/A'} 分"

    def _build_category_rank(
        cat_name: str,
        score_getter: Any,
        reason_builder: Any,
    ) -> list[dict[str, Any]]:
        manual_overrides = {
            f["segment_id"]: (f.get("rank_override") or 1)
            for f in favs
            if f.get("category") == cat_name
        }

        def _is_unreliable_for_category(item: dict[str, Any], cat: str) -> bool:
            """P0-5: 檢驗該球在指定推薦類別中是否具有不可靠爭議。"""
            r_flags = set(item.get("review_flags") or [])
            q_meta = item.get("quality_metadata") or {}
            is_ambiguous = bool(
                item.get("unreliable_for_ranking")
                or q_meta.get("unreliable_for_ranking")
                or q_meta.get("is_ambiguous")
                or "candidate_ambiguous" in r_flags
                or "timing_anomaly" in r_flags
                or item.get("review_status") == "needs_review"
            )
            # 自動精選皆需可靠片段；明確人工置頂另有上層分支處理。
            if is_ambiguous:
                return True
            return False

        # 嚴格過濾：該球在此分類必須具有真實有效分數 (not None)，且不可具有多候選/時序爭議 (除非手動置頂)
        cat_candidates = [
            s
            for s in base_eligible
            if (
                str(s.get("id")) in manual_overrides
                or (score_getter(s) is not None and not _is_unreliable_for_category(s, cat_name))
            )
        ]

        def sort_key(item: dict[str, Any]) -> tuple[int, int, float, float, int]:
            seg_id = str(item["id"])
            is_manual = 0 if seg_id in manual_overrides else 1
            manual_rank = int(manual_overrides.get(seg_id, 999))
            primary_score = float(score_getter(item) or 0.0)
            conf = float(item.get("confidence") or 0.0)
            # tie-breaker: sequence_no 越小越優先
            seq = int(item.get("sequence_no") or 9999)
            return (is_manual, manual_rank, -primary_score, -conf, seq)

        ranked = sorted(cat_candidates, key=sort_key)
        output: list[dict[str, Any]] = []
        for idx, it in enumerate(ranked[:top_k], start=1):
            score_val = score_getter(it)
            output.append(
                {
                    "rank": idx,
                    "segment_id": it["id"],
                    "sequence_no": it.get("sequence_no"),
                    "start_ms": it.get("start_ms"),
                    "end_ms": it.get("end_ms"),
                    "category_score": score_val,
                    "overall_score": it.get("overall_score"),
                    "confidence": it.get("confidence"),
                    "reason": reason_builder(it, score_val),
                    "manual_pinned": str(it["id"]) in manual_overrides,
                }
            )
        return output

    return {
        "posture": _build_category_rank(
            "posture",
            get_posture_composite_score,
            _posture_reason,
        ),
        "tempo": _build_category_rank(
            "tempo",
            lambda x: ((x.get("subscores") or {}).get("tempo_consistency") or {}).get("score"),
            _tempo_reason,
        ),
        "finish": _build_category_rank(
            "finish",
            lambda x: ((x.get("subscores") or {}).get("finish_balance") or {}).get("score"),
            _finish_reason,
        ),
        "ig": _build_category_rank(
            "ig",
            lambda x: x.get("ig_visual_score"),
            _ig_reason,
        ),
    }


def compute_session_wrist_repeatability(
    wrist_trajectories: dict[str, list[dict[str, Any]]],
    num_sample_points: int = 20,
) -> dict[str, dict[str, Any]]:
    """
    計算同場次多球手腕軌跡重複性 (session_path_repeatability) - score-v2.1:
    1. 針對每顆球，將 Takeaway/Address 到 Impact 的手腕軌跡 (x, y) 經站姿骨盆中心與軀幹尺度歸一化：
       (x_norm, y_norm) = ((x - hip_x) / torso_len, (y - hip_y) / torso_len)
       消除身材身型與鏡頭距離、站位平移之影響。
    2. 沿時間進度 [0, 1] 等距插值成 num_sample_points 個標準化點。
    3. 若同場具有有效手腕軌跡之球數 >= 2：
       - 計算所有球在各採樣點之中位數基準軌跡 (Baseline Wrist Path)。
       - 計算每球相對於基準軌跡之平均歐氏距離偏差 (以軀幹長度為單位之比率)。
       - 回傳每球偏差值 (ratio) 與信心度。
    4. 若同場有效球數 < 2：
       - 回傳每球偏差值為 None，明確標示「需同場至少 2 球方可計算重複性」。
    """
    valid_curves: dict[str, list[tuple[float, float]]] = {}
    confidences: dict[str, float] = {}
    normalization_meta: dict[str, str] = {}

    for seg_id, points in wrist_trajectories.items():
        usable_pts = [
            p for p in points
            if float(p.get("conf", 1.0)) >= 0.40 and "x" in p and "y" in p
        ]
        if len(usable_pts) < 4:
            continue

        usable_pts = sorted(usable_pts, key=lambda p: float(p.get("time_ms", 0)))
        t_start = float(usable_pts[0].get("time_ms", 0))
        t_end = float(usable_pts[-1].get("time_ms", 1))
        t_span = max(1.0, t_end - t_start)

        # 估算站姿基準骨盆中心 (hip_x, hip_y) 與軀幹長度 (torso_len)
        # 優先取前 30% 時間點（代表 Address/Takeaway 準備姿勢）
        cutoff_ms = t_start + t_span * 0.30
        early_pts = [p for p in usable_pts if float(p.get("time_ms", 0)) <= cutoff_ms]
        ref_pool = early_pts if len(early_pts) >= 2 else usable_pts

        hip_xs = [float(p["hip_x"]) for p in ref_pool if "hip_x" in p and p["hip_x"] is not None]
        hip_ys = [float(p["hip_y"]) for p in ref_pool if "hip_y" in p and p["hip_y"] is not None]
        torso_lens = [
            float(p["torso_len"]) for p in ref_pool
            if "torso_len" in p and p["torso_len"] is not None and float(p["torso_len"]) > 0.05
        ]

        # 若無 early_pts 的資料，退回到全區間
        if not hip_xs:
            hip_xs = [float(p["hip_x"]) for p in usable_pts if "hip_x" in p and p["hip_x"] is not None]
            hip_ys = [float(p["hip_y"]) for p in usable_pts if "hip_y" in p and p["hip_y"] is not None]
        if not torso_lens:
            torso_lens = [
                float(p["torso_len"]) for p in usable_pts
                if "torso_len" in p and p["torso_len"] is not None and float(p["torso_len"]) > 0.05
            ]

        ref_hip_x = float(np.median(hip_xs)) if hip_xs else 0.0
        ref_hip_y = float(np.median(hip_ys)) if hip_ys else 0.0
        ref_torso_len = float(np.median(torso_lens)) if torso_lens else 1.0

        is_normalized = bool(hip_xs and torso_lens)
        normalization_meta[seg_id] = "pelvis_and_torso" if is_normalized else "image_coords"

        # 將手腕座標標準化
        norm_xs = [(float(p["x"]) - ref_hip_x) / ref_torso_len for p in usable_pts]
        norm_ys = [(float(p["y"]) - ref_hip_y) / ref_torso_len for p in usable_pts]
        ts = [(float(p.get("time_ms", 0)) - t_start) / t_span for p in usable_pts]

        target_u = np.linspace(0.0, 1.0, num_sample_points)
        interp_x = np.interp(target_u, ts, norm_xs)
        interp_y = np.interp(target_u, ts, norm_ys)
        curve = list(zip(interp_x, interp_y, strict=False))

        valid_curves[seg_id] = curve
        confidences[seg_id] = float(np.mean([float(p.get("conf", 1.0)) for p in usable_pts]))

    results: dict[str, dict[str, Any]] = {}
    if len(valid_curves) >= 2:
        baseline_pts: list[tuple[float, float]] = []
        for i in range(num_sample_points):
            pts_at_i_x = [curve[i][0] for curve in valid_curves.values()]
            pts_at_i_y = [curve[i][1] for curve in valid_curves.values()]
            med_x = float(np.median(pts_at_i_x))
            med_y = float(np.median(pts_at_i_y))
            baseline_pts.append((med_x, med_y))

        for seg_id, curve in valid_curves.items():
            deviations = [
                math.hypot(curve[i][0] - baseline_pts[i][0], curve[i][1] - baseline_pts[i][1])
                for i in range(num_sample_points)
            ]
            mean_dev = float(np.mean(deviations))
            norm_type = normalization_meta.get(seg_id, "image_coords")
            unit_label = "軀幹長度" if norm_type == "pelvis_and_torso" else "畫面比例"
            results[seg_id] = {
                "deviation": round(mean_dev, 4),
                "confidence": round(confidences.get(seg_id, 0.7), 3),
                "valid_session_swings": len(valid_curves),
                "normalized_by": norm_type,
                "reason": f"與全場 {len(valid_curves)} 球基準軌跡平均偏差為 {mean_dev:.3f} {unit_label}（經骨盆原點與軀幹長度歸一化）",
            }
    else:
        for seg_id in wrist_trajectories.keys():
            results[seg_id] = {
                "deviation": None,
                "confidence": 0.0,
                "valid_session_swings": len(valid_curves),
                "normalized_by": "none",
                "reason": "同場有效手部軌跡少於 2 球，無法計算重複性偏差",
            }

    return results

