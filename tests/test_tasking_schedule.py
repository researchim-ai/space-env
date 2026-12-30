import copy
import json

import pytest

from examples.modeling.tasking_benchmark_study import manifest as basic_manifest
from examples.modeling.tasking_schedule_study import camera_case, schedule
from space_env.industrial.agent import resume_episode
from space_env.industrial.tasking_benchmark import (
    TaskingBenchmarkSpec,
    run_tasking_benchmark,
)
from space_env.industrial.workbench import MissionWorkbench
from space_env.simulation.snapshot import canonical_json, digest


@pytest.fixture(scope="module")
def small():
    value = basic_manifest(["clear"])
    case = value["cases"][0]
    case["schedule"] = schedule(case["case"])
    value["policies"] = [{"id": "fixed", "kind": "scheduled"}]
    return value


def test_partial_episode_resume_owns_history_and_preserves_full_record(small):
    wb = MissionWorkbench.from_geographic_case(small["cases"][0]["case"])
    for _ in range(3):
        wb.baseline_step(wb.episode.observe()["revision"])
    prefix = wb.episode.record()
    resumed = resume_episode(prefix)
    assert canonical_json(resumed.record()) == canonical_json(prefix)
    with pytest.raises(ValueError, match="duplicate"):
        resumed.call(prefix["events"][0]["call_id"], prefix["events"][0]["arguments"])
    prefix["messages"][0]["content"] = "caller mutation"
    assert resumed.record()["messages"][0]["content"] != "caller mutation"
    original = wb.episode
    while not original.done:
        view = wb.agent_view()
        response = wb.baseline_step(view["observation"]["revision"])
        event = original._events[-1]
        assert (
            resumed.call(event["call_id"], event["arguments"], name=event["name"])
            == response
        )
    assert canonical_json(resumed.record()) == canonical_json(original.record())


def test_forged_resealed_prefix_rejected(small):
    wb = MissionWorkbench.from_geographic_case(small["cases"][0]["case"])
    wb.baseline_step(0)
    prefix = wb.episode.record()
    prefix["metrics"]["success"] = True
    prefix["sha256"] = digest({k: v for k, v in prefix.items() if k != "sha256"})
    with pytest.raises(ValueError, match="replay"):
        resume_episode(prefix)


def test_budget_terminal_cannot_resume_with_fresh_budget():
    case = basic_manifest(["budget"])["cases"][0]["case"]
    wb = MissionWorkbench.from_geographic_case(case)
    wb.baseline_step(0)
    resumed = resume_episode(wb.episode.record())
    assert resumed.done and resumed.max_calls == 1
    with pytest.raises(ValueError):
        resumed.call("new", "{}")


def test_compact_prefix_keeps_transport_and_public_trace(small):
    wb = MissionWorkbench.from_geographic_case(small["cases"][0]["case"], transport={})
    wb.baseline_step(0)
    prefix = wb.episode.record()
    resumed = resume_episode(prefix)
    assert canonical_json(resumed.record()) == canonical_json(prefix)
    assert resumed.observe() == wb.episode.observe()
    response = wb.baseline_step(1)
    event = wb.episode._events[-1]
    assert (
        resumed.call(event["call_id"], event["arguments"], name=event["name"])
        == response
    )
    assert canonical_json(resumed.record()) == canonical_json(wb.episode.record())


@pytest.fixture(scope="module")
def paired(small, tmp_path_factory):
    value = copy.deepcopy(small)
    value["cases"].append(
        {**copy.deepcopy(value["cases"][0]), "id": "continued", "resume_after_calls": 3}
    )
    path = tmp_path_factory.mktemp("scheduled") / "result"
    return path, run_tasking_benchmark(value, path)


def test_fixed_plan_and_continuation_exact_records(paired):
    path, result = paired
    assert result["integrity_passed"]
    direct, continued = result["rows"]
    assert direct["orders"] == continued["orders"]
    assert direct["resource_accounting"] == continued["resource_accounting"]
    assert direct["scheduled_attempts"] == 3 and not direct["scheduled_unreached"]
    assert continued["resume"]["calls"] == 3
    assert continued["resume"]["schedule_cursor"] == 2
    assert direct["resume"] is None
    assert direct["orders"][0]["on_time_usable"]
    left = json.loads((path / direct["cell"] / "bundle/episode.json").read_text())
    right = json.loads((path / continued["cell"] / "bundle/episode.json").read_text())
    assert canonical_json(left) == canonical_json(right)


@pytest.mark.parametrize(
    "change",
    ["missing", "duplicate-time", "unsorted", "resume-budget", "callback-resume"],
)
def test_scheduled_contract(small, change):
    value = copy.deepcopy(small)
    if change == "missing":
        value["cases"][0]["schedule"] = []
    elif change == "duplicate-time":
        value["cases"][0]["schedule"].append(value["cases"][0]["schedule"][0])
    elif change == "unsorted":
        value["cases"][0]["schedule"].reverse()
    elif change == "resume-budget":
        value["cases"][0]["resume_after_calls"] = 32
    else:
        value["cases"][0]["resume_after_calls"] = 3
        value["policies"] = [{"id": "callback", "kind": "callback"}]
    with pytest.raises(ValueError):
        TaskingBenchmarkSpec.model_validate(value)


def test_two_camera_inputs_are_explicit_and_plan_is_frozen():
    case = camera_case()
    native = case["configuration"]["scenario"]["definition"]
    assert native["orbits"]["a"] != native["orbits"]["b"]
    assert all(
        r["eligible_actors"] == ["a", "b"] for r in native["lifecycle"]["requests"]
    )
    assert native["operations"]["products"] == []
    plan = schedule(case)
    assert [r["at_sec"] for r in plan] == [0.0, 2.0, 4.0]
    assert all(len(r["action"]["choices"]["@central"]) == 2 for r in plan)
