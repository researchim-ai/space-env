"""Sampled waits preserve native causality, resources and transactional rollback."""

import copy

import pytest

from examples.modeling.thermal_recovery_study import inputs
from space_env.industrial.adaptive_coverage import (
    AdaptiveAction,
    AdaptiveCoverageSession,
    adaptive_policy,
)
from space_env.industrial.event_wait import EventWaitSpec
from space_env.industrial.session import restore
from space_env.tasks.geodata_adaptive import compile_geo_adaptive


def make(profile="heated", settings=None):
    values = list(inputs(profile))
    values[3]["event_wait"] = settings or {}
    return AdaptiveCoverageSession(compile_geo_adaptive(*values)["configuration"])


def step(session, duration=60):
    return session.step(
        {
            "choices": {"@central": ["wait"]},
            "wait_for_event": True,
            "advance_sec": duration,
        },
        expected_revision=session.revision,
        idempotency_key=str(session.revision),
    )


@pytest.mark.parametrize(
    "value",
    [
        {"max_polls": True},
        {"max_wait_sec": float("nan")},
        {"poll_sec": 0},
        {"max_polls": 513},
    ],
)
def test_invalid_wait_bounds(value):
    with pytest.raises(ValueError):
        EventWaitSpec.model_validate(value)


def test_poll_cannot_be_slower_than_control_tick():
    with pytest.raises(ValueError, match="poll"):
        make(settings={"poll_sec": 2})


def test_opt_in_and_rejected_actions_are_atomic():
    old = AdaptiveCoverageSession(compile_geo_adaptive(*inputs())["configuration"])
    before = old.checkpoint()
    with pytest.raises(ValueError, match="opt-in"):
        step(old)
    assert old.checkpoint() == before
    session = make()
    before = session.checkpoint()
    with pytest.raises(ValueError):
        step(session, 61)
    assert session.checkpoint() == before
    for extra in [
        {"recover_actor": "a"},
        {"request_gap": "p"},
        {"choices": {"@central": ["capture"]}},
    ]:
        with pytest.raises(ValueError):
            AdaptiveAction.model_validate(
                {
                    "choices": {"@central": ["wait"]},
                    "wait_for_event": True,
                    "advance_sec": 2,
                    **extra,
                }
            )


def test_poll_budget_and_restore():
    session = make("overheated", {"max_polls": 1})
    response = step(session)
    assert response["elapsed_sec"] == 1
    assert response["feedback"]["event_wait"]["stop_reason"] == "poll_budget"
    restored = restore(session.checkpoint())
    assert step(restored) == step(session)


def test_fractional_timeout_preserves_physics():
    session = make("overheated")
    # First poll has no discrete changes; stop on the explicitly requested timeout.
    response = step(session, 0.5)
    assert response["elapsed_sec"] == 0.5
    assert response["feedback"]["event_wait"]["stop_reason"] == "timeout"
    assert session.observe()["thermal"]["actors"]["a"]["soc"] < 0.8


def test_multi_poll_projection_failure_rolls_back_everything(monkeypatch):
    session = make("overheated")
    before = session.checkpoint()
    original = session._view

    def fail(runtime, *args, **kwargs):
        if runtime.time_sec >= 2:
            raise ValueError("late projection failed")
        return original(runtime, *args, **kwargs)

    monkeypatch.setattr(session, "_view", fail)
    with pytest.raises(ValueError, match="late projection"):
        step(session)
    monkeypatch.setattr(session, "_view", original)
    assert session.checkpoint() == before


def test_private_fault_only_becomes_public_when_applied():
    from examples.modeling.fleet_monitoring_study import inputs as fleet_inputs

    values = list(fleet_inputs("fault-switch"))
    values[3]["event_wait"] = {}
    values[3]["fleet"]["faults"][0]["at_sec"] = 2.5
    config = compile_geo_adaptive(*values)["configuration"]
    clean = copy.deepcopy(config)
    clean["specification"]["fleet"]["faults"] = []
    session = AdaptiveCoverageSession(config)
    assert session.observe() == AdaptiveCoverageSession(clean).observe()
    for _ in range(5):
        response = step(session)
        if response["feedback"]["event_wait"]["stop_reason"] == "environment_event":
            break
    else:
        pytest.fail("native fault was not observed")
    assert session.observe()["native"]["time_sec"] == 2.5
    assert len(session.observe()["environment_events"]) == 1


def test_failure_after_private_fault_rolls_back_cursor_and_clock(monkeypatch):
    from examples.modeling.fleet_monitoring_study import inputs as fleet_inputs

    values = list(fleet_inputs("fault-switch"))
    values[3]["event_wait"] = {}
    values[3]["fleet"]["faults"][0]["at_sec"] = 0.5
    session = AdaptiveCoverageSession(compile_geo_adaptive(*values)["configuration"])
    before, original = session.checkpoint(), session._view

    def fail(runtime, *args, **kwargs):
        if runtime.time_sec >= 0.5:
            raise ValueError("post-fault projection")
        return original(runtime, *args, **kwargs)

    monkeypatch.setattr(session, "_view", fail)
    with pytest.raises(ValueError, match="post-fault"):
        step(session)
    monkeypatch.setattr(session, "_view", original)
    assert session.checkpoint() == before
    assert step(session)["feedback"]["event_wait"]["stop_reason"] == "environment_event"


def test_public_window_boundary_is_not_crossed():
    values = list(inputs("overheated"))
    values[3]["event_wait"] = {}
    values[3]["revisit"] = {
        "windows": [
            {"id": "early", "release_sec": 0, "deadline_sec": 3.5},
            {"id": "late", "release_sec": 10, "deadline_sec": 45},
        ]
    }
    session = AdaptiveCoverageSession(compile_geo_adaptive(*values)["configuration"])
    for _ in range(10):
        response = step(session)
        if session.metrics()["terminal"]:
            break
    assert session.metrics()["time_sec"] == 3.5
    assert response["feedback"]["event_wait"]["stop_reason"] == "public_boundary"
    assert session.metrics()["failed"]


def test_compact_transport_keeps_wait_contract_addressable():
    from space_env.industrial.compact import CompactTransport, project_public
    from space_env.simulation.snapshot import canonical_json

    session = make()
    public = session.observe()
    projected, refs = project_public(public, CompactTransport(observation_bytes=4096))
    assert len(canonical_json(projected).encode()) <= 4096
    assert "event_wait" in canonical_json(projected)
    assert any(canonical_json(public["event_wait"]) == text for text in refs.values())


def test_compact_episode_preserves_wait_feedback_and_report():
    from space_env.industrial.agent import prepare_training
    from space_env.industrial.workbench import MissionWorkbench, mission_report

    values = list(inputs("overheated"))
    values[3]["event_wait"] = {}
    workbench = MissionWorkbench.from_geographic_case(
        compile_geo_adaptive(*values), transport={"observation_bytes": 4096}
    )
    while not workbench.episode.done:
        response = workbench.baseline_step(workbench.episode.observe()["revision"])
        assert "error" not in response
    record = workbench.record()
    report = mission_report(record)["event_wait"]
    assert report["elapsed_sec"] == 45
    assert report["polls"] == 45
    assert report["calls"] == len(record["events"]) < 45
    assert report["stop_reasons"]["mission_deadline"] == 1
    assert set(prepare_training(record)["rows"]) == {"rl"}


@pytest.mark.parametrize(
    "profile",
    ["heated", "unheated", "reserve", "priority-limited", "no-recovery", "overheated"],
)
def test_paired_control_outcomes_and_native_resource_parity(profile):
    sessions = [
        AdaptiveCoverageSession(
            compile_geo_adaptive(*inputs(profile))["configuration"]
        ),
        make(profile),
    ]
    schedules, calls = [], []
    for session in sessions:
        decisions = []
        count = 0
        while not session.metrics()["terminal"]:
            view = session.observe()
            action = adaptive_policy(view)
            if (
                action.get("recover_actor")
                or action.get("request_gap")
                or action["choices"] != {"@central": ["wait"]}
            ):
                decisions.append((view["native"]["time_sec"], action))
            session.step(
                action,
                expected_revision=session.revision,
                idempotency_key=str(session.revision),
            )
            count += 1
            assert count < 128
        schedules.append(decisions)
        calls.append(count)
    fixed, event = [s.metrics() for s in sessions]
    assert fixed == event
    # Native command identifiers incorporate outer revisions, so compare public choices/times here.
    assert schedules[0] == schedules[1]
    assert calls[1] <= calls[0]
