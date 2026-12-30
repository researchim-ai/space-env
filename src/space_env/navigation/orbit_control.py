"""Public-estimate pulse guidance with trainer-only native orbital endpoint scoring.

The baseline uses central-gravity coast prediction and a local pulse-response
approximation. It does not identify engine biases or certify a safe trajectory.
"""

from typing import Literal

import numpy as np
from pydantic import Field
from scipy.integrate import solve_ivp

from space_env.core.constants import MU_EARTH
from space_env.core.relative import rtn_basis
from space_env.navigation.execution_missions import execution_rtn_mission
from space_env.reference.execution import FiniteBurnError
from space_env.runtime.schema import StrictModel
from space_env.validation.rtn_reference import integrate_rtn


class OrbitControlSpec(StrictModel):
    sensor_profile: Literal["nominal", "delayed", "blackout"] = "nominal"
    error: FiniteBurnError = Field(default_factory=FiniteBurnError)
    seed: int = Field(default=17, ge=0, lt=2**31, strict=True)


def estimated_orbit_control(configuration=None):
    spec = OrbitControlSpec.model_validate(
        {} if configuration is None else configuration
    )
    case = execution_rtn_mission(
        {
            "sensor_profile": spec.sensor_profile,
            "error": spec.error.model_dump(mode="json"),
            "seed": spec.seed,
        }
    )
    cfg = case["configuration"]
    scenario = cfg["scenario"]
    definition = scenario["definition"]
    horizon = 100.0
    definition["horizon_sec"] = horizon
    definition["operations"]["products"] = []
    # Command catalogue is limited to 2 N; actual scales up to 2 remain inside
    # this actor's explicitly declared 4 N hardware envelope.
    definition["orbits"]["a"]["propulsion"]["max_thrust_n"] = 4.0
    initial = definition["orbits"]["a"]["initial"]
    state = [*initial["r_m"], *initial["v_m_s"]]
    reference = integrate_rtn(
        state,
        mass_kg=100.0,
        thrust_n=2.0,
        isp_s=300.0,
        duration_sec=20.0,
        horizon_sec=horizon,
        direction_rtn=(0.0, 1.0, 0.0),
    )
    target = reference["state_si"]
    task = cfg["task"]
    task["id"] = scenario["id"] = "estimated-orbit-pulse-control"
    task["max_decision_sec"] = task["decision_sec"] = 2.0
    task["durations_sec"] = [2.0]
    task["max_decisions"] = 64
    task["actions"] = []
    for index, name in enumerate(("R", "T", "N")):
        for sign in (-1, 1):
            axis = [0.0, 0.0, 0.0]
            axis[index] = float(sign)
            action_id = name + ("+" if sign > 0 else "-")
            task["actions"].append(
                {
                    "id": action_id,
                    "role": "a",
                    "kind": "submit",
                    "commands": [
                        {
                            "command_id": action_id,
                            "actor_id": "a",
                            "kind": "finite_burn",
                            "duration_sec": 2.0,
                            "burn": {
                                "frame": "RTN",
                                "direction_rtn": axis,
                                "thrust_n": 2.0,
                            },
                        }
                    ],
                }
            )
    for actor, sensor in task["navigation_sensors"].items():
        own_initial = definition["orbits"][actor]["initial"]
        sensor["initial_estimate_si"] = (
            np.asarray([*own_initial["r_m"], *own_initial["v_m_s"]])
            + np.array([2.0, -1.0, 0.5, 0.02, -0.01, 0.01])
        ).tolist()
        sensor["initial_covariance_si"] = np.diag(
            [4.0, 4.0, 4.0, 0.01, 0.01, 0.01]
        ).tolist()
        sensor["standard_deviation"] = [0.05, 0.05, 0.05]
        sensor["cadence_sec"] = 1.0
        # Explicit declared process noise: a nominal six-state filter must not
        # become arbitrarily confident while actual thrust can be mismatched.
        sensor["acceleration_psd_m2_s3"] = 1e-4
        sensor["dropout_probability"] = (
            1.0 if spec.sensor_profile == "blackout" else 0.0
        )
    cfg["campaign"] = {
        "id": task["id"],
        "sensor_orbit_evaluation": True,
        "phases": [
            {
                "id": "orbital-endpoint",
                "goal": {
                    "deadline_sec": horizon,
                    "conditions": [
                        {
                            "id": "target-state",
                            "kind": "orbit_state",
                            "actor": "a",
                            "at_sec": horizon,
                            "position_m": target[:3],
                            "velocity_m_s": target[3:],
                            "position_tolerance_m": 2.0,
                            "velocity_tolerance_m_s": 0.06,
                        }
                    ],
                },
            }
        ],
    }
    case["public_problem"] = {
        "at_sec": horizon,
        "target_state_si": target,
        "position_tolerance_m": 2.0,
        "velocity_tolerance_m_s": 0.06,
        "nominal_mass_kg": 100.0,
        "pulse_sec": 2.0,
        "nominal_burn_sec": 20.0,
    }
    case["public_brief"] = (
        "Reach the declared GCRS state at t=100 s using 2-second RTN pulses. Only sensor estimates and known commands are visible. Actual thrust, Isp and alignment may differ. Native truth scores the terminal endpoint only; intermediate physical goal residuals are not published. Central Earth gravity; ideal state-following RTN guidance with fixed offsets, no ADCS dynamics."
    )
    case["reference"] = reference
    return case


def coast_endpoint(state, duration):
    x = np.asarray(state, dtype=float)
    if (
        x.shape != (6,)
        or not np.isfinite(x).all()
        or not np.isfinite(duration)
        or not 0 <= duration <= 100.0
    ):
        raise ValueError("bounded finite public coast state/duration required")
    if np.linalg.norm(x[:3]) < 6.4e6:
        raise ValueError("coast predictor requires an Earth-exterior state")
    if duration == 0:
        return x.copy()

    def rhs(t, y):
        r = y[:3]
        return np.r_[y[3:], -MU_EARTH * r / np.linalg.norm(r) ** 3]

    result = solve_ivp(rhs, (0.0, duration), x, method="DOP853", rtol=1e-10, atol=1e-7)
    if not result.success or not np.isfinite(result.y[:, -1]).all():
        raise ValueError("public coast predictor failed")
    return result.y[:, -1]


def orbit_control_policy(observation, problem, *, variant="feedback"):
    if variant not in {"feedback", "open_loop", "wait", "reverse"}:
        raise ValueError("unknown orbit control baseline")
    now = observation["native"]["time_sec"]
    remaining = problem["at_sec"] - now
    duration = min(
        problem["pulse_sec"], remaining, observation["control"]["max_decision_sec"]
    )
    if duration <= 0:
        raise ValueError("orbital control endpoint already reached")
    selected = "wait"
    if variant in {"open_loop", "reverse"}:
        if now < problem["nominal_burn_sec"]:
            selected = "T+" if variant == "open_loop" else "T-"
    elif variant == "feedback":
        nav = observation["native"]["navigation"]["a"]
        estimate = np.asarray(nav["estimate_si"])
        endpoint = coast_endpoint(estimate, remaining)
        target = np.asarray(problem["target_state_si"])
        scale = np.array(
            [problem["position_tolerance_m"]] * 3
            + [problem["velocity_tolerance_m_s"]] * 3
        )
        best = np.linalg.norm((endpoint - target) / scale) ** 2
        basis = rtn_basis(estimate[:3], estimate[3:])
        for action in observation["native"]["catalogue"]:
            if not action["enabled"] or action["id"] == "wait":
                continue
            command = action["commands"][0]
            impulse = (
                basis
                @ np.asarray(command["burn"]["direction_rtn"])
                * command["burn"]["thrust_n"]
                * duration
                / problem["nominal_mass_kg"]
            )
            candidate = endpoint + np.r_[(remaining - duration / 2) * impulse, impulse]
            cost = np.linalg.norm((candidate - target) / scale) ** 2
            if cost < best - 1e-12:
                selected, best = action["id"], cost
    return {"choices": {"@central": [selected]}, "advance_sec": duration}
