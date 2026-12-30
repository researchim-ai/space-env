"""Analytic two-body maneuver tasks executed by native dynamic orbit/propulsion.

Targets and reference impulses use vis-viva/plane-rotation formulae, not native
rollouts. Impulsive Earth orbit exercises; no atmospheric entry or low-thrust claim.
"""

import copy
import math
from typing import Literal

from pydantic import Field, model_validator

from space_env.core.constants import MU_EARTH, R_EARTH_EQUATOR
from space_env.runtime import dynamic_reference_scenario
from space_env.runtime.schema import FiniteScalar, StrictModel
from space_env.tasks.modeling_suite import _inputs


class OrbitalMissionSpec(StrictModel):
    mission: Literal[
        "orbit_raise",
        "orbit_lower",
        "circularize",
        "plane_change",
        "apsis_raise",
        "apsis_lower",
        "disposal",
    ] = "orbit_raise"
    initial_altitude_m: FiniteScalar = Field(default=500000.0, ge=250000, le=2000000)
    altitude_change_m: FiniteScalar = Field(default=100000.0, ge=1000, le=500000)
    plane_change_deg: FiniteScalar = Field(default=1.0, ge=0.1, le=3)
    propellant_kg: FiniteScalar = Field(default=10.0, ge=0, le=100)
    coast_after_sec: FiniteScalar = Field(default=120.0, ge=10, le=300)

    @model_validator(mode="after")
    def safe_domain(self):
        if (
            self.mission in {"orbit_lower", "apsis_lower", "circularize"}
            and self.initial_altitude_m - self.altitude_change_m < 200000
        ):
            raise ValueError("lowering exercise target must remain at least 200 km")
        return self


def orbital_plan(configuration=None):
    spec = OrbitalMissionSpec.model_validate(
        {} if configuration is None else configuration
    )
    r1 = R_EARTH_EQUATOR + spec.initial_altitude_m
    r2 = r1 + spec.altitude_change_m
    if spec.mission in {"orbit_lower", "apsis_lower", "circularize"}:
        r2 = r1 - spec.altitude_change_m
    if spec.mission == "disposal":
        r2 = R_EARTH_EQUATOR + 150000.0
    circular = math.sqrt(MU_EARTH / r1)
    initial_velocity = circular
    normal = [0.0, 0.0, 1.0]
    transfer_a = (r1 + r2) / 2
    transfer_v = math.sqrt(MU_EARTH * (2 / r1 - 1 / transfer_a))
    burns = [{"at_sec": 0.0, "delta_v_m_s": [0.0, transfer_v - circular, 0.0]}]
    horizon = spec.coast_after_sec
    rp, ra = min(r1, r2), max(r1, r2)
    if spec.mission in {"orbit_raise", "orbit_lower"}:
        half_period = math.pi * math.sqrt(transfer_a**3 / MU_EARTH)
        arrival_v = math.sqrt(MU_EARTH * (2 / r2 - 1 / transfer_a))
        # At the opposite apsis the tangential unit direction is -Y.
        burns.append(
            {
                "at_sec": half_period,
                "delta_v_m_s": [0.0, -(math.sqrt(MU_EARTH / r2) - arrival_v), 0.0],
            }
        )
        horizon += half_period
        rp = ra = r2
    elif spec.mission == "circularize":
        # Start at apogee of an eccentric orbit, not on the circular baseline.
        initial_velocity = transfer_v
        burns[0]["delta_v_m_s"] = [0.0, circular - transfer_v, 0.0]
        rp = ra = r1
    elif spec.mission == "plane_change":
        angle = math.radians(spec.plane_change_deg)
        burns[0]["delta_v_m_s"] = [
            0.0,
            circular * (math.cos(angle) - 1),
            circular * math.sin(angle),
        ]
        normal = [0.0, -math.sin(angle), math.cos(angle)]
        rp = ra = r1
    return {
        "specification": spec.model_dump(mode="json"),
        "initial_radius_m": r1,
        "initial_velocity_m_s": initial_velocity,
        "burns": burns,
        "horizon_sec": horizon,
        "target_perigee_radius_m": rp,
        "target_apogee_radius_m": ra,
        "target_normal_gcrs": normal,
    }


def orbital_mission(configuration=None):
    plan = orbital_plan(configuration)
    spec = OrbitalMissionSpec.model_validate(plan["specification"])
    original = _inputs()["chemical"]["definition"]
    definition = {
        k: copy.deepcopy(original[k]) for k in ("schema", "eop", "operations", "orbits")
    }
    definition["horizon_sec"] = plan["horizon_sec"]
    orbit = copy.deepcopy(original["orbits"]["a"])
    orbit["initial"].update(
        r_m=[plan["initial_radius_m"], 0.0, 0.0],
        v_m_s=[0.0, plan["initial_velocity_m_s"], 0.0],
    )
    orbit["forces"] = {}
    orbit["integration"].update(max_step_sec=30.0, sample_sec=10.0)
    orbit["propulsion"].update(propellant_kg=spec.propellant_kg, max_impulse_m_s=500.0)
    definition["orbits"] = {"a": orbit}
    ops = definition["operations"]
    ops["products"] = []
    vehicle = copy.deepcopy(ops["vehicles"]["a"])
    vehicle.update(battery_wh=100.0, solar_mode="ideal_sun_tracking")
    ops["vehicles"] = {"a": vehicle}
    ops["outages"] = []
    actions = []
    for index, burn in enumerate(plan["burns"]):
        for suffix, sign in [("", 1), ("-reversed", -1)]:
            name = f"burn-{index}" + suffix
            actions.append(
                {
                    "id": name,
                    "role": "a",
                    "kind": "submit",
                    "commands": [
                        {
                            "command_id": name,
                            "actor_id": "a",
                            "kind": "impulse",
                            "duration_sec": 0.0,
                            "impulse": {
                                "frame": "GCRS",
                                "delta_v_m_s": [sign * v for v in burn["delta_v_m_s"]],
                            },
                        }
                    ],
                }
            )
    goal = {
        "conditions": [
            {
                "id": "target-orbit",
                "kind": "orbit_elements",
                "actor": "a",
                "at_sec": plan["horizon_sec"],
                "perigee_radius_m": plan["target_perigee_radius_m"],
                "apogee_radius_m": plan["target_apogee_radius_m"],
                "normal_gcrs": plan["target_normal_gcrs"],
                "radius_tolerance_m": 25.0,
                "plane_tolerance_deg": 0.001,
            }
        ],
        "deadline_sec": plan["horizon_sec"],
        "limits": {"a": {"min_propellant_kg": 0.0}},
    }
    task = {
        "id": "orbital-" + spec.mission,
        "roles": {"a": {"actors": ["a"]}},
        "actions": actions,
        "max_decision_sec": 3600.0,
        "decision_sec": 1.0,
        "durations_sec": [1.0, 120.0, 3600.0],
        "max_decisions": 64,
        "runtime_audit": "compact",
    }
    return {
        "configuration": {
            "scenario": dynamic_reference_scenario(
                definition, id=task["id"], lineage="analytic-orbital-missions/v1"
            ),
            "task": task,
            "campaign": {
                "id": task["id"],
                "phases": [{"id": "maneuver", "goal": goal}],
            },
        },
        "public_problem": spec.model_dump(mode="json"),
        "public_brief": f"Execute {spec.mission} from the declared ideal GCRS state. At t={plan['horizon_sec']} s require osculating perigee/apogee radii "
        f"{plan['target_perigee_radius_m']}/{plan['target_apogee_radius_m']} m within 25 m and plane normal {plan['target_normal_gcrs']} within 0.001 deg. "
        "Central Earth gravity, ideal impulses with native rocket-equation fuel use. Dry mass 90 kg, specific impulse 300 s, maximum single impulse 500 m/s. "
        "No atmospheric-entry simulation. Public initial parameters: "
        + str(spec.model_dump(mode="json")),
        "analytic_plan": plan,
        "scope": "synthetic analytic two-body maneuver exercises; targets are not native rollouts; no finite burn, atmosphere, docking or flight qualification",
    }


def orbital_mission_policy(observation, problem, *, variant="nominal"):
    if variant not in {"nominal", "wait", "wrong-sign"}:
        raise ValueError("unknown orbital baseline variant")
    plan = orbital_plan(problem)
    now = observation["native"]["time_sec"]
    selected = "wait"
    boundaries = [plan["horizon_sec"]]
    for index, burn in enumerate(plan["burns"]):
        if burn["at_sec"] > now + 1e-8:
            boundaries.append(burn["at_sec"])
        if abs(now - burn["at_sec"]) <= 1e-8 and variant != "wait":
            selected = f"burn-{index}" + (
                "-reversed" if variant == "wrong-sign" else ""
            )
    duration = (
        1.0
        if selected != "wait"
        else min(t - now for t in boundaries if t > now + 1e-9)
    )
    return {
        "choices": {"@central": [selected]},
        "advance_sec": min(duration, observation["control"]["max_decision_sec"]),
    }


def orbital_recipe(configuration=None):
    """Single-task recipe plus labelled reference timetable for catalog tooling."""
    case = orbital_mission(configuration)
    cfg = case["configuration"]
    task = copy.deepcopy(cfg["task"])
    task["goal"] = copy.deepcopy(cfg["campaign"]["phases"][0]["goal"])
    now, steps = 0.0, []
    while now < case["analytic_plan"]["horizon_sec"] - 1e-9:
        action = orbital_mission_policy(
            {"native": {"time_sec": now}, "control": {"max_decision_sec": 3600.0}},
            case["public_problem"],
        )
        steps.append(
            {
                "action_ids": action["choices"]["@central"],
                "advance_sec": action["advance_sec"],
            }
        )
        now += action["advance_sec"]
    return {
        "id": case["public_problem"]["mission"],
        "family": "orbital_maneuver",
        "scenario": cfg["scenario"],
        "task": task,
        "reference_steps": steps,
        "task_text": case["public_brief"],
        "reference_scope": "analytic public-parameter timetable; not an optimal or perturbation-robust controller",
    }
