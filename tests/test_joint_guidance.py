"""Public-only nonlinear feedback, joint covariance screening and budget guards."""

import copy

import numpy as np
import pytest

from space_env.industrial.joint_campaign import JointCampaignSession
from space_env.navigation.joint_controls import ControlledJointStream, JointControl
from space_env.navigation.joint_feedback import joint_feedback_mission
from space_env.navigation.joint_guidance import forecast_pulse, joint_guidance_decision


@pytest.fixture(scope="module")
def view():
    return JointCampaignSession(joint_feedback_mission()["configuration"]).observe()


def test_forecast_matches_direct_replay_at_endpoint_and_keeps_input_owned(view):
    original = copy.deepcopy(view)
    action = next(a for a in view["control"]["catalogue"] if a["id"] == "T+")
    rows = forecast_pulse(view, action)
    direct = ControlledJointStream(
        view["joint_navigation"]["joint"],
        view["control"]["nominal_propulsion"],
        {
            "horizon_sec": 20.0,
            "acceleration_psd_si": view["control"]["prediction_acceleration_psd_si"],
        },
    )
    actual = direct.receive(
        at_sec=20.0,
        packets=[],
        controls=[
            {
                "actor": "a",
                "command_id": "pulse",
                "kind": "finite_burn",
                "start_sec": 0.0,
                "end_sec": 2.0,
                "frame": "RTN",
                "direction": [0.0, 1.0, 0.0],
                "thrust_n": 2.0,
            }
        ],
    )
    np.testing.assert_allclose(
        rows[-1].state_si, actual["joint"]["state_si"], atol=1e-7, rtol=1e-12
    )
    np.testing.assert_allclose(
        rows[-1].covariance_si, actual["joint"]["covariance_si"], atol=1e-8, rtol=1e-8
    )
    assert rows[-1].at_sec == 20.0 and any(row.at_sec == 2.0 for row in rows)
    assert view == original


def test_decision_uses_no_executor_and_is_repeatable(view):
    before = copy.deepcopy(view)
    a = joint_guidance_decision(view)
    assert a == joint_guidance_decision(copy.deepcopy(view))
    assert view == before and a["action"]["choices"]["@central"] == ["T+"]
    assert len(a["screening"]) == 7


def test_changed_public_target_changes_direction(view):
    altered = copy.deepcopy(view)
    idle = next(a for a in view["control"]["catalogue"] if a["id"] == "wait")
    coast = forecast_pulse(view, idle)[-1]
    target = altered["mission"]["conditions"][0]
    target.update(
        position_m=list(coast.state_si[:3]), velocity_m_s=list(coast.state_si[3:6])
    )
    assert joint_guidance_decision(altered)["action"]["choices"]["@central"] == ["wait"]


def test_full_cross_covariance_changes_keepout_screen(view):
    values = []
    for rho in (0.9, -0.9):
        v = copy.deepcopy(view)
        v["mission"]["deadline_sec"] = 2.0
        v["mission"]["conditions"][0]["at_sec"] = 2.0
        x = np.array(v["joint_navigation"]["joint"]["state_si"])
        x[6:9] = x[:3] + [0.0, 20.0, 0.0]
        x[9:] = x[3:6]
        marginal = np.diag([4.0] * 3 + [0.0001] * 3)
        p = np.block([[marginal, rho * marginal], [rho * marginal, marginal]])
        v["joint_navigation"]["joint"].update(
            state_si=x.tolist(), covariance_si=p.tolist()
        )
        v["control"]["prediction_acceleration_psd_si"] = np.zeros((6, 6)).tolist()
        values.append(joint_guidance_decision(v))
    low = next(c for c in values[0]["screening"] if c["action_id"] == "wait")
    high = next(c for c in values[1]["screening"] if c["action_id"] == "wait")
    assert low["screened"] and "sampled_relative_margin" in high["reasons"]
    assert values[1]["status"] == "abstain_no_screened_plan"


def test_reservation_guard_has_no_cancellation_refund(view):
    v = copy.deepcopy(view)
    v["guidance_budget"]["commanded_impulse_ns"] = v["mission"]["constraints"][
        "max_commanded_impulse_ns"
    ]
    result = joint_guidance_decision(v)
    assert all(
        "command_budget" in r["reasons"]
        for r in result["screening"]
        if r["action_id"] != "wait"
    )


def test_fuel_screening_abstains_without_claiming_safe_wait(view):
    v = copy.deepcopy(view)
    v["mission"]["constraints"]["max_propellant_used_kg"] = 1e-9
    result = joint_guidance_decision(v)
    assert result["action"]["choices"]["@central"] == ["wait"]
    assert all(
        "engineering_fuel_bound" in r["reasons"]
        for r in result["screening"]
        if r["action_id"] != "wait"
    )
    assert "not certified safe" in result["scope"]


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("clock", "clock"),
        ("active", "idle pulse"),
        ("covariance", "positive semidefinite"),
        ("budget", "budget"),
        ("target", "one absolute"),
        ("horizon", "applicability"),
        ("samples", "sample budget"),
    ],
)
def test_invalid_or_unsupported_public_inputs_rejected(view, mutation, reason):
    v = copy.deepcopy(view)
    settings = {}
    if mutation == "clock":
        v["joint_navigation"]["joint"]["at_sec"] = 1.0
    elif mutation == "active":
        v["known_controls"] = [
            JointControl(
                actor="a",
                command_id="running",
                kind="finite_burn",
                start_sec=0.0,
                end_sec=4.0,
                frame="RTN",
                direction=(0.0, 1.0, 0.0),
                thrust_n=2.0,
            ).model_dump(mode="json")
        ]
    elif mutation == "covariance":
        v["joint_navigation"]["joint"]["covariance_si"][0][0] = -1.0
    elif mutation == "budget":
        v["guidance_budget"]["actor"] = "b"
    elif mutation == "target":
        v["mission"]["conditions"] = []
    elif mutation == "horizon":
        v["mission"]["deadline_sec"] = 200.0
        v["mission"]["conditions"][0]["at_sec"] = 200.0
    else:
        settings = {"sample_sec": 0.1}
    with pytest.raises(ValueError, match=reason):
        joint_guidance_decision(v, settings)


def test_required_command_is_part_of_one_pulse_plan_screening(view):
    v = copy.deepcopy(view)
    v["mission"]["conditions"][0]["require_command"] = True
    result = joint_guidance_decision(v)
    idle = next(r for r in result["screening"] if r["action_id"] == "wait")
    assert "required_command_missing" in idle["reasons"]


def test_dense_prediction_bad_times_fail_without_mutating_stream(view):
    stream = ControlledJointStream(
        view["joint_navigation"]["joint"], view["control"]["nominal_propulsion"]
    )
    before = stream.checkpoint()
    with pytest.raises(ValueError, match="sample times"):
        stream._integrate(
            stream._prior, 2.0, stream._nominal_masses, {}, sample_times=[3.0]
        )
    assert stream.checkpoint() == before


def test_no_propellant_rejects_pulses_but_keeps_coast(view):
    v = copy.deepcopy(view)
    v["joint_navigation"]["nominal_mass_kg"]["a"] = v["control"]["nominal_propulsion"][
        "a"
    ]["dry_mass_kg"]
    result = joint_guidance_decision(v)
    assert result["action"]["choices"]["@central"] == ["wait"]
    assert all(
        r["reasons"] == ["prediction_failed"]
        for r in result["screening"]
        if r["action_id"] != "wait"
    )


def test_bad_hardware_candidate_does_not_crash_other_forecasts(view):
    v = copy.deepcopy(view)
    pulse = next(a for a in v["control"]["catalogue"] if a["id"] == "T+")
    pulse["commands"][0]["burn"]["thrust_n"] = 5.0
    result = joint_guidance_decision(v)
    bad = next(r for r in result["screening"] if r["action_id"] == "T+")
    assert not bad["screened"] and bad["reasons"] == ["prediction_failed"]
    assert bad["cost"] is None
