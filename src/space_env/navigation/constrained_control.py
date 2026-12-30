"""Public-estimate pulse screening against declared budgets and sampled corridor.

This is a bounded numerical screening heuristic, not a continuous-time or
probabilistic safety certificate. Hidden native constraints score only at end.
"""

import math

import numpy as np
from pydantic import Field, model_validator
from scipy.integrate import solve_ivp

from space_env.core.constants import MU_EARTH
from space_env.core.relative import rtn_basis
from space_env.navigation.orbit_control import OrbitControlSpec, estimated_orbit_control
from space_env.reference.covariance import psd_matrix
from space_env.reference.radial_envelope import RadialEnvelopeSettings
from space_env.runtime.schema import StrictModel
from space_env.tasks.orbit_constraints import SampledOrbitConstraints


class GuidanceEnvelope(StrictModel):
    thrust_scale_min: float = Field(default=0.5, gt=0, le=2, strict=True)
    thrust_scale_max: float = Field(default=1.5, gt=0, le=2, strict=True)
    isp_scale_min: float = Field(default=0.8, gt=0, le=2, strict=True)
    max_misalignment_rad: float = Field(default=0.2, ge=0, le=math.pi, strict=True)
    sigma_multiplier: float = Field(default=3.0, ge=0, le=10, strict=True)
    prediction_sample_sec: float = Field(default=5.0, ge=0.5, le=10, strict=True)

    @model_validator(mode="after")
    def ordered(self):
        if not self.thrust_scale_min <= 1.0 <= self.thrust_scale_max:
            raise ValueError("guidance thrust envelope must contain nominal scale 1")
        return self


class ConstrainedControlSpec(StrictModel):
    mission: OrbitControlSpec = Field(default_factory=OrbitControlSpec)
    envelope: GuidanceEnvelope = Field(default_factory=GuidanceEnvelope)
    corridor_half_width_m: float = Field(default=100.0, gt=0, le=10000, strict=True)
    max_propellant_used_kg: float = Field(default=0.12, gt=0, le=10, strict=True)
    max_commanded_impulse_ns: float = Field(default=160.0, gt=0, le=1000, strict=True)
    radial_envelope: RadialEnvelopeSettings | None = None


def constrained_orbit_control(configuration=None):
    spec = ConstrainedControlSpec.model_validate(
        {} if configuration is None else configuration
    )
    error = spec.mission.error
    bounds = spec.envelope
    if not (
        bounds.thrust_scale_min <= error.thrust_scale <= bounds.thrust_scale_max
        and error.isp_scale >= bounds.isp_scale_min
        and np.linalg.norm(error.rotation_vector_rad) <= bounds.max_misalignment_rad
    ):
        raise ValueError(
            "private execution error lies outside declared guidance envelope"
        )
    case = estimated_orbit_control(spec.mission.model_dump(mode="json"))
    orbit = case["configuration"]["scenario"]["definition"]["orbits"]["a"]
    radius = float(np.linalg.norm(orbit["initial"]["r_m"]))
    constraints = SampledOrbitConstraints(
        actor="a",
        min_radius_m=radius - spec.corridor_half_width_m,
        max_radius_m=radius + spec.corridor_half_width_m,
        max_propellant_used_kg=spec.max_propellant_used_kg,
        max_commanded_impulse_ns=spec.max_commanded_impulse_ns,
        radial_envelope=spec.radial_envelope,
    )
    case["configuration"]["campaign"]["orbit_constraints"] = constraints.model_dump(
        mode="json"
    )
    case["public_problem"].update(
        constraints=constraints.model_dump(mode="json"),
        envelope=bounds.model_dump(mode="json"),
        nominal_isp_s=300.0,
    )
    case["public_brief"] += (
        " Respect the declared full-command impulse budget, propellant budget and geocentric-radius corridor. Public command reservations are available; actual mass/radius extrema and constraint residuals are trainer-only at the deadline. Screening is sampled and approximate; abstaining from thrust is not a safety guarantee."
    )
    return case


def _coast_samples(estimate, duration, step):
    count = math.ceil(duration / step)
    times = np.linspace(0.0, duration, count + 1)

    def rhs(t, x):
        r = x[:3]
        return np.r_[x[3:], -MU_EARTH * r / np.linalg.norm(r) ** 3]

    result = solve_ivp(
        rhs,
        (0.0, duration),
        estimate,
        t_eval=times,
        method="DOP853",
        rtol=1e-10,
        atol=1e-7,
    )
    if not result.success or not np.isfinite(result.y).all():
        raise ValueError("public sampled coast prediction failed")
    return times, result.y.T


def screened_orbit_decision(observation, problem):
    """Return command and public-only explanation; never a physical safety claim."""
    limits = SampledOrbitConstraints.model_validate(problem["constraints"])
    envelope = GuidanceEnvelope.model_validate(problem["envelope"])
    now = observation["native"]["time_sec"]
    remaining = problem["at_sec"] - now
    if not 0 < remaining <= 100.0:
        raise ValueError("bounded future guidance endpoint required")
    dt = min(
        problem["pulse_sec"], remaining, observation["control"]["max_decision_sec"]
    )
    if not math.isfinite(dt) or dt <= 0:
        raise ValueError("positive finite guidance interval required")
    nav = observation["native"]["navigation"][limits.actor]
    state = np.asarray(nav["estimate_si"], dtype=float)
    if (
        state.shape != (6,)
        or not np.isfinite(state).all()
        or not 6.4e6 <= np.linalg.norm(state[:3]) <= 1e9
        or np.linalg.norm(state[3:]) > 1e5
    ):
        raise ValueError("finite Earth-exterior public navigation estimate required")
    covariance = psd_matrix(nav["covariance_si"], 6)
    times, path = _coast_samples(state, remaining, envelope.prediction_sample_sec)
    sigma = envelope.sigma_multiplier * (
        math.sqrt(max(0.0, float(np.trace(covariance[:3, :3]))))
        + times * math.sqrt(max(0.0, float(np.trace(covariance[3:, 3:]))))
    )
    mass = problem["nominal_mass_kg"]
    min_mass = mass - limits.max_propellant_used_kg
    if (
        not math.isfinite(mass)
        or not 0 < min_mass <= mass
        or not math.isfinite(problem["nominal_isp_s"])
        or problem["nominal_isp_s"] <= 0
    ):
        raise ValueError("positive public mass and Isp envelope required")
    accounting = observation["guidance_budget"]
    if (
        accounting["actor"] != limits.actor
        or not math.isfinite(accounting["commanded_impulse_ns"])
        or accounting["commanded_impulse_ns"] < 0
    ):
        raise ValueError("invalid public commanded impulse ledger")
    basis = rtn_basis(state[:3], state[3:])
    target = np.asarray(problem["target_state_si"])
    scale = np.array(
        [problem["position_tolerance_m"]] * 3 + [problem["velocity_tolerance_m_s"]] * 3
    )
    if (
        target.shape != (6,)
        or not np.isfinite(target).all()
        or not np.isfinite(scale).all()
        or np.any(scale <= 0)
    ):
        raise ValueError("finite six-state target and positive tolerances required")
    rows = []
    best = None
    for action in observation["native"]["catalogue"]:
        if not action["enabled"]:
            continue
        delta = np.zeros(3)
        requested = 0.0
        force = 0.0
        if action["id"] != "wait":
            commands = action.get("commands", [])
            if (
                len(commands) != 1
                or commands[0]["actor_id"] != limits.actor
                or commands[0]["kind"] != "finite_burn"
                or commands[0]["burn"]["frame"] != "RTN"
                or commands[0]["duration_sec"] != dt
            ):
                continue
            command = commands[0]
            force = command["burn"]["thrust_n"]
            requested = force * command["duration_sec"]
            delta = basis @ np.asarray(command["burn"]["direction_rtn"]) * force / mass
        total = accounting["commanded_impulse_ns"] + requested
        worst_fuel = (
            total
            * envelope.thrust_scale_max
            / (problem["nominal_isp_s"] * envelope.isp_scale_min * 9.80665)
        )
        powered = np.minimum(times, dt)
        position_gain = powered * (times - powered / 2)
        candidate = path.copy()
        candidate[:, :3] += position_gain[:, None] * delta
        candidate[:, 3:] += powered[:, None] * delta
        error_factor = max(
            envelope.thrust_scale_max * mass / min_mass - 1.0,
            1.0 - envelope.thrust_scale_min,
        ) + envelope.thrust_scale_max * mass / min_mass * 2 * math.sin(
            envelope.max_misalignment_rad / 2
        )
        margin = sigma + position_gain * force / mass * error_factor
        radii = np.linalg.norm(candidate[:, :3], axis=1)
        reasons = []
        if total > limits.max_commanded_impulse_ns + 1e-9:
            reasons.append("command_budget")
        if worst_fuel > limits.max_propellant_used_kg + 1e-10:
            reasons.append("worst_case_fuel")
        if np.any(radii - margin < limits.min_radius_m) or np.any(
            radii + margin > limits.max_radius_m
        ):
            reasons.append("sampled_corridor_margin")
        cost = float(np.linalg.norm((candidate[-1] - target) / scale) ** 2)
        rows.append(
            {
                "action_id": action["id"],
                "screened": not reasons,
                "reasons": reasons,
                "cost": cost,
                "reserved_impulse_after_ns": total,
                "worst_case_propellant_kg": worst_fuel,
            }
        )
        if not reasons and (best is None or cost < best[0] - 1e-12):
            best = (cost, action["id"])
    selected = "wait" if best is None else best[1]
    return {
        "action": {"choices": {"@central": [selected]}, "advance_sec": dt},
        "screening": rows,
        "status": "abstain_no_screened_plan"
        if best is None
        else "sampled_plan_selected",
        "scope": "public kinematic/covariance margins and bounded current-pulse execution; not continuous/probabilistic safety certification",
    }


def constrained_orbit_policy(observation, problem):
    return screened_orbit_decision(observation, problem)["action"]
