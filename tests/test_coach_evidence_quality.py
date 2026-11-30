"""鎖定教學回饋、實測幾何及測試影格與正式模型的邊界。"""

from copy import deepcopy
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from packages.analysis.coach import (
    RuleBasedCoachProvider, compute_swing_action_differences, generate_deep_vision_insight,
)
from packages.analysis.events.observable_metrics import compute_observable_metrics
from packages.analysis.events.types import DetectedEvent
from packages.analysis.detection.scanner import CoarseToFineDetector
from packages.analysis.pose.extractor import FramePoseResult, Landmark2D, PoseExtractor
from packages.analysis.scoring.engine import compute_swing_score


def swing(score=95.0, raw=0.06):
    return {
        "id": "s1", "sequence_no": 1, "label": "valid_swing", "review_status": "auto_accepted",
        "subscores": {"head_stability": {"score": score, "raw_value": raw, "confidence": .9}},
        "events": [{"event_name": "impact_estimated", "time_ms": 1300, "confidence": .9}],
    }


@pytest.mark.asyncio
async def test_clean_and_unreviewed_swing_do_not_generate_corrections():
    coach = RuleBasedCoachProvider()
    clean = await coach.generate_feedback({}, [swing()])
    assert clean.observations and not clean.priority_fixes
    assert compute_swing_action_differences(swing()["subscores"], swing()["events"]) == []
    pending = swing(30, .4)
    pending["review_status"] = "needs_review"
    report = await coach.generate_feedback({}, [pending])
    assert not report.priority_fixes and not report.observations
    assert "1 球待確認" in report.summary
    pending["label"] = "practice_swing"
    report = await coach.generate_feedback({}, [pending])
    assert "1 次空揮" in report.summary and not report.observations
    pending["label"] = "swing_candidate"
    report = await coach.generate_feedback({}, [pending])
    assert "1 球待確認" in report.summary and not report.observations
    pending["review_status"] = "rejected"
    report = await coach.generate_feedback({}, [pending])
    assert "0 球待確認" in report.summary and not report.observations


@pytest.mark.asyncio
async def test_one_bad_swing_does_not_define_session_trend_or_wrong_drill():
    group = [swing(), {**swing(), "id": "s2"}, {**swing(20, .5), "id": "outlier"}]
    report = await RuleBasedCoachProvider().generate_feedback({}, group)
    assert not report.priority_fixes
    assert report.observations[0].segment_id != "outlier"


@pytest.mark.asyncio
async def test_mixed_score_versions_are_not_pooled_for_teaching():
    rows = [{**swing(20, .5), "score_version": version} for version in ("score-v2.1", "score-v2.2")]
    report = await RuleBasedCoachProvider().generate_feedback({}, rows)
    assert not report.observations and not report.priority_fixes
    assert any("不同評分版本" in message for message in report.uncertainties)


def test_coaching_does_not_reconstruct_measurement_or_event_or_infer_direction():
    subs = {"spine_tilt_stability": {"score": 20., "raw_value": 12., "confidence": .9}}
    events = [{"event_name": "top", "time_ms": 1000}, {"event_name": "impact_estimated", "time_ms": 1300}]
    diff = compute_swing_action_differences(subs, events)[0]
    assert diff.phase == "impact_estimated" and diff.time_ms == 1300
    report = generate_deep_vision_insight(diff, {})
    text = str(report.model_dump())
    assert all(term not in text for term in ("Early Extension", "骨盆前推", "動力鏈傳遞順暢", "視線牢牢"))
    no_raw = deepcopy(subs)
    del no_raw["spine_tilt_stability"]["raw_value"]
    assert compute_swing_action_differences(no_raw, events) == []
    assert compute_swing_action_differences(subs, []) == []
    assert compute_swing_action_differences(subs, [{**e, "confidence": .1} for e in events]) == []
    subs["spine_tilt_stability"]["confidence"] = .2
    assert compute_swing_action_differences(subs, events) == []


def frame(ms, *, offset=0., wrist=.3, width=1080, height=1920):
    def lm(x, y):
        return Landmark2D(x, y, .9)
    return FramePoseResult(
        time_ms=ms, frame_idx=ms//100, image_width=width, image_height=height,
        landmarks={"left_shoulder": lm(.5, .3), "right_shoulder": lm(.5, .3),
                   "left_hip": lm(.4, .5), "right_hip": lm(.4, .5),
                   "nose": lm(.5+offset, .15), "left_wrist": lm(.6, wrist), "right_wrist": lm(.6, wrist)},
    )


def metrics(frames):
    events = [DetectedEvent(name, time, .9) for name, time in (
        ("address", 0), ("takeaway", 100), ("top", 700), ("impact_estimated", 1000),
        ("follow_through", 1200), ("finish", 1500),
    )]
    return {item["metric_key"]: item for item in compute_observable_metrics(frames, events)}


def test_head_metric_requires_measured_torso_and_geometric_aspect():
    source = [frame(ms, offset=ms / 100000) for ms in range(0, 1801, 100)]
    missing = deepcopy(source)
    for item in missing:
        item.landmarks.pop("left_shoulder")
        item.landmarks.pop("right_shoulder")
    assert metrics(missing)["head_displacement_ratio"]["value"] is None
    # 同一組幾何以不同像素長寬表達，量測值保持一致。
    stretched = deepcopy(source)
    for item in stretched:
        item.image_width *= 2
        for landmark in item.landmarks.values():
            landmark.x /= 2
    for key in ("spine_tilt_address_deg", "spine_tilt_delta_deg", "head_displacement_ratio"):
        assert metrics(source)[key]["value"] == metrics(stretched)[key]["value"]


def test_finish_hold_does_not_borrow_follow_through_or_remaining_video():
    frames = [frame(ms) for ms in range(0, 4001, 100)]
    measured = metrics(frames)["finish_hold_ms"]
    assert measured["value"] == 300
    assert measured["details"]["window_start_ms"] == 1200
    missing = deepcopy(frames)
    missing[13].landmarks = {}
    assert metrics(missing)["finish_hold_ms"]["value"] is None


def test_real_pose_does_not_use_colored_marker_fallback(tmp_path, monkeypatch):
    pixels = np.full((240, 160, 3), 100, dtype=np.uint8)
    for index, color in enumerate(((0,255,255),(255,200,0),(0,80,255),(255,0,255),(0,255,0),(255,120,120))):
        cv2.circle(pixels, (70, 20+index*35), 6, color, -1)
    live = PoseExtractor(model_path=tmp_path / "absent.task")
    monkeypatch.setattr(live, "_detect_synthetic_color_rig", lambda *_args: pytest.fail("正式模式不應讀色標"))
    result, _, _ = live.analyze_frame(pixels, 0, 0)
    assert not result.landmarks and result.source == "mediapipe-pose-v1"
    fixture = PoseExtractor(model_path=tmp_path / "absent.task", allow_synthetic_rig=True)
    fixture_result, _, _ = fixture.analyze_frame(pixels, 0, 0)
    assert fixture_result.landmarks and fixture_result.source == "pose-v1-rig"


def test_presence_does_not_override_occluded_landmark_visibility(tmp_path):
    landmark = SimpleNamespace(x=.5, y=.5, visibility=.1, presence=.99)
    extractor = PoseExtractor(model_path=tmp_path / "absent.task")
    extractor._detector = SimpleNamespace(detect=lambda _image: SimpleNamespace(pose_landmarks=[[landmark] * 33]))
    result, _, _ = extractor.analyze_frame(np.full((240, 160, 3), 100, dtype=np.uint8), 0, 0)
    assert result.landmarks and all(lm.visibility == .1 for lm in result.landmarks.values())
    assert result.pose_confidence == pytest.approx(.1)


@pytest.mark.asyncio
async def test_session_practice_focus_requires_repeated_evidence():
    report = await RuleBasedCoachProvider().generate_feedback({}, [swing(20, .5)])
    assert report.observations and not report.priority_fixes
    repeated = [{**swing(20, .5), "id": f"s{i}"} for i in range(3)]
    report = await RuleBasedCoachProvider().generate_feedback({}, repeated)
    assert len(report.priority_fixes) == 1


def test_refined_event_order_is_reviewed_instead_of_fabricating_a_complete_swing(monkeypatch):
    detector = CoarseToFineDetector()
    frames = [frame(ms) for ms in range(0, 1801, 100)]
    events = [DetectedEvent(name, time, .9) for name, time in (
        ("address", 0), ("takeaway", 100), ("backswing", 800), ("top", 700),
        ("downswing", 850), ("impact_estimated", 1000), ("follow_through", 1200), ("finish", 1500),
    )]
    monkeypatch.setattr(detector, "_sample_video_window", lambda **kwargs: frames)
    monkeypatch.setattr(detector, "_refine_event_local_high_fps", lambda **kwargs: None)
    monkeypatch.setattr(detector.state_machine, "extract_events", lambda *args, **kwargs: (events, [], "practice_swing"))
    result = detector.analyze_single_window("unused.mp4", 0, 1800, extractor=object(), audio_transients_ms=[])
    assert result.label == "swing_candidate" and result.review_status == "needs_review"
    assert result.ball_strike_status == "strike_unknown"
    assert result.quality_metadata["unreliable_for_ranking"]


def test_unreliable_timing_and_nonfinite_metrics_cannot_produce_overall_score():
    values = [
        {"metric_key":"spine_tilt_delta_deg","value":1., "confidence":.9},
        {"metric_key":"head_displacement_ratio","value":.02, "confidence":.9},
        {"metric_key":"hand_path_deviation_ratio","value":.02, "confidence":.9},
        {"metric_key":"backswing_downswing_ratio","value":3., "confidence":.9},
        {"metric_key":"finish_hold_ms","value":1300., "confidence":.9},
        {"metric_key":"finish_sway_ratio","value":.02, "confidence":.9},
    ]
    assert compute_swing_score(values, {"unreliable_for_ranking": True}).overall_nullable is None
    for item in values:
        item["value"] = float("nan")
    result = compute_swing_score(values)
    assert result.overall_nullable is None and result.coverage == 0


@pytest.mark.parametrize("visible", [{0}, {0, 100, 200, 600, 700, 800, 900, 1000}, set(range(100, 1001, 100))])
def test_head_occlusions_never_become_zero_displacement_or_full_marks(visible):
    frames = [frame(ms) for ms in range(0, 1801, 100)]
    for pose in frames:
        if pose.time_ms not in visible:
            pose.landmarks.pop("nose")
    observed = metrics([frames[0], *frames])
    assert observed["head_displacement_ratio"]["value"] is None
    assert compute_swing_score(list(observed.values())).subscores["head_stability"]["score"] is None
    assert metrics([frame(ms) for ms in range(0, 1801, 100)])["head_displacement_ratio"]["value"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("ratio", [2.0, 3.0])
async def test_repeated_personal_tempo_does_not_trigger_correction(ratio):
    from packages.analysis.tempo import TempoSample

    metric = [{"metric_key": "backswing_downswing_ratio", "value": ratio, "confidence": .9}]
    sample = TempoSample.from_ratios([ratio] * 3)
    sub = compute_swing_score(metric, tempo_sample=sample).subscores["tempo_consistency"]
    assert sub["score"] == 100 and sub["baseline_count"] == 3 and sample.maximum == sample.minimum
    rows = [{**swing(), "id": str(i), "subscores": {"tempo_consistency": sub},
             "events": [{"event_name": "top", "time_ms": 900, "confidence": .9}]} for i in range(3)]
    report = await RuleBasedCoachProvider().generate_feedback({}, rows)
    assert report.observations and not report.priority_fixes
    assert compute_swing_score(metric, tempo_sample=TempoSample.from_ratios([ratio] * 2)).subscores["tempo_consistency"]["score"] is None
