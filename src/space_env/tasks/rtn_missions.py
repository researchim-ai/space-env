"""Finite-duration local orbital steering tasks with independent numerical targets."""

import copy
import json
from functools import lru_cache
from typing import Literal

from pydantic import Field

from space_env.core.relative import rtn_basis
from space_env.reference.elements import elliptic_elements
from space_env.runtime.schema import FiniteScalar, StrictModel
from space_env.simulation.snapshot import canonical_json
from space_env.tasks.orbital_missions import orbital_mission
from space_env.validation.rtn_reference import integrate_rtn

AXES = {
    "along_track_raise": (0.0, 1.0, 0.0),
    "along_track_lower": (0.0, -1.0, 0.0),
    "radial_out": (1.0, 0.0, 0.0),
    "radial_in": (-1.0, 0.0, 0.0),
    "normal_plane_trim": (0.0, 0.0, 1.0),
}


class RtnMissionSpec(StrictModel):
    mission: Literal[
        "along_track_raise",
        "along_track_lower",
        "radial_out",
        "radial_in",
        "normal_plane_trim",
    ] = "along_track_raise"
    thrust_n: FiniteScalar = Field(default=2.0, gt=0, le=2)
    duration_sec: FiniteScalar = Field(default=120.0, ge=10, le=300)
    coast_sec: FiniteScalar = Field(default=120.0, ge=10, le=300)
    propellant_kg: FiniteScalar = Field(default=10.0, ge=0, le=100)


@lru_cache(maxsize=64)
def _reference(state, mass, thrust, duration, horizon, axis):
    return canonical_json(
        integrate_rtn(
            state,
            mass_kg=mass,
            thrust_n=thrust,
            isp_s=300.0,
            duration_sec=duration,
            horizon_sec=horizon,
            direction_rtn=axis,
        )
    )


def rtn_mission(configuration=None):
    spec = RtnMissionSpec.model_validate({} if configuration is None else configuration)
    case = orbital_mission(
        {"mission": "plane_change", "propellant_kg": spec.propellant_kg}
    )
    cfg = case["configuration"]
    definition = cfg["scenario"]["definition"]
    horizon = spec.duration_sec + spec.coast_sec
    definition["horizon_sec"] = horizon
    orbit = definition["orbits"]["a"]
    initial = orbit["initial"]
    axis = AXES[spec.mission]
    reference = json.loads(
        _reference(
            (*initial["r_m"], *initial["v_m_s"]),
            90 + spec.propellant_kg,
            spec.thrust_n,
            spec.duration_sec,
            horizon,
            axis,
        )
    )
    target = elliptic_elements(reference["state_si"])
    task = cfg["task"]
    task["id"] = "rtn-" + spec.mission
    actions = []
    for name, duration, direction in [
        ("steer", spec.duration_sec, axis),
        ("short", spec.duration_sec / 2, axis),
        ("reverse", spec.duration_sec, tuple(-v for v in axis)),
    ]:
        actions.append(
            {
                "id": name,
                "role": "a",
                "kind": "submit",
                "commands": [
                    {
                        "command_id": name,
                        "actor_id": "a",
                        "kind": "finite_burn",
                        "duration_sec": duration,
                        "burn": {
                            "frame": "RTN",
                            "direction_rtn": direction,
                            "thrust_n": spec.thrust_n,
                        },
                    }
                ],
            }
        )
    task["actions"] = actions
    frozen = copy.deepcopy(actions[0])
    frozen["id"] = "frozen"
    direction = rtn_basis(initial["r_m"], initial["v_m_s"]) @ axis
    frozen["commands"][0].update(
        command_id="frozen",
        burn={
            "frame": "GCRS",
            "direction_gcrs": direction.tolist(),
            "thrust_n": spec.thrust_n,
        },
    )
    task["actions"].append(frozen)
    task["actions"].append(
        {"id": "cancel", "role": "a", "kind": "cancel_actor", "actor": "a"}
    )
    task["durations_sec"] = sorted({1.0, spec.duration_sec, spec.coast_sec, horizon})
    cfg["scenario"]["id"] = task["id"]
    cfg["campaign"]["id"] = task["id"]
    goal = cfg["campaign"]["phases"][0]["goal"]
    goal["deadline_sec"] = horizon
    goal["conditions"][0].update(
        at_sec=horizon,
        perigee_radius_m=target["perigee_radius_m"],
        apogee_radius_m=target["apogee_radius_m"],
        normal_gcrs=target["normal_gcrs"],
        radius_tolerance_m=0.5,
        plane_tolerance_deg=1e-5,
        eccentricity_vector_gcrs=target["eccentricity_vector_gcrs"],
        eccentricity_vector_tolerance=1e-7,
    )
    case.update(
        public_problem=spec.model_dump(mode="json"),
        reference=reference,
        public_brief=f"Execute finite RTN steering {spec.mission} with nominal duration {spec.duration_sec} s and thrust {spec.thrust_n} N, then coast {spec.coast_sec} s. "
        f"At t={horizon}, target osculating apsides {target['perigee_radius_m']}/{target['apogee_radius_m']} m within 0.5 m, plane normal {target['normal_gcrs']} within 1e-5 deg, "
        f"eccentricity vector {target['eccentricity_vector_gcrs']} within Euclidean norm 1e-7. "
        "Central Earth gravity, dry mass 90 kg, Isp 300 s, perfect instantaneous RTN pointing; no ADCS/slew or engine power model. "
        f"Initial propellant {spec.propellant_kg} kg. Choose the direction and duration; command cancellation stops actual thrust and fuel use.",
        scope="synthetic central RTN finite-thrust exercises, independent RK4 numerical targets; covariance/EKF not configured by this default recipe; no ADCS or flight calibration",
    )
    case.pop("analytic_plan", None)
    return case


def rtn_mission_policy(observation, problem, *, variant="nominal"):
    spec = RtnMissionSpec.model_validate(problem)
    if variant not in {"nominal", "wait", "reverse", "short", "cancel", "frozen"}:
        raise ValueError("unknown RTN baseline")
    now = observation["native"]["time_sec"]
    selected = "wait"
    if now == 0 and variant != "wait":
        selected = {"reverse": "reverse", "short": "short", "frozen": "frozen"}.get(
            variant, "steer"
        )
    stop = spec.duration_sec / 2
    if variant == "cancel" and abs(now - stop) < 1e-9:
        return {"choices": {"@central": ["cancel"]}, "advance_sec": 1.0}
    horizon = spec.duration_sec + spec.coast_sec
    boundary = stop if variant == "cancel" and now < stop else horizon
    return {
        "choices": {"@central": [selected]},
        "advance_sec": 1.0
        if selected != "wait"
        else min(boundary - now, observation["control"]["max_decision_sec"]),
    }


def rtn_recipe(configuration=None):
    case = rtn_mission(configuration)
    cfg = case["configuration"]
    task = copy.deepcopy(cfg["task"])
    task["goal"] = copy.deepcopy(cfg["campaign"]["phases"][0]["goal"])
    horizon = task["goal"]["deadline_sec"]
    return {
        "id": case["public_problem"]["mission"],
        "family": "finite_rtn_steering",
        "scenario": cfg["scenario"],
        "task": task,
        "reference_steps": [
            {"action_ids": ["steer"], "advance_sec": 1.0},
            {"action_ids": ["wait"], "advance_sec": horizon - 1},
        ],
        "task_text": case["public_brief"],
    }
