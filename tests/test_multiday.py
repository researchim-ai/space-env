import copy
import json

import pytest

from examples.modeling.tasking_pilot import example
from space_env.industrial.tasking_pilot import preflight_pilot
from space_env.scaling.multiday import compare, scenario, verify_comparison
from space_env.simulation.snapshot import digest


def test_preflight_validates_schedule_without_execution():
    data = example()
    data["initial_plan"][-1]["at_sec"] = 14
    data["specification"]["max_calls"] = 2
    before = digest(data)
    report = preflight_pilot(data)
    assert digest(data) == before
    assert {i["code"] for i in report["issues"]} == {
        "budget_cannot_reach_deadline",
        "at_or_after_deadline",
    }
    data["initial_plan"].reverse()
    with pytest.raises(ValueError, match="increasing"):
        preflight_pilot(data)


def test_controlled_outage_and_replay(tmp_path):
    path = tmp_path / "study"
    views = []

    def select(view):
        views.append(copy.deepcopy(view))
        choice = view["products"][0]["id"]
        view.clear()
        return choice

    result = compare({"outage_day": 2, "actors": 1}, path, agent=select)
    assert views and all(v["time_sec"] < 86400 for v in views)
    assert all(
        int(p["id"].split("-")[0]) * 21600 <= v["time_sec"] < p["deadline_sec"]
        for v in views
        for p in v["products"]
    )
    assert result["policies"]["fifo"] == result["policies"]["agent"]
    assert result["policies"]["idle"]["on_time"] == 0
    assert 0 < result["policies"]["agent"]["on_time"] <= 12
    assert all(r["time_sec"] == 172800 for r in result["policies"].values())
    assert verify_comparison(path) == result
    record = json.loads((path / "fifo.json").read_text())
    record["report"]["on_time_bits"] = 0
    (path / "fifo.json").write_text(json.dumps(record))
    result["policies"]["fifo"]["sha256"] = digest(record)
    result["sha256"] = digest({k: v for k, v in result.items() if k != "sha256"})
    (path / "comparison.json").write_text(json.dumps(result))
    with pytest.raises(ValueError, match="replay"):
        verify_comparison(path)


@pytest.mark.parametrize(
    "data", [{"days": 4}, {"actors": 0}, {"days": 1, "outage_day": 2}]
)
def test_limits(data):
    with pytest.raises(ValueError):
        scenario(data)
