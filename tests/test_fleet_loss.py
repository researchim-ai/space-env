import json

import pytest

from examples.modeling.fleet_loss import example
from examples.modeling.multiday_eo_export import export
from space_env.scaling.fleet_eo import Campaign
from space_env.scaling.ground_archive import archive_report
from space_env.scaling.multiday_eo import evaluate, run_campaign


def test_loss_after_partial_reception(tmp_path):
    cfg = example()
    path = tmp_path / "source"
    result = run_campaign(cfg, path)
    first, second = result["orders"]
    assert first["request_ids"] == ["tile0", "tile0.1"]
    assert first["route"] == ["c", "e"] and first["cpu_sec"] == 20
    assert second["gateway"] == "e"
    for row in result["decisions"]:
        v = row["view"]
        if v["time_sec"] < 36:
            assert "lost_actors" not in v
        else:
            assert v["lost_actors"] == ["d"]
            assert all("d" not in (o["actor"], o["gateway"]) for o in v["options"])
    archive = result["archive"]
    assert archive["on_time"] == 2
    assert [r["bits"] for r in archive["fragments"]] == [250000, 500000, 500000]
    assert archive["products"]["tile0"]["available_sec"] > first["delivered_sec"]
    assert export(path, tmp_path / "data")["return"] == 7
    native = json.loads((path / "native.json").read_text())
    native["lifecycle"]["requests"]["tile0.1"]["release_sec"] = 37
    with pytest.raises(ValueError, match="lineage"):
        evaluate(native, Campaign.model_validate(cfg))


@pytest.mark.parametrize("at,imager,cpu", [(2, "b", 10), (8, "b", 13), (16, "a", 10)])
def test_loss_before_and_after_custody(tmp_path, at, imager, cpu):
    cfg = example()
    cfg["fleet"]["losses"] = {"a": at}
    first = run_campaign(cfg, tmp_path / "test")["orders"][0]
    assert first["status"] == "completed"
    assert first["imager"] == imager and first["cpu_sec"] == cpu
    assert ("request_ids" in first) == (at < 16)


def test_no_imagers(tmp_path):
    cfg = example()
    cfg["fleet"]["losses"] = {"a": 0, "b": 0}
    cfg["orders"][0].pop("station")
    result = run_campaign(cfg, tmp_path / "none")
    assert result["completed"] == 0 and not result["decisions"]


def test_late_archive_has_no_credit(tmp_path):
    cfg = example()
    cfg["archive"]["rate_bps"] = 10000
    result = run_campaign(cfg, tmp_path / "slow")
    assert result["completed"] == 2 and result["archive"]["on_time"] == 0
    data = export(tmp_path / "slow", tmp_path / "training")
    assert data["return"] == data["sft_choices"] == 0


def test_serial_queues():
    cfg = Campaign.model_validate(example())
    orders = [
        {"id": key, "status": "completed", "delivered_sec": 10}
        for key in ["tile0", "tile1"]
    ]
    slips = [
        {"end_sec": 9, "station": s, "bits": 40000, "product_id": "final-" + key}
        for s, key in [("West", "tile0"), ("East", "tile1")]
    ]
    result = archive_report(orders, slips, cfg)
    assert [r["start_sec"] for r in result["fragments"]] == [9, 10]
    assert result["products"]["tile1"]["available_sec"] == 16
    assert result["products"]["tile0"]["available_sec"] == 21
