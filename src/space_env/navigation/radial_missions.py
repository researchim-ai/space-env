"""Constructive radial-loop regression mission for between-grid constraint checks.

The public schedule is an evaluator test, not a difficult mission-planning
benchmark. Targets use separate fixed-step central/RTN RK4 propagation.
"""

from typing import Literal

from pydantic import Field

from space_env.navigation.constrained_control import constrained_orbit_control
from space_env.runtime.schema import StrictModel
from space_env.validation.rtn_reference import integrate_rtn


class RadialExcursionSpec(StrictModel):
    radial_check: Literal["sampled", "envelope"] = "envelope"
    corridor_half_width_m: float = Field(default=1.5, gt=0, le=100, strict=True)


def radial_excursion_mission(configuration=None):
    spec = RadialExcursionSpec.model_validate(
        {} if configuration is None else configuration
    )
    case = constrained_orbit_control(
        {
            "corridor_half_width_m": spec.corridor_half_width_m,
            "radial_envelope": {} if spec.radial_check == "envelope" else None,
        }
    )
    orbit = case["configuration"]["scenario"]["definition"]["orbits"]["a"]
    state = [*orbit["initial"]["r_m"], *orbit["initial"]["v_m_s"]]
    mass = 100.0
    references = []
    for duration, direction in [
        (10.0, (1.0, 0.0, 0.0)),
        (20.0, (-1.0, 0.0, 0.0)),
        (10.0, (1.0, 0.0, 0.0)),
    ]:
        reference = integrate_rtn(
            state,
            mass_kg=mass,
            thrust_n=2.0,
            isp_s=300.0,
            duration_sec=duration,
            horizon_sec=duration,
            direction_rtn=direction,
        )
        references.append(reference)
        state, mass = reference["state_si"], reference["mass_kg"]
    reference = integrate_rtn(
        state,
        mass_kg=mass,
        thrust_n=2.0,
        isp_s=300.0,
        duration_sec=0.0,
        horizon_sec=60.0,
        direction_rtn=(1.0, 0.0, 0.0),
    )
    references.append(reference)
    goal = case["configuration"]["campaign"]["phases"][0]["goal"]["conditions"][0]
    goal.update(
        position_m=reference["state_si"][:3],
        velocity_m_s=reference["state_si"][3:],
        position_tolerance_m=0.001,
        velocity_tolerance_m_s=1e-6,
    )
    limits = case["configuration"]["campaign"]["orbit_constraints"]
    limits["sample_sec"] = 60.0
    case["public_problem"].update(
        target_state_si=reference["state_si"],
        position_tolerance_m=0.001,
        velocity_tolerance_m_s=1e-6,
        constraints=limits.copy(),
        radial_schedule=[
            {"until_sec": 10.0, "action_id": "R+"},
            {"until_sec": 30.0, "action_id": "R-"},
            {"until_sec": 40.0, "action_id": "R+"},
        ],
    )
    case["public_brief"] = (
        "Radial-loop evaluator regression: a proposed public schedule commands R+ for 10 s, R- for 20 s, R+ for 10 s, then coasts to 100 s. Meet the declared independently computed final GCRS state and respect the radial corridor. The schedule may violate the corridor; executing it is a negative control, not a recommendation. The truth evaluator may use either a 60 s sample grid or continuous-interpolant enclosure. No real-world safety certification."
    )
    case["reference"] = {
        "segments": references,
        "scope": "separate fixed-step RK4, shared central gravity constants; synthetic evaluator regression",
    }
    return case


def radial_schedule_policy(observation, problem):
    now = observation["native"]["time_sec"]
    selected = next(
        (r["action_id"] for r in problem["radial_schedule"] if now < r["until_sec"]),
        "wait",
    )
    return {
        "choices": {"@central": [selected]},
        "advance_sec": min(
            problem["pulse_sec"],
            problem["at_sec"] - now,
            observation["control"]["max_decision_sec"],
        ),
    }
