import json

import pytest

from examples.modeling.multiday_eo_export import export
from examples.modeling.relay_recovery import run, scenario
from space_env.scaling.fleet_eo import Campaign, distributed_policy
from space_env.scaling.multiday_eo import evaluate, run_campaign


def test_recovery_and_causal_dispatch(tmp_path):
    result = run(tmp_path / "fault")
    assert result["completed"] == 2
    assert [r["target"] for r in result["orders"]] == ["delta", "port"]
    assert all(r["route"] == ["c", "d"] for r in result["orders"])
    native = json.loads((tmp_path / "fault/native.json").read_text())
    first = [r for r in native["receipts"] if r["product_id"] == "final-tile0"]
    assert [r["bits"] for r in first] == [250000, 250000]
    assert first[0]["end_sec"] == 36 and first[1]["start_sec"] >= 60
    assert len(native["dtn"]["custody_history"]) == 4
    cfg = scenario()
    native["dtn"]["custody_history"][1]["source"] = "b"
    with pytest.raises(ValueError, match="lineage"):
        evaluate(native, Campaign.model_validate(cfg))
    cfg["fleet"]["stations"]["West"]["incidents"] = []
    control = run_campaign(cfg, tmp_path / "control")
    assert control["orders"][0]["delivered_sec"] < 37
    assert [d for d in result["decisions"] if d["view"]["time_sec"] < 36] == control[
        "decisions"
    ][:5]
    manifest = export(tmp_path / "fault", tmp_path / "training")
    assert manifest["return"] == 7
    rows = [
        json.loads(line)
        for line in (tmp_path / "training/rl.jsonl").read_text().splitlines()
    ]
    assert [r["reward"] for r in rows if r["action"] == "tile0:downlink:d:West"] == [
        0,
        4,
    ]


def test_local_conflict_and_isolation():
    view = {
        "time_sec": 1,
        "active": ["private"],
        "options": [
            {"actor": actor, "id": actor, "priority": priority, "deadline_sec": 50}
            for actor, priority in [("a", 1), ("b", 2)]
        ],
    }

    def policy(local):
        assert "active" not in local
        assert [o["actor"] for o in local["options"]] == [local["actor"]]
        local["options"].clear()
        return local["actor"]

    assert distributed_policy({"a": policy, "b": policy})(view) == "b"
    with pytest.raises(ValueError, match="unavailable local"):
        distributed_policy({"a": lambda local: "b", "b": policy})(view)


def test_invisible_target(tmp_path):
    cfg = scenario()
    cfg["fleet"]["targets"]["port"]["lon_deg"] = -115
    result = run_campaign(cfg, tmp_path / "far")
    assert result["completed"] == 1
    assert result["orders"][1]["acquired_sec"] is None


@pytest.mark.parametrize(
    "change",
    [
        {"targets": {}},
        {"forwarding": {"c": ["d"], "d": ["c"]}},
        {"forwarding": {"c": ["a"]}},
        {"forwarding": {"d": ["d"]}},
        {"forwarding": {"unknown": ["d"]}},
    ],
)
def test_bad_topology(change):
    cfg = scenario()
    cfg["fleet"].update(change)
    with pytest.raises(ValueError):
        Campaign.model_validate(cfg)
