import json

import pytest

from examples.modeling.multiday_eo_export import export
from examples.modeling.relay_recovery import run, scenario
from space_env.scaling.fleet_eo import Campaign
from space_env.scaling.multiday_eo import evaluate, run_campaign, verify_campaign


def test_split_delivery_with_one_ack(tmp_path):
    path = tmp_path / "backup"
    report = run(path, backup=True)
    order = report["orders"][0]
    assert order["receiving_stations"] == ["East", "West"]
    assert order["station"] == "West" and 45 < order["delivered_sec"] < 47
    native = json.loads((path / "native.json").read_text())
    life = native["lifecycle"]
    receipts = [
        r for r in life["delivery_receipts"] if r["product_id"] == "final-tile0"
    ]
    assert [(r["station"], r["bits"]) for r in receipts] == [
        ("West", 250000),
        ("East", 250000),
    ]
    assert all(r["request_ids"] == ["tile0"] for r in receipts)
    ack = [a for a in life["acknowledgements"] if a["product_id"] == "final-tile0"]
    assert len(ack) == 1 and ack[0]["receiving_stations"] == ["East", "West"]
    assert ack[0]["bits"] == 500000
    with pytest.raises(ValueError, match="lineage"):
        evaluate(native, Campaign.model_validate(scenario()))
    assert export(path, tmp_path / "data")["return"] == 7


def test_radio_interruption_and_replay(tmp_path):
    path = tmp_path / "radio"
    result = run(path, radio=True)
    assert result == verify_campaign(path)
    assert result["completed"] == 2
    assert 50 < result["orders"][0]["delivered_sec"] < 53
    native = json.loads((path / "native.json").read_text())
    slips = [r for r in native["receipts"] if r["product_id"] == "final-tile0"]
    assert len(slips) == 2 and slips[0]["end_sec"] == 36 and slips[1]["start_sec"] >= 50
    assert sum(r["bits"] for r in slips) == 500000
    assert all(
        "radio_offline_until" not in d["view"]
        for d in result["decisions"]
        if d["view"]["time_sec"] < 36
    )


def test_failed_gateway_after_custody_and_recovery(tmp_path):
    cfg = scenario()
    cfg["fleet"]["radio_incidents"] = {"c": [[16, 50]]}
    result = run_campaign(cfg, tmp_path / "relay")
    assert result["orders"][0]["route"] == ["c", "d"]
    assert result["orders"][0]["custody_sec"] > 50
    assert result["completed"] == 2


def test_coordination_blocks_only_participating_actors(tmp_path):
    cfg = scenario()
    cfg["fleet"]["coordination_sec"] = 2
    cfg["orders"][1]["release_sec"] = 5
    result = run_campaign(cfg, tmp_path / "lag")
    dispatch = result["decisions"]
    assert dispatch[1]["selected"].startswith("tile1:imaging:b")
    assert dispatch[1]["view"]["time_sec"] == 5
    assert result["orders"][0]["processed_sec"] == 17


@pytest.mark.parametrize("names", [["West"], ["Missing"], ["East", "East"]])
def test_bad_backup(names):
    cfg = scenario()
    cfg["orders"][0]["backup_stations"] = names
    with pytest.raises(ValueError, match="backup"):
        Campaign.model_validate(cfg)
