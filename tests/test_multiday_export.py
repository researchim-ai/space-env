import json

import pytest

from examples.modeling.multiday_export import audit_calls, transitions
from space_env.simulation.snapshot import canonical_json, digest


def test_partial_transfer_rewards_only_completion_and_keeps_elapsed_time():
    record = {
        "report": {
            "products": [
                {"id": "a", "completed_sec": 250, "status": "delivered_on_time"}
            ]
        },
        "summary": {"time_sec": 86400, "priority_delivered": 4},
        "decisions": [
            {
                "view": {"time_sec": t, "products": [{"id": "a", "priority": 4}]},
                "selected": "a",
            }
            for t in (0, 240)
        ],
    }
    rows = transitions(record)
    assert [r["reward"] for r in rows] == [0, 4]
    assert [r["elapsed_sec"] for r in rows] == [240, 86160]
    assert rows[-1]["terminated"] and rows[-1]["next_observation"] is None
    record["summary"]["priority_delivered"] = 8
    with pytest.raises(ValueError, match="reward"):
        transitions(record)


def test_wrong_inference_index_is_rejected(tmp_path):
    view = {"products": [{"id": "a"}, {"id": "b"}]}
    decisions = [{"view": view, "selected": "a"}]
    payload = {
        "request": {
            "model": "qwen3.5:4b",
            "messages": [{"content": canonical_json(view)}],
        },
        "response": {
            "model": "qwen3.5:4b",
            "done_reason": "stop",
            "total_duration": 1000000000,
            "message": {"content": "1"},
        },
        "view_sha256": digest(view),
    }
    path = tmp_path / "inference-0000.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="mismatch"):
        audit_calls(tmp_path, decisions)
    payload["response"]["message"]["content"] = "0"
    path.write_text(json.dumps(payload))
    assert audit_calls(tmp_path, decisions)["provider_seconds"] == 1
