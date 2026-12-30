import json

from examples.modeling.archive_study import compare, example
from space_env.scaling.fleet_eo import Campaign, local_view
from space_env.scaling.ground_archive import archive_observation
from space_env.validation.fleet_orbit_check import check


def test_archive_prefix_hides_future():
    cfg = Campaign.model_validate(example())
    slips = [
        {"end_sec": t, "product_id": "final-urgent", "station": "Hub", "bits": 250000}
        for t in (10, 30)
    ]
    requests = {"urgent": {"status": "completed", "delivered_sec": 31}}
    at15 = archive_observation(15, slips, requests, cfg)
    assert at15 == archive_observation(15, slips[:1], {}, cfg)
    assert at15["pending_bits"] == 125000 and at15["pending_count"] == 0
    assert archive_observation(31, slips, requests, cfg)["assembly_free_sec"] == 43
    assert archive_observation(43, slips, requests, cfg)["ready_count"] == 1


def test_congested_comparison(tmp_path):
    out = tmp_path / "study"
    results = compare(out, example(congested=True))
    assert {v["ground"] for v in results.values()} == {3}
    assert results["archive"]["reward"] == 7
    assert results["deadline"]["reward"] == 3
    report = json.loads((out / "archive/summary.json").read_text())
    view = report["decisions"][-2]["view"]
    assert view["archive_state"]["pending_bits"] == 281250
    options = {op["order_id"]: op for op in view["options"]}
    assert (
        options["followup"]["archive_slack_sec"]
        < 0
        < options["routine"]["archive_slack_sec"]
    )
    local = local_view(view, options["routine"]["actor"])
    local["archive_state"].clear()
    assert view["archive_state"]
    assert not (out / "archive-data/sft.jsonl").exists()


def test_runtime_orbits():
    result = check(example())
    assert result["samples_per_actor"] == 5
    assert len(result["max_errors"]) == 6 and result["passed"]
