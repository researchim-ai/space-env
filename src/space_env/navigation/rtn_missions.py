"""Sensor-estimated delivery during known RTN maneuvers; no physical goal residuals.

The native task objective remains delivery. Tracking errors/covariance are
separate trainer diagnostics, not an implicit orbital-accuracy mission reward.
"""

import copy
from typing import Literal

from pydantic import Field

from space_env.navigation.task_suite import compile_suite
from space_env.runtime.schema import StrictModel


class RtnNavigationSpec(StrictModel):
    profile: Literal["nominal", "delayed", "blackout", "cancel", "no_contact"] = (
        "nominal"
    )
    seed: int = Field(default=17, ge=0, lt=2**31, strict=True)


def estimated_rtn_mission(configuration=None):
    spec = RtnNavigationSpec.model_validate(
        {} if configuration is None else configuration
    )
    base = copy.deepcopy(compile_suite()[0])
    scenario, task = base["scenario"], base["task"]
    scenario["id"] = "estimated-rtn-" + spec.profile
    task["id"] = scenario["id"]
    definition = scenario["definition"]
    definition["horizon_sec"] = 40.0
    product = definition["operations"]["products"][0]
    product.update(ready_sec=20.0, deadline_sec=35.0)
    task["goal"]["deadline_sec"] = 35.0
    for index, (actor, sensor) in enumerate(task["navigation_sensors"].items()):
        sensor.update(
            cadence_sec=1.0,
            latency_sec=3.0 if spec.profile == "delayed" else 0.5,
            dropout_probability=1.0
            if spec.profile == "blackout"
            else 0.25
            if spec.profile == "delayed"
            else 0.0,
            seed=spec.seed + index,
            force_profile="matched_native",
            continuous_power_w=3.0,
        )
        if actor == "a":
            sensor["control_profile"] = "rtn_finite_burn"
        definition["orbits"][actor]["forces"] = {}
    if spec.profile == "no_contact":
        definition["operations"]["stations"][0]["lat_deg"] = 80.0
    task["actions"].insert(
        0,
        {
            "id": "steer",
            "role": "a",
            "kind": "submit",
            "commands": [
                {
                    "command_id": "steer",
                    "actor_id": "a",
                    "kind": "finite_burn",
                    "duration_sec": 20.0,
                    "burn": {
                        "frame": "RTN",
                        "direction_rtn": [0.0, 1.0, 0.0],
                        "thrust_n": 0.5,
                    },
                }
            ],
        },
    )
    task["actions"].append(
        {"id": "stop", "role": "a", "kind": "cancel_actor", "actor": "a"}
    )
    task["max_decisions"] = 128
    task["model_requirements"]=[{"feature":"rtn_burn_estimation","actors":["a"]}]
    goal = task.pop("goal")
    problem = {
        "burn_sec": 20.0,
        "ready_sec": 20.0,
        "deadline_sec": 35.0,
        "cancel_at_sec": 10.0 if spec.profile == "cancel" else None,
    }
    return {
        "configuration": {
            "scenario": scenario,
            "task": task,
            "campaign": {
                "id": task["id"],
                "phases": [{"id": "delivery", "goal": goal}],
            },
        },
        "public_problem": problem,
        "profile": spec.profile,
        "public_brief": "Deliver ready-data to Ground after t=20 and before t=35 during the declared 0.5 N RTN transverse burn. "
        "Only synthetic sensor-estimated orbits and covariance are available. Execute known maneuver/abort instructions from the public problem. "
        "Navigation quality is evaluated separately by the trainer; this mission does not impose an orbit-element accuracy goal. "
        "Force/mass model is declared; no engine/guidance error, mass uncertainty, attitude or clock errors are simulated.",
    }


def estimated_rtn_policy(observation, problem):
    native = observation["native"]
    now = native["time_sec"]
    action = "wait"
    duration = 1.0
    if now == 0:
        action = "steer"
    elif (
        problem["cancel_at_sec"] is not None
        and abs(now - problem["cancel_at_sec"]) < 1e-9
    ):
        action = "stop"
    elif now < problem["ready_sec"]:
        boundaries = [problem["ready_sec"]]
        if problem["cancel_at_sec"] is not None and problem["cancel_at_sec"] > now:
            boundaries.append(problem["cancel_at_sec"])
        duration = min(t - now for t in boundaries)
    elif any(a["id"] == "deliver" and a["enabled"] for a in native["catalogue"]):
        action = "deliver"
        duration = 2.0
    return {
        "choices": {"@central": [action]},
        "advance_sec": min(duration, observation["control"]["max_decision_sec"]),
    }
