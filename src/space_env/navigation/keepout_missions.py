"""Two-spacecraft central-orbit close approach and public-estimate avoidance.

A maneuvers, B independently coasts. Terminal evaluator owns both truth paths;
central policy sees only their sensor estimates. Not distributed fleet control.
"""

from typing import Literal

import numpy as np
from pydantic import Field

from space_env.core.relative import rtn_basis
from space_env.navigation.constrained_control import constrained_orbit_control
from space_env.navigation.joint import unknown_relative_covariance_bound
from space_env.reference.execution import FiniteBurnError
from space_env.runtime.schema import StrictModel
from space_env.validation.rtn_reference import integrate_rtn


class KeepoutMissionSpec(StrictModel):
    miss_distance_m: float = Field(default=5.0, ge=0, le=100, strict=True)
    required_distance_m: float = Field(default=10.0, gt=0, le=100, strict=True)
    sensor_profile: Literal["nominal", "delayed"] = "nominal"
    error: FiniteBurnError = Field(default_factory=FiniteBurnError)
    seed: int = Field(default=17, ge=0, lt=2**31, strict=True)


def keepout_mission(configuration=None):
    spec = KeepoutMissionSpec.model_validate(
        {} if configuration is None else configuration
    )
    case = constrained_orbit_control(
        {
            "mission": {
                "sensor_profile": spec.sensor_profile,
                "error": spec.error.model_dump(mode="json"),
                "seed": spec.seed,
            },
            "radial_envelope": {},
        }
    )
    cfg = case["configuration"]
    definition = cfg["scenario"]["definition"]
    initial = definition["orbits"]["a"]["initial"]
    b = definition["orbits"]["b"]["initial"]
    b["r_m"] = (
        np.asarray(initial["r_m"]) + np.array([0.0, spec.miss_distance_m, 100.0])
    ).tolist()
    b["v_m_s"] = (np.asarray(initial["v_m_s"]) + np.array([0.0, 0.0, -2.0])).tolist()
    for actor, sensor in cfg["task"]["navigation_sensors"].items():
        own = definition["orbits"][actor]["initial"]
        bias = (
            [2.0, -1.0, 0.5, 0.02, -0.01, 0.01]
            if actor == "a"
            else [-1.0, 2.0, -0.5, -0.01, 0.02, -0.01]
        )
        sensor["initial_estimate_si"] = (
            np.array([*own["r_m"], *own["v_m_s"]]) + bias
        ).tolist()
    reference = integrate_rtn(
        [*initial["r_m"], *initial["v_m_s"]],
        mass_kg=100.0,
        thrust_n=2.0,
        isp_s=300.0,
        duration_sec=0.0,
        horizon_sec=100.0,
        direction_rtn=(1.0, 0.0, 0.0),
    )
    goal = cfg["campaign"]["phases"][0]["goal"]["conditions"][0]
    goal.update(
        position_m=reference["state_si"][:3],
        velocity_m_s=reference["state_si"][3:],
        position_tolerance_m=30.0,
        velocity_tolerance_m_s=0.3,
        require_command=False,
    )
    constraints = cfg["campaign"]["orbit_constraints"]
    constraints["sample_sec"] = 60.0
    constraints["keepout_pairs"] = [
        {"actors": ["a", "b"], "min_distance_m": spec.required_distance_m}
    ]
    cfg["task"]["id"] = cfg["scenario"]["id"] = cfg["campaign"]["id"] = (
        "sensor-pair-keepout"
    )
    case["public_problem"].pop("nominal_burn_sec", None)
    case["public_problem"].update(
        target_state_si=reference["state_si"],
        position_tolerance_m=30.0,
        velocity_tolerance_m_s=0.3,
        constraints=constraints.copy(),
        avoid_until_sec=10.0,
        required_distance_m=spec.required_distance_m,
        uncertainty_multiplier=3.0,
        controlled_actor="a",
        reference_actor="b",
    )
    case["public_brief"] = (
        "Maintain at least the declared point-separation distance between spacecraft a and b throughout the stored trajectory, while ending within 30 m and 0.3 m/s of a nominal coast at t=100. Both independently propagated spacecraft have noisy Cartesian sensors. A may use RTN pulses; B coasts. Use the public estimates and catalogue, not true closest approach. The baseline avoidance window is the first 10 seconds. Fixed engine errors may apply. Native same-clock cubic geometry is evaluated only at the endpoint; no contact dynamics, collision probability or continuous physical error guarantee."
    )
    case["reference"] = reference
    return case


def estimated_approach(observation, problem):
    """Straight-line TCA; marginal-P upper bound for unknown correlations."""
    now = observation["native"]["time_sec"]
    remaining = problem["at_sec"] - now
    if not 0 < remaining <= 100.0:
        raise ValueError("positive bounded approach lookahead required")
    own = observation["native"]["navigation"][problem["controlled_actor"]]
    other = observation["native"]["navigation"][problem["reference_actor"]]
    x = np.asarray(own["estimate_si"])
    y = np.asarray(other["estimate_si"])
    if (
        x.shape != (6,)
        or y.shape != (6,)
        or not np.isfinite(x).all()
        or not np.isfinite(y).all()
    ):
        raise ValueError("finite public spacecraft estimates required")
    if any(
        not 6.4e6 <= np.linalg.norm(value[:3]) <= 1e9 or np.linalg.norm(value[3:]) > 1e5
        for value in (x, y)
    ):
        raise ValueError("public approach estimate outside Earth-orbit applicability")
    relative = y - x
    speed_squared = float(relative[3:] @ relative[3:])
    tca = (
        0.0
        if speed_squared == 0.0
        else float(
            np.clip(-relative[:3] @ relative[3:] / speed_squared, 0.0, remaining)
        )
    )
    miss = float(np.linalg.norm(relative[:3] + tca * relative[3:]))
    p = unknown_relative_covariance_bound(
        own["covariance_si"], other["covariance_si"]
    )
    margin = problem["uncertainty_multiplier"] * (
        np.sqrt(max(0.0, float(np.trace(p[:3, :3]))))
        + tca * np.sqrt(max(0.0, float(np.trace(p[3:, 3:]))))
    )
    return {
        "predicted_tca_in_sec": tca,
        "predicted_distance_m": miss,
        "heuristic_margin_m": float(margin),
        "relative_state_si": relative.tolist(),
        "covariance_assumption": "unknown cross-covariance: 2(Pa+Pb) matrix upper bound",
        "scope": "public straight-line estimate with a conservative marginal-covariance bound; no joint posterior, nonlinear uncertainty or collision probability",
    }


def keepout_policy(observation, problem, *, variant="avoid"):
    if variant not in {"avoid", "coast"}:
        raise ValueError("unknown keepout policy")
    now = observation["native"]["time_sec"]
    remaining = problem["at_sec"] - now
    if remaining <= 0:
        raise ValueError("keepout endpoint already reached")
    selected = "wait"
    if variant == "avoid" and now < problem["avoid_until_sec"]:
        approach = estimated_approach(observation, problem)
        if (
            approach["predicted_distance_m"] - approach["heuristic_margin_m"]
            < problem["required_distance_m"]
        ):
            own = observation["native"]["navigation"][problem["controlled_actor"]][
                "estimate_si"
            ]
            normal = rtn_basis(own[:3], own[3:])[:, 2]
            sign = float(np.dot(approach["relative_state_si"][:3], normal))
            selected = "N-" if sign > 0 else "N+"
    return {
        "choices": {"@central": [selected]},
        "advance_sec": min(
            problem["pulse_sec"], remaining, observation["control"]["max_decision_sec"]
        ),
    }
