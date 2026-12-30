import json

import pytest

from examples.modeling.fleet_eo_study import example
from examples.modeling.multiday_eo_export import export
from space_env.scaling.fleet_eo import Campaign
from space_env.scaling.multiday_eo import evaluate, run_campaign, verify_campaign
from space_env.simulation.snapshot import digest


def actions(result):
    for row in result["decisions"]:
        view = row["view"]
        yield view, next(o for o in view["options"] if o["id"] == row["selected"])


def test_parallel_dispatch_and_control(tmp_path):
    control = run_campaign(example(False), tmp_path / "serial")
    assert control["completed"] == 2
    assert all(not view["active"] for view, _ in actions(control))
    source = tmp_path / "parallel"
    result = run_campaign(example(), source)
    assert result["completed"] == 4
    first, second = result["orders"][:2]
    assert first["gateway"] == "d" and second["gateway"] == "c"
    assert first["acquired_sec"] == second["acquired_sec"] == 5
    assert first["delivered_sec"] > 35
    for view, op in actions(result):
        if view["time_sec"] < 8:
            assert all(a["order_id"] in {"tile0", "tile1"} for a in view["options"])
        for busy in view["active"]:
            assert busy["end_sec"] > view["time_sec"]
            assert not (
                {op["actor"], op["gateway"]} & {busy["actor"], busy["gateway"]} - {None}
            )
    native = json.loads((source / "native.json").read_text())
    native["receipts"][0]["station"] = "Unknown"
    with pytest.raises(ValueError, match="lineage"):
        evaluate(native, Campaign.model_validate(example()))
    manifest = export(source, tmp_path / "data")
    assert manifest["return"] == 10 and manifest["sft_choices"] > 0
    assert manifest["rl_steps"] == 16
    result["decisions"][0]["view"]["options"][0]["actor"] = "fake"
    result["sha256"] = digest({k: v for k, v in result.items() if k != "sha256"})
    (source / "summary.json").write_text(json.dumps(result))
    with pytest.raises(ValueError, match="observation"):
        verify_campaign(source)


def test_simultaneous_ack_rewards_and_automatic_assignment(tmp_path):
    config = example()
    config["orders"] = config["orders"][:2]
    for order in config["orders"]:
        order.pop("station")
    config["fleet"]["stations"]["East"]["outages"] = []
    result = run_campaign(config, tmp_path / "source")
    assert {o["station"] for o in result["orders"]} == {"East", "West"}
    export(tmp_path / "source", tmp_path / "data")
    rows = [
        json.loads(line)
        for line in (tmp_path / "data/rl.jsonl").read_text().splitlines()
    ]
    assert rows[-1]["delivered_orders"] == ["tile0", "tile1"]
    assert rows[-1]["reward"] == 7
    assert all(row["reward"] == 0 for row in rows[:-1])
    assert sum(row["elapsed_sec"] for row in rows) == 120
    assert any(row["elapsed_sec"] == 0 for row in rows)


@pytest.mark.parametrize("blocked", [True, False])
def test_single_terminal_queues_and_waits_for_link(tmp_path, blocked):
    cfg = example()
    cfg["orders"] = cfg["orders"][:2]
    for order in cfg["orders"]:
        order["station"] = "West"
    cfg["fleet"]["link_outages"] = (
        {"a:c": [[0, 30]], "a:d": [[0, 30]]} if blocked else {}
    )
    result = run_campaign(cfg, tmp_path / "shared")
    assert result["completed"] == 2
    if blocked:
        first, second = result["orders"]
        assert first["imager"] == "b" and first["custody_sec"] < 30
        assert second["imager"] == "a" and second["custody_sec"] >= 30
    else:
        assert all(o["custody_sec"] < 25 for o in result["orders"])
    starts = [
        view["time_sec"] for view, op in actions(result) if op["kind"] == "downlink"
    ]
    assert starts[1] - starts[0] >= 10


def test_closed_station_respects_fixed_destination(tmp_path):
    cfg = example()
    cfg["fleet"]["stations"]["East"]["outages"] = [[0, 120]]
    cfg["orders"] = cfg["orders"][:2]
    cfg["orders"][1].pop("station")
    result = run_campaign(cfg, tmp_path / "fixed")
    assert result["completed"] == 1
    assert result["orders"][0]["acquired_sec"] is None
    assert result["orders"][1]["station"] == "West"


def test_choose_alternative_route_and_isolate_callback(tmp_path):
    cfg = example()
    cfg["orders"] = cfg["orders"][:1]
    cfg["fleet"]["link_outages"] = {}

    def policy(view):
        option = view["options"].pop()
        view.clear()
        return option["id"]

    result = run_campaign(cfg, tmp_path / "policy", choose=policy)
    assert result == verify_campaign(tmp_path / "policy")
    assert result["orders"][0]["imager"] == "b"
    assert result["orders"][0]["gateway"] == "d"
    with pytest.raises(ValueError, match="unavailable"):
        run_campaign(cfg, tmp_path / "bad", choose=lambda _: "tile0:relay:a:d")


@pytest.mark.parametrize(
    "change",
    [
        {"imagers": {"a": 0.4}},
        {"gateways": {"a": 0.1}},
        {"link_outages": {"z:c": [[1, 2]]}},
        {"link_outages": {"a:c": [[1, 3], [2, 4]]}},
        {"link_outages": {"a:c": [[1, 121]]}},
        {"stations": {}},
    ],
)
def test_bad_fleet(change):
    config = example()
    config["fleet"].update(change)
    with pytest.raises(ValueError):
        Campaign.model_validate(config)
