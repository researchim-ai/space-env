"""Real request binding, causal planner projection and joint command conflicts."""

import copy
from collections import Counter

import pytest

from space_env.industrial.allocation import allocation_decision
from space_env.industrial.workbench import MissionWorkbench, compile_mission
from space_env.simulation.snapshot import canonical_json


@pytest.fixture(scope="module")
def opened():
    return MissionWorkbench({"profile": "allocation", "max_calls": 4})


def test_unreleased_requests_and_goals_do_not_cross_planner_boundary(opened):
    view = opened.observe()["observation"]
    case = compile_mission({"profile": "allocation"})
    future = {
        r["id"]
        for r in case["configuration"]["scenario"]["definition"]["lifecycle"][
            "requests"
        ]
        if r["release_sec"] > 0
    }
    text = canonical_json(view)
    assert len(view["request_assignments"]) == 3
    assert all(r not in text for r in future)
    assert "all-deliveries" not in text and "phases" not in view
    ids = {r["id"] for r in view["native"]["catalogue"]}
    assert set(view["planning_input"]["actions"]) == ids - {"wait"}
    assert {r["id"] for r in view["planning_input"]["observation"]["catalogue"]} == ids
    assert len(view["planning_input"]["observation"]["action_mask"]) == len(ids)


def test_joint_plan_assigns_three_requests_to_three_distinct_owners(opened):
    observation = opened.observe()["observation"]
    before = copy.deepcopy(observation)
    decision = allocation_decision(observation)
    assert observation == before
    ids = decision["action"]["choices"]["@central"]
    catalogue = {r["id"]: r for r in observation["native"]["catalogue"]}
    commands = [
        c
        for key in ids
        for c in catalogue[key].get("commands", [])
        if c["kind"] == "imaging"
    ]
    assert len(commands) == 3
    assert len({c["request_id"] for c in commands}) == 3
    assert len({c["actor_id"] for c in commands}) == 3
    assert decision["planning"]["search_nodes"] <= 512


def test_native_acquisition_commits_actual_owner_and_raw_product():
    w = MissionWorkbench({"profile": "allocation", "max_calls": 3})
    for revision in range(2):
        response = w.baseline_step(revision)
        assert response["feedback"]["accepted"]
    view = w.observe()["observation"]
    assignments = view["request_assignments"]
    assert len({a["actor"] for a in assignments.values()}) == 3
    native = w.episode._session._native._session._runtime._backend.report()
    for rid, row in assignments.items():
        assert row["actor"] in row["eligible_actors"]
        actual = native["lifecycle"]["requests"][rid]
        assert actual["actor"] == row["actor"]
        inventory = w.episode._session._native._session._runtime.inventory(
            row["actor"]
        )["products"]
        assert actual["raw_product_id"] in {p["id"] for p in inventory}


def test_faulty_camera_is_not_assigned_and_restrictions_are_catalogue_enforced():
    w = MissionWorkbench({"profile": "allocation-fault", "max_calls": 1})
    w.baseline_step(0)
    assignments = w.observe()["observation"]["request_assignments"]
    assert "camera-00" not in {a["actor"] for a in assignments.values()}
    case = compile_mission({"profile": "allocation-restricted"})["configuration"]
    requests = {
        r["id"]: r for r in case["scenario"]["definition"]["lifecycle"]["requests"]
    }
    for action in case["task"]["actions"]:
        for c in action.get("commands", []):
            if c["kind"] == "imaging":
                assert c["actor_id"] in requests[c["request_id"]]["eligible_actors"]


def test_changed_clock_rejected_and_snapshot_is_owned(opened):
    view = opened.observe()["observation"]
    view["planning_input"]["observation"]["revision"] += 1
    with pytest.raises(ValueError, match="clock/revision"):
        allocation_decision(view)
    assert (
        opened.observe()["observation"]["planning_input"]["observation"]["revision"]
        == 0
    )


def test_joint_execution_and_checkpoint_continuation():
    from space_env.industrial.session import restore

    w = MissionWorkbench({"profile": "allocation", "max_calls": 4})
    for revision in range(3):
        before = w.observe()["observation"]
        decision = allocation_decision(before)
        selected = {r["id"]: r for r in before["native"]["catalogue"]}
        intents = []
        destinations = []
        for key in decision["action"]["choices"]["@central"]:
            for c in selected.get(key, {}).get("commands", []):
                if c["kind"] == "imaging":
                    intents.append(c["request_id"])
                if c["kind"] == "relay":
                    destinations.append(c["destination_id"])
        assert max(Counter(intents).values(), default=0) <= 1
        assert max(Counter(destinations).values(), default=0) <= 1
        assert w.baseline_step(revision)["feedback"]["accepted"]
    session = w.episode._session
    other = restore(session.checkpoint())
    action = allocation_decision(session.observe())["action"]
    assert other.step(
        action, expected_revision=3, idempotency_key="next"
    ) == session.step(action, expected_revision=3, idempotency_key="next")


@pytest.mark.parametrize(
    "spec",
    [
        {"profile": "allocation", "horizon_sec": 130.0},
        {"profile": "allocation", "release_sec": 40.0},
        {"profile": "allocation", "catalogue_seed": True},
    ],
)
def test_inapplicable_parameters_are_not_silently_ignored(spec):
    with pytest.raises(ValueError):
        compile_mission(spec)
