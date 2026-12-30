import copy
import json

import pytest

from space_env.scaling.multiday_eo import (
    Orders,
    evaluate,
    run_campaign,
    verify_campaign,
)
from space_env.simulation.snapshot import digest


@pytest.fixture
def config():
    return {
        "horizon_sec": 120,
        "orders": [
            {"id": "survey", "priority": 1, "release_sec": 0, "deadline_sec": 120},
            {"id": "urgent", "priority": 5, "release_sec": 8, "deadline_sec": 120},
        ],
    }


def test_preemption_without_loss_and_verified_custody(config, tmp_path):
    output = tmp_path / "campaign"
    before = digest(config)
    result = run_campaign(config, output)
    assert digest(config) == before
    assert result == verify_campaign(output)
    assert result["completed"] == 2
    survey, urgent = result["orders"]
    assert survey["processed_sec"] == 15 and survey["cpu_sec"] == 10
    assert urgent["delivered_sec"] < survey["delivered_sec"]
    assert all(
        r["acquired_sec"] < r["processed_sec"] < r["custody_sec"] < r["delivered_sec"]
        for r in result["orders"]
    )
    for row in result["decisions"]:
        if row["view"]["time_sec"] < 8:
            assert all(o["id"] != "urgent" for o in row["view"]["options"])
    native = json.loads((output / "native.json").read_text())
    assert native["lifecycle"]["ledger"]["c"]["custody_in"] == 1000000
    assert native["lifecycle"]["ledger"]["a"]["transmitted"] == 0
    assert native["lifecycle"]["ledger"]["c"]["acked"] == 1000000
    native["dtn"]["custody_history"].clear()
    with pytest.raises(ValueError, match="lineage"):
        evaluate(native, Orders.model_validate(config))
    result["decisions"][0]["view"]["options"][0]["priority"] = 99
    result["sha256"] = digest({k: v for k, v in result.items() if k != "sha256"})
    (output / "summary.json").write_text(json.dumps(result))
    with pytest.raises(ValueError, match="observation"):
        verify_campaign(output)


def test_closed_station_never_earns_delivery(config, tmp_path):
    config["ground_closed_until_sec"] = 120
    result = run_campaign(config, tmp_path / "closed")
    assert result["completed"] == 0
    assert len(result["orders"]) == 2
    assert all(
        row["custody_sec"] and row["delivered_sec"] is None for row in result["orders"]
    )


def test_external_choice_owned_and_invalid_rejected(config, tmp_path):
    def first(view):
        option = view["options"].pop(0)
        return option["id"]

    result = run_campaign(config, tmp_path / "first", choose=first)
    assert result["decisions"][0]["view"]["options"]
    assert result["orders"][0]["delivered_sec"] < result["orders"][1]["delivered_sec"]
    with pytest.raises(ValueError, match="unavailable"):
        run_campaign(config, tmp_path / "bad", choose=lambda view: "urgent")
    assert not (tmp_path / "bad/summary.json").exists()


def test_denominator_and_time(config, tmp_path):
    config["orders"][1]["deadline_sec"] = 9
    result = run_campaign(config, tmp_path / "tight")
    assert len(result["orders"]) == 2 and result["completed"] == 1
    assert result["orders"][1]["acquired_sec"] is None
    invalid = copy.deepcopy(config)
    invalid["orders"].reverse()
    with pytest.raises(ValueError):
        Orders.model_validate(invalid)
    config["orders"][1]["id"] = "survey"
    with pytest.raises(ValueError):
        Orders.model_validate(config)


@pytest.mark.parametrize("closed", [False, True])
def test_export_uses_verified_options_and_only_confirmed_rewards(
    config, tmp_path, closed
):
    from examples.modeling.multiday_eo_export import export

    if closed:
        config["ground_closed_until_sec"] = 120
    run_campaign(config, tmp_path / "source")
    destination = tmp_path / "data"
    manifest = export(tmp_path / "source", destination)
    rows = [
        json.loads(line) for line in (destination / "rl.jsonl").read_text().splitlines()
    ]
    assert manifest["return"] == (0 if closed else 6)
    assert rows[-1]["terminated"]
    assert sum(row["elapsed_sec"] for row in rows) == 120
    assert (destination / "sft.jsonl").exists() is not closed
    if not closed:
        for line in (destination / "sft.jsonl").read_text().splitlines():
            system, user, assistant = json.loads(line)["messages"]
            assert system["role"] == "system"
            options = json.loads(user["content"])["options"]
            assert len(options) > 1
            assert json.loads(assistant["content"])["id"] in {o["id"] for o in options}


@pytest.mark.parametrize("attempts", [1, 2])
def test_retry_partial_product_and_credit(config, tmp_path, monkeypatch, attempts):
    from examples.modeling.multiday_eo_export import export
    from space_env.scaling import multiday_eo

    original = multiday_eo.scene

    def slow_radio(horizon):
        spec = original(horizon)
        radio = spec["definition"]["operations"]["radio_network"]
        tx = radio["transmitters"]["c"]
        tx["modes"] = [dict(tx["modes"][0], information_rate_bps=35000.0, id="slow")]
        return spec

    monkeypatch.setattr(multiday_eo, "scene", slow_radio)
    config["orders"] = config["orders"][:1]
    config["downlink_attempts"] = attempts
    source = tmp_path / "source"
    result = run_campaign(config, source)
    assert result["completed"] == attempts - 1
    native = json.loads((source / "native.json").read_text())
    assert len(native["dtn"]["custody_history"]) == 1
    sent = native["lifecycle"]["ledger"]["c"]["transmitted"]
    assert 0 < sent < 500000 if attempts == 1 else sent == 500000
    export(source, tmp_path / "data")
    rows = [
        json.loads(line)
        for line in (tmp_path / "data/rl.jsonl").read_text().splitlines()
    ]
    assert [r["reward"] for r in rows] == [0] * 4 + ([1] if attempts == 2 else [])
