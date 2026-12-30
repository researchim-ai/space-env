"""Public budgets, conservative screening and terminal-only sampled truth checks."""

import copy
from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from space_env.industrial.campaign import AgentCampaignSession
from space_env.navigation.constrained_control import (
    constrained_orbit_control,
    screened_orbit_decision,
)
from space_env.tasks.campaign import CampaignSpec
from space_env.tasks.orbit_constraints import (
    SampledOrbitConstraints,
    commanded_burn_accounting,
    evaluate_orbit_constraints,
)


def limits(**kwargs):
    return SampledOrbitConstraints(
        actor="a",
        min_radius_m=6999999.0,
        max_radius_m=7000001.0,
        max_propellant_used_kg=1.0,
        max_commanded_impulse_ns=100.0,
        **kwargs,
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"min_radius_m": 0.0},
        {"min_radius_m": 7000001.0},
        {"max_propellant_used_kg": -1.0},
        {"sample_sec": 0.0},
        {"max_commanded_impulse_ns": float("inf")},
    ],
)
def test_invalid_constraints(patch):
    value = limits().model_dump()
    value.update(patch)
    with pytest.raises(ValidationError):
        SampledOrbitConstraints.model_validate(value)


def test_known_command_reservations_ignore_hidden_truth_and_cancel_refund():
    rows = [
        {
            "status": s,
            "command": {
                "actor_id": "a",
                "kind": "finite_burn",
                "duration_sec": 2.0,
                "burn": {"thrust_n": 2.0},
            },
        }
        for s in ("completed", "cancelled", "rejected")
    ]
    runtime = SimpleNamespace(command_status=lambda: copy.deepcopy(rows))
    actual = commanded_burn_accounting(runtime, "a")
    assert actual["commanded_impulse_ns"] == 8.0
    assert actual["accepted_burn_count"] == 2


def test_sampled_history_catches_interior_violation_and_actual_fuel():
    provider = SimpleNamespace(
        model=SimpleNamespace(mass_kg=100.0),
        mass=lambda t: 98.0,
        state=lambda t: np.array(
            [7e6 + 10.0 * np.sin(np.pi * t / 2), 0.0, 0.0, 0.0, 7500.0, 0.0]
        ),
    )
    runtime = SimpleNamespace(
        time_sec=2.0,
        command_status=list,
        _backend=SimpleNamespace(mission=SimpleNamespace(ephemerides={"a": provider})),
    )
    result = evaluate_orbit_constraints(runtime, limits())
    assert result["samples"] == 3 and result["max_radius_at_sec"] == 1.0
    assert result["failures"] == ["sampled_radius_high:a", "propellant_budget:a"]


def test_no_trajectory_constraint_truth_read_before_endpoint(monkeypatch):
    import space_env.tasks.campaign as module

    case = constrained_orbit_control()

    def forbidden(*args, **kwargs):
        raise AssertionError("early privileged constraint evaluation")

    monkeypatch.setattr(module, "evaluate_orbit_constraints", forbidden)
    session = AgentCampaignSession(case["configuration"])
    assert "orbit_constraints" not in session.metrics()
    view = session.observe()
    assert "orbit_constraints" not in view and "goal" not in view["native"]
    session.step(
        screened_orbit_decision(view, case["public_problem"])["action"],
        expected_revision=0,
        idempotency_key="one",
    )
    assert "orbit_constraints" not in session.metrics()


def test_legacy_campaign_omits_optional_constraints():
    case = constrained_orbit_control()
    campaign = case["configuration"]["campaign"]
    campaign.pop("orbit_constraints")
    assert "orbit_constraints" not in CampaignSpec.model_validate(campaign).model_dump()


@pytest.mark.parametrize("patch", [{"actor": "unknown"}, {"sample_sec": 0.01}])
def test_invalid_actor_or_sampling_budget(patch):
    case = constrained_orbit_control()
    case["configuration"]["campaign"]["orbit_constraints"].update(patch)
    with pytest.raises(ValueError):
        AgentCampaignSession(case["configuration"])


def test_sampling_count_budget_rejected_at_setup():
    case = constrained_orbit_control()
    cfg = case["configuration"]
    goal = cfg["campaign"]["phases"][0]["goal"]
    cfg["scenario"]["definition"]["horizon_sec"] = 500.0
    goal["deadline_sec"] = 500.0
    goal["conditions"][0]["at_sec"] = 500.0
    cfg["campaign"]["orbit_constraints"]["sample_sec"] = 0.1
    with pytest.raises(ValueError, match="4097-point"):
        AgentCampaignSession(cfg)


def test_tight_corridor_abstains_without_claiming_safety():
    case = constrained_orbit_control({"corridor_half_width_m": 0.1})
    session = AgentCampaignSession(case["configuration"])
    result = screened_orbit_decision(session.observe(), case["public_problem"])
    assert result["action"]["choices"] == {"@central": ["wait"]}
    assert result["status"] == "abstain_no_screened_plan"
    assert all(
        "sampled_corridor_margin" in row["reasons"] for row in result["screening"]
    )


def test_remaining_impulse_and_worst_case_fuel_filter_commands():
    case = constrained_orbit_control({"max_commanded_impulse_ns": 4.0})
    session = AgentCampaignSession(case["configuration"])
    view = session.observe()
    view["guidance_budget"]["commanded_impulse_ns"] = 4.0
    decision = screened_orbit_decision(view, case["public_problem"])
    assert decision["action"]["choices"] == {"@central": ["wait"]}
    assert all(
        "command_budget" in r["reasons"]
        for r in decision["screening"]
        if r["action_id"] != "wait"
    )
    # Preserve public ledger but tighten the fuel budget instead.
    case["public_problem"]["constraints"]["max_propellant_used_kg"] = 0.001
    view["guidance_budget"]["commanded_impulse_ns"] = 0.0
    decision = screened_orbit_decision(view, case["public_problem"])
    assert all(
        "worst_case_fuel" in r["reasons"]
        for r in decision["screening"]
        if r["action_id"] != "wait"
    )


@pytest.mark.parametrize(
    "error",
    [
        {"thrust_scale": 0.4},
        {"thrust_scale": 1.6},
        {"isp_scale": 0.5},
        {"rotation_vector_rad": [0.3, 0.0, 0.0]},
    ],
)
def test_private_errors_must_fit_declared_envelope(error):
    with pytest.raises(ValueError, match="outside declared"):
        constrained_orbit_control({"mission": {"error": error}})


def test_public_problem_and_initial_ledger_do_not_reveal_actual_execution():
    first = constrained_orbit_control()
    second = constrained_orbit_control({"mission": {"error": {"thrust_scale": 0.6}}})
    assert first["public_problem"] == second["public_problem"]
    assert first["public_brief"] == second["public_brief"]
    a = AgentCampaignSession(first["configuration"])
    b = AgentCampaignSession(second["configuration"])
    assert a.observe()["guidance_budget"] == b.observe()["guidance_budget"]


def test_checkpoint_preserves_command_reservations_and_policy_decisions():
    from space_env.industrial.session import restore

    case = constrained_orbit_control()
    session = AgentCampaignSession(case["configuration"])
    for i in range(3):
        action = screened_orbit_decision(session.observe(), case["public_problem"])[
            "action"
        ]
        session.step(action, expected_revision=i, idempotency_key=str(i))
    other = restore(session.checkpoint())
    assert other.observe() == session.observe()
    for i in range(3, 5):
        action = screened_orbit_decision(session.observe(), case["public_problem"])[
            "action"
        ]
        assert session.step(
            action, expected_revision=i, idempotency_key=str(i)
        ) == other.step(action, expected_revision=i, idempotency_key=str(i))


@pytest.mark.parametrize(
    "name,success,satisfied",
    [
        ("bounded", True, True),
        ("fuel_tight", False, True),
        ("unshielded_fuel", False, False),
        ("corridor_tight", False, True),
        ("unshielded_corridor", False, False),
        ("impulse_tight", False, True),
        ("unshielded_impulse", False, False),
    ],
)
def test_terminal_constraints_and_abstention_cases(name, success, satisfied):
    from examples.modeling.constrained_orbit_study import cases, run

    case, variant = {n: (c, v) for n, c, v in cases()}[name]
    record, diagnostics = run(case, variant=variant)
    assert record["metrics"]["success"] is success
    assert record["metrics"]["orbit_constraints"]["satisfied"] is satisfied
    assert diagnostics["mass_balance_error_kg"] == pytest.approx(0.0, abs=1e-9)
    if name.startswith("unshielded"):
        assert diagnostics["geometric_endpoint_success"]
        assert record["events"][-1]["response"]["reward"] <= -2.0
    elif not success:
        assert record["events"][-1]["response"]["reward"] == -1.0
    if name == "corridor_tight":
        assert diagnostics["abstentions"] == 50
