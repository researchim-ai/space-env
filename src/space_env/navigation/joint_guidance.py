"""Public-only receding-horizon pulse selection with sampled constraint margins.

Exact declared nonlinear nominal coast/thrust and joint variational prediction;
screening margins are engineering heuristics, not coverage or safety proofs.
"""

from __future__ import annotations

import math

import numpy as np
from pydantic import ConfigDict, Field

from space_env.core.propulsion import G0_M_S2
from space_env.navigation.execution_estimate import (
    ExecutionControlledJointStream,
    ExecutionJointEstimate,
)
from space_env.navigation.joint import JointCartesianEstimate
from space_env.navigation.joint_controls import ControlledJointStream, JointControl
from space_env.reference.time import Epoch
from space_env.runtime.schema import StrictModel
from space_env.tasks.goals import OrbitGoal
from space_env.tasks.orbit_constraints import SampledOrbitConstraints


class JointGuidanceSettings(StrictModel):
    model_config = ConfigDict(revalidate_instances="always")
    sample_sec: float = Field(default=2.0, ge=0.1, le=10, strict=True)
    max_horizon_sec: float = Field(default=120.0, gt=0, le=120, strict=True)
    sigma_multiplier: float = Field(default=3.0, ge=0, le=10, strict=True)
    thrust_scale_max: float = Field(default=1.5, ge=1, le=2, strict=True)
    thrust_scale_min: float = Field(default=0.5, gt=0, le=1, strict=True)
    isp_scale_min: float = Field(default=0.8, gt=0, le=1, strict=True)
    execution_angle_rad: float = Field(default=0.05, ge=0, le=0.5, strict=True)


def forecast_pulse(view, action, *, sample_sec=2.0):
    """Read public posterior, known propulsion and Q; never query an executor.

    Requires an idle pulse boundary. UTC is rebased to the current estimate
    epoch, and the two-body dynamics are autonomous. Returns relative clocks.
    """
    now, deadline = view["time_sec"], view["mission"]["deadline_sec"]
    horizon = deadline - now
    if (
        not np.isfinite(horizon)
        or not 0 < horizon <= 120
        or not np.isfinite(sample_sec)
        or sample_sec < 0.1
    ):
        raise ValueError("bounded positive guidance horizon/sample step required")
    count = math.ceil(horizon / sample_sec)
    if count > 126:
        raise ValueError("guidance sample budget exceeded")
    posterior = JointCartesianEstimate.model_validate(view["joint_navigation"]["joint"])
    if posterior.at_sec != now:
        raise ValueError("guidance posterior clock mismatch")
    for raw in view["known_controls"]:
        control = JointControl.model_validate(raw)
        if control.kind == "finite_burn" and control.end_sec > now:
            raise ValueError("guidance requires idle pulse boundaries for both actors")
    rebased = posterior.model_dump(mode="json")
    rebased.update(
        at_sec=0.0, epoch_utc=Epoch.utc(posterior.epoch_utc).shifted(now).iso()
    )
    prop = {}
    for actor in posterior.actors:
        prop[actor] = {
            **view["control"]["nominal_propulsion"][actor],
            "initial_mass_kg": view["joint_navigation"]["nominal_mass_kg"][actor],
        }
    stream_settings = {
        "horizon_sec": horizon,
        "acceleration_psd_si": view["control"]["prediction_acceleration_psd_si"],
    }
    execution = view["joint_navigation"].get("execution_estimate")
    if execution is not None:
        augmented = ExecutionJointEstimate.model_validate(execution["posterior"])
        if augmented.navigation() != posterior:
            raise ValueError("execution posterior/navigation marginal mismatch")
        initial = augmented.model_dump(mode="json")
        initial.update(at_sec=0.0, epoch_utc=rebased["epoch_utc"])
        stream = ExecutionControlledJointStream(
            rebased,
            prop,
            stream_settings,
            view["control"]["execution_estimation"],
            initial,
        )
    else:
        stream = ControlledJointStream(
            rebased,
            prop,
            stream_settings,
        )
    pulse = None
    if action["id"] != "wait":
        if action["kind"] != "submit" or len(action.get("commands", [])) != 1:
            raise ValueError("guidance forecast requires wait or one finite pulse")
        command = action["commands"][0]
        if (
            command["kind"] != "finite_burn"
            or not 0 < command["duration_sec"] <= horizon
        ):
            raise ValueError("bounded finite pulse required")
        burn = command["burn"]
        pulse = JointControl(
            actor=command["actor_id"],
            command_id="forecast",
            kind="finite_burn",
            start_sec=0.0,
            end_sec=command["duration_sec"],
            frame=burn["frame"],
            thrust_n=burn["thrust_n"],
            direction=burn["direction_rtn"]
            if burn["frame"] == "RTN"
            else burn["direction_gcrs"],
        )
        if (
            pulse.actor not in prop
            or pulse.thrust_n > prop[pulse.actor]["max_thrust_n"]
        ):
            raise ValueError("forecast pulse outside declared actor/hardware profile")
    times = {0.0, horizon, *[min(i * sample_sec, horizon) for i in range(1, count + 1)]}
    if pulse is not None:
        times.add(pulse.end_sec)
    prior, masses = (
        stream._initial_state(),
        {a: p.initial_mass_kg for a, p in stream._propulsion.items()},
    )
    rows = [prior]
    cuts = (
        [pulse.end_sec, horizon]
        if pulse is not None and pulse.end_sec < horizon
        else [horizon]
    )
    for end in cuts:
        clocks = sorted(t for t in times if prior.at_sec < t <= end)
        active = (
            {}
            if pulse is None or prior.at_sec >= pulse.end_sec
            else {pulse.actor: pulse}
        )
        prior, masses, samples = stream._integrate(
            prior, end, masses, active, sample_times=clocks
        )
        rows.extend(samples)
    return rows


def joint_guidance_decision(view, settings=None):
    options = JointGuidanceSettings.model_validate({} if settings is None else settings)
    conditions = view["mission"]["conditions"]
    if len(conditions) != 1 or conditions[0]["kind"] != "orbit_state":
        raise ValueError("joint guidance supports one absolute orbit-state target")
    goal = OrbitGoal.model_validate(conditions[0])
    remaining = view["mission"]["deadline_sec"] - view["time_sec"]
    if (
        not 0 < remaining <= options.max_horizon_sec
        or goal.at_sec != view["mission"]["deadline_sec"]
    ):
        raise ValueError("guidance endpoint outside declared forecast applicability")
    dt = min(
        view["control"]["decision_sec"], remaining, view["control"]["max_decision_sec"]
    )
    allowed_durations = view["control"]["durations_sec"]
    if allowed_durations and dt not in allowed_durations:
        raise ValueError("guidance step outside declared duration catalogue")
    prior = JointCartesianEstimate.model_validate(view["joint_navigation"]["joint"])
    if goal.actor not in prior.actors:
        raise ValueError("guidance target actor not in joint posterior")
    limits_raw = view["mission"]["constraints"]
    if limits_raw is None:
        raise ValueError("joint guidance requires explicit sampled mission limits")
    limits = SampledOrbitConstraints.model_validate(limits_raw)
    budget = view["guidance_budget"]
    if (
        limits.actor != goal.actor
        or budget["actor"] != goal.actor
        or not np.isfinite(budget["commanded_impulse_ns"])
        or budget["commanded_impulse_ns"] < 0
    ):
        raise ValueError("guidance actor/budget mismatch")
    target = np.asarray([*goal.position_m, *goal.velocity_m_s])
    scale = np.asarray(
        [goal.position_tolerance_m] * 3 + [goal.velocity_tolerance_m_s] * 3
    )
    offset = 6 * prior.actors.index(goal.actor)
    actor_prop = view["control"]["nominal_propulsion"][goal.actor]
    candidates = []
    best = None
    catalogue = view["control"]["catalogue"]
    if (
        len(catalogue) > 32
        or sum(a["id"] == "wait" for a in catalogue) != 1
        or len({a["id"] for a in catalogue}) != len(catalogue)
    ):
        raise ValueError("bounded unique guidance catalogue with one wait required")
    for action in catalogue:
        force = 0.0
        duration = 0.0
        if action["id"] != "wait":
            commands = action.get("commands", [])
            if (
                action["kind"] != "submit"
                or len(commands) != 1
                or commands[0]["kind"] != "finite_burn"
                or commands[0]["actor_id"] != goal.actor
                or commands[0]["duration_sec"] != dt
            ):
                continue
            force, duration = (
                commands[0]["burn"]["thrust_n"],
                commands[0]["duration_sec"],
            )
        try:
            rows = forecast_pulse(view, action, sample_sec=options.sample_sec)
        except ValueError:
            if action["id"] == "wait":
                raise  # A failed base coast is outside forecast applicability.
            candidates.append(
                {
                    "action_id": action["id"],
                    "screened": False,
                    "reasons": ["prediction_failed"],
                    "cost": None,
                    "reserved_impulse_after_ns": None,
                    "engineering_fuel_bound_kg": None,
                    "max_position_margin_m": None,
                }
            )
            continue
        reserved = budget["commanded_impulse_ns"] + force * duration
        fuel = (
            reserved
            * options.thrust_scale_max
            / (actor_prop["isp_s"] * options.isp_scale_min * G0_M_S2)
        )
        reasons = []
        prior_command = any(
            c["actor"] == goal.actor and c["start_sec"] >= goal.command_after_sec
            for c in view["known_controls"]
        )
        if (
            goal.require_command
            and not prior_command
            and not (force > 0 and view["time_sec"] >= goal.command_after_sec)
        ):
            reasons.append("required_command_missing")
        if reserved > limits.max_commanded_impulse_ns + 1e-9:
            reasons.append("command_budget")
        if fuel > limits.max_propellant_used_kg + 1e-10:
            reasons.append("engineering_fuel_bound")
        worst_margin = 0.0
        for state in rows:
            x, p = np.asarray(state.state_si), np.asarray(state.covariance_si)
            powered = min(state.at_sec, duration)
            gain = powered * (state.at_sec - powered / 2)
            error_factor = max(
                1 - options.thrust_scale_min,
                options.thrust_scale_max
                * actor_prop["initial_mass_kg"]
                / actor_prop["dry_mass_kg"]
                - 1,
            ) + 2 * options.thrust_scale_max * math.sin(options.execution_angle_rad / 2)
            execution_margin = gain * force / actor_prop["dry_mass_kg"] * error_factor
            sigma = options.sigma_multiplier * math.sqrt(
                max(0.0, float(np.trace(p[offset : offset + 3, offset : offset + 3])))
            )
            margin = sigma + execution_margin
            worst_margin = max(worst_margin, margin)
            radius = np.linalg.norm(x[offset : offset + 3])
            if (
                radius - margin < limits.min_radius_m
                or radius + margin > limits.max_radius_m
            ):
                reasons.append("sampled_radius_margin")
            relative = state.relative()
            relative_sigma = options.sigma_multiplier * math.sqrt(
                max(0.0, float(np.trace(np.asarray(relative["covariance_si"])[:3, :3])))
            )
            distance = np.linalg.norm(np.asarray(relative["state_si"])[:3])
            for pair in limits.keepout_pairs:
                if set(pair.actors) != set(prior.actors):
                    raise ValueError("guidance keepout pair outside joint posterior")
                if distance - relative_sigma - execution_margin < pair.min_distance_m:
                    reasons.append("sampled_relative_margin")
        cost = float(
            np.sum(
                ((np.asarray(rows[-1].state_si)[offset : offset + 6] - target) / scale)
                ** 2
            )
        )
        if not math.isfinite(cost):
            raise ValueError("guidance cost exceeds finite numeric range")
        reasons = sorted(set(reasons))
        candidates.append(
            {
                "action_id": action["id"],
                "screened": not reasons,
                "reasons": reasons,
                "cost": cost,
                "reserved_impulse_after_ns": reserved,
                "engineering_fuel_bound_kg": fuel,
                "max_position_margin_m": worst_margin,
            }
        )
        if not reasons and (best is None or cost < best[0] - 1e-12):
            best = (cost, action["id"])
    selected = "wait" if best is None else best[1]
    return {
        "action": {"choices": {"@central": [selected]}, "advance_sec": dt},
        "screening": candidates,
        "status": "abstain_no_screened_plan"
        if best is None
        else "sampled_plan_selected",
        "scope": "public nonlinear nominal joint prediction with coast after one pulse; sampled covariance/engineering margins, no coverage/Pc/continuous safety proof; wait fallback is not certified safe",
    }
