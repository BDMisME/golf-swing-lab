from copy import deepcopy

import pytest

from packages.contracts.check_api_surface import incompatible_response_fields
from scripts.evaluate_vnext_tracer_blind import evaluate


def test_response_schema_detects_removals_and_keeps_additive_changes() -> None:
    response = {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Fixture"}}}}
    baseline = {
        "paths": {"/fixture": {"get": {"responses": {"200": response}}}},
        "components": {"schemas": {"Fixture": {"type": "object", "required": ["id"],
                                               "properties": {"id": {"type": "string"}}}}},
    }
    extended = deepcopy(baseline)
    schema = extended["components"]["schemas"]["Fixture"]
    schema["properties"]["name"] = {"type": "string"}
    assert incompatible_response_fields(baseline, extended) == []
    schema["required"] = []
    assert incompatible_response_fields(baseline, extended) == ["Fixture.id 可能缺漏"]
    del schema["properties"]["id"]
    assert incompatible_response_fields(baseline, extended) == ["Fixture.id 已移除"]


def test_blind_evaluator_keeps_evidence_and_provenance_separate() -> None:
    digest = "a" * 64
    clip = {"id": "clip", "target": "clubhead", "capture_group": "60",
            "annotation_status": "adjudicated", "annotator_ids": ["a", "b"],
            "source_sha256": digest, "upright_width": 1080, "upright_height": 1920,
            "frames": [
                {"source_pts_us": 1, "visibility": "visible", "x_norm": .5, "y_norm": .5},
                {"source_pts_us": 2, "visibility": "not_visible"},
            ]}
    truth = {"split": "holdout", "clips": [clip]}
    point = {"source_pts_us": 1, "source_type": "optical_flow_estimated", "x_norm": .5, "y_norm": .5}
    guess = {"source_pts_us": 2, "source_type": "artistic_only", "x_norm": .5, "y_norm": .5}
    prediction = {"id": "clip", "source_sha256": digest, "manual_seconds": 20, "guided_seconds": 12,
                  "points": [point, guess]}
    assisted = evaluate(truth, [prediction], "assisted")
    metrics = assisted["strata"]["clubhead:60"]
    assert (metrics["coverage"], metrics["false_mark_rate"], metrics["median_time_reduction"]) == (1, 0, .4)
    assert assisted["status"] == "NOT_VALIDATED"
    assert evaluate(truth, [prediction], "automatic")["strata"]["clubhead:60"]["coverage"] == 0
    with pytest.raises(ValueError, match="來源雜湊不符"):
        evaluate(truth, [{**prediction, "source_sha256": "b" * 64}], "assisted")
    with pytest.raises(ValueError, match="重複 PTS"):
        evaluate(truth, [{**prediction, "points": [point, point]}], "assisted")
