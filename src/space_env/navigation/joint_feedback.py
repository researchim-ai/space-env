"""Synthetic short-horizon closed-loop pulse tasks with joint observations."""

from typing import Literal

import numpy as np
from pydantic import ConfigDict, Field

from space_env.navigation.joint import JointCartesianEstimate
from space_env.navigation.keepout_missions import keepout_mission
from space_env.runtime.schema import StrictModel
from space_env.validation.rtn_reference import integrate_rtn


class JointFeedbackMissionSpec(StrictModel):
    model_config = ConfigDict(revalidate_instances="always")
    estimate_execution: bool = Field(default=False, strict=True)
    sensor_profile: Literal["nominal", "delayed", "blackout"] | None = None
    profile: Literal[
        "nominal", "underpowered", "overpowered", "delayed", "blackout", "fuel_limited"
    ] = "nominal"
    seed: int = Field(default=17, ge=0, lt=2**31, strict=True)


def joint_feedback_mission(configuration=None):
    spec = JointFeedbackMissionSpec.model_validate(
        {} if configuration is None else configuration
    )
    cfg = keepout_mission({"seed": spec.seed})["configuration"]
    scenario, task, campaign = cfg["scenario"], cfg["task"], cfg["campaign"]
    definition = scenario["definition"]
    horizon = 20.0
    definition["horizon_sec"] = horizon
    factor = (
        0.7
        if spec.profile == "underpowered"
        else (1.3 if spec.profile == "overpowered" else 1.0)
    )
    sensor_profile = spec.sensor_profile or (
        spec.profile if spec.profile in {"delayed", "blackout"} else "nominal"
    )
    definition["orbits"]["a"]["propulsion"]["finite_burn_error"] = {
        "thrust_scale": factor
    }
    initial = definition["orbits"]["a"]["initial"]
    reference = integrate_rtn(
        [*initial["r_m"], *initial["v_m_s"]],
        mass_kg=100.0,
        thrust_n=2.0,
        isp_s=300.0,
        duration_sec=8.0,
        horizon_sec=horizon,
        direction_rtn=(0.0, 1.0, 0.0),
    )
    for actor, sensor in task["navigation_sensors"].items():
        own = definition["orbits"][actor]["initial"]
        bias = np.array([0.02, -0.01, 0.01, 0.001, -0.001, 0.001]) * (
            1 if actor == "a" else -1
        )
        sensor.update(
            initial_estimate_si=(
                np.array([*own["r_m"], *own["v_m_s"]]) + bias
            ).tolist(),
            initial_covariance_si=np.diag([0.0004] * 3 + [0.000025] * 3).tolist(),
            standard_deviation=[0.005] * 3,
            cadence_sec=1.0,
            latency_sec=2.0 if sensor_profile == "delayed" else 0.0,
            dropout_probability=1.0 if sensor_profile == "blackout" else 0.0,
            acceleration_psd_m2_s3=1e-5,
            continuous_power_w=0.0,
            minimum_soc=0.0,
            control_profile="rtn_finite_burn",
        )
    task["actions"] = []
    for index, name in enumerate(("R", "T", "N")):
        for sign in (-1, 1):
            axis = [0.0, 0.0, 0.0]
            axis[index] = float(sign)
            identity = name + ("+" if sign > 0 else "-")
            task["actions"].append(
                {
                    "id": identity,
                    "role": "a",
                    "kind": "submit",
                    "commands": [
                        {
                            "actor_id": "a",
                            "command_id": identity,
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
    goal = campaign["phases"][0]["goal"]
    goal["deadline_sec"] = horizon
    goal["conditions"][0].update(
        at_sec=horizon,
        position_m=reference["state_si"][:3],
        velocity_m_s=reference["state_si"][3:],
        position_tolerance_m=0.25,
        velocity_tolerance_m_s=0.03,
    )
    campaign["orbit_constraints"].update(
        sample_sec=2.0,
        max_commanded_impulse_ns=60.0,
        max_propellant_used_kg=0.003 if spec.profile == "fuel_limited" else 0.03,
    )
    task["id"] = scenario["id"] = campaign["id"] = "joint-pulse-feedback"
    sensors = task["navigation_sensors"]
    marginal = np.asarray(sensors["a"]["initial_covariance_si"])
    prior = JointCartesianEstimate(
        actors=("a", "b"),
        epoch_utc=initial["epoch_utc"],
        at_sec=0.0,
        state_si=sensors["a"]["initial_estimate_si"]
        + sensors["b"]["initial_estimate_si"],
        covariance_si=np.block(
            [[marginal, 0.6 * marginal], [0.6 * marginal, marginal]]
        ).tolist(),
    )
    cfg["prior"] = prior.model_dump(mode="json")
    cfg["settings"] = {
        "horizon_sec": horizon,
        "acceleration_psd_si": (np.eye(6) * 1e-5).tolist(),
    }
    if spec.estimate_execution:
        cfg["execution_estimation"] = {}
    return {
        "configuration": cfg,
        "public_problem": {
            "nominal_burn_sec": 8.0,
            "pulse_sec": 2.0,
            "deadline_sec": horizon,
        },
        "public_brief": "Reach the public endpoint with 2-second RTN pulses using joint estimates, declared propulsion and public command reservations. New sensor packets may change the next pulse. No burn schedule is required by the feedback policy. Nominal open-loop comparator uses 8 seconds of T+ thrust. Native truth and resource constraints are scored only at the endpoint. Screening is sampled and not a physical safety guarantee.",
    }
