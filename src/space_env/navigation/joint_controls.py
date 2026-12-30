"""Acquisition-order joint EKF replay with known nominal propulsion commands.

Central gravity only, deterministic commanded mass, ideal GCRS/RTN steering.
No native truth, actual engine bias, mass covariance or attitude estimator.
"""

from __future__ import annotations

import math
from itertools import pairwise
from typing import Literal

import numpy as np
from pydantic import ConfigDict, Field, model_validator
from scipy.integrate import solve_ivp

from space_env.core.constants import MU_EARTH, R_EARTH_EQUATOR
from space_env.core.propulsion import G0_M_S2
from space_env.core.relative import rtn_basis
from space_env.navigation.joint import JointCartesianEstimate, covariance_matrix
from space_env.navigation.joint_stream import JointNavigationStream
from space_env.reference.rtn_linearization import rtn_direction_jacobian
from space_env.runtime.schema import FiniteScalar, StrictModel
from space_env.simulation.snapshot import digest

Vec3 = tuple[FiniteScalar, FiniteScalar, FiniteScalar]
ZERO3 = ((0.0, 0.0, 0.0),) * 3


class NominalPropulsion(StrictModel):
    model_config = ConfigDict(revalidate_instances="always")
    initial_mass_kg: float = Field(gt=0, le=1e6, strict=True)
    dry_mass_kg: float = Field(gt=0, le=1e6, strict=True)
    isp_s: float = Field(gt=0, le=1e5, strict=True)
    max_thrust_n: float = Field(gt=0, le=1e6, strict=True)

    @model_validator(mode="after")
    def mass(self):
        if self.initial_mass_kg < self.dry_mass_kg:
            raise ValueError("initial mass below dry mass")
        return self


class JointControl(StrictModel):
    model_config = ConfigDict(revalidate_instances="always")
    actor: str = Field(min_length=1, max_length=128)
    command_id: str = Field(min_length=1, max_length=128)
    kind: Literal["impulse", "finite_burn"]
    start_sec: float = Field(ge=0, le=3600, strict=True)
    end_sec: float | None = Field(default=None, ge=0, le=3600, strict=True)
    frame: Literal["GCRS", "RTN"] = "GCRS"
    delta_v_m_s: Vec3 | None = None
    direction: Vec3 | None = None
    thrust_n: float | None = Field(default=None, gt=0, le=1e6, strict=True)
    velocity_covariance_si: tuple[tuple[FiniteScalar, ...], ...] = ZERO3

    @model_validator(mode="after")
    def command(self):
        covariance_matrix(self.velocity_covariance_si, 3)
        if self.kind == "impulse":
            if (
                self.frame != "GCRS"
                or self.delta_v_m_s is None
                or self.end_sec is not None
                or self.direction is not None
                or self.thrust_n is not None
            ):
                raise ValueError("impulse requires only GCRS delta-v")
            if np.linalg.norm(self.delta_v_m_s) > 100:
                raise ValueError("impulse exceeds 100 m/s profile")
        else:
            if (
                self.end_sec is None
                or self.end_sec < self.start_sec
                or self.delta_v_m_s is not None
                or self.direction is None
                or self.thrust_n is None
            ):
                raise ValueError(
                    "finite burn requires direction, thrust and ordered endpoints"
                )
            if not math.isclose(
                float(np.linalg.norm(self.direction)), 1.0, abs_tol=1e-12, rel_tol=0
            ):
                raise ValueError("burn direction must be unit")
            if np.any(np.asarray(self.velocity_covariance_si) != 0):
                raise ValueError("finite burn cannot carry impulse covariance")
        return self


class ControlledJointStream(JointNavigationStream):
    """Transactional nominal-command ledger plus delayed measurement replay.

    Same-time measurements precede impulses; the endpoint includes impulses.
    Burn intervals are [start,end). Cancellation may only shorten the recorded
    endpoint; learning it late replays the past without rewriting past views.
    """

    def __init__(self, prior, propulsion, settings=None):
        super().__init__(prior, settings)
        if set(propulsion) != set(self._prior.actors):
            raise ValueError("propulsion required for both joint actors")
        self._propulsion = {
            a: NominalPropulsion.model_validate(p) for a, p in propulsion.items()
        }
        self._controls = {}
        self._nominal_masses = {
            a: p.initial_mass_kg for a, p in self._propulsion.items()
        }

    def _reuse_allowed(self):
        return False

    def receive(self, *, at_sec, packets, controls=()):
        with self._lock:
            if not isinstance(controls, (list, tuple)) or len(controls) > 128:
                raise ValueError("control batch budget exceeded")
            ledger = dict(self._controls)
            for raw in controls:
                control = JointControl.model_validate(raw)
                if (
                    control.actor not in self._propulsion
                    or control.start_sec > at_sec
                    or (
                        control.end_sec is not None
                        and control.end_sec > self._settings.horizon_sec
                    )
                ):
                    raise ValueError("unknown actor or future/out-of-horizon control")
                key = (control.actor, control.command_id)
                old = ledger.get(key)
                if old is not None and old != control:
                    before, after = old.model_dump(), control.model_dump()
                    before.pop("end_sec")
                    after.pop("end_sec")
                    if (
                        old.kind != "finite_burn"
                        or before != after
                        or control.end_sec > old.end_sec
                        or control.end_sec > at_sec
                    ):
                        raise ValueError(
                            "conflicting control identity; only elapsed burn shortening allowed"
                        )
                ledger[key] = control
            if len(ledger) > 128:
                raise ValueError("control ledger budget exceeded")
            for actor in self._prior.actors:
                burns = sorted(
                    [
                        c
                        for c in ledger.values()
                        if c.actor == actor
                        and c.kind == "finite_burn"
                        and c.end_sec > c.start_sec
                    ],
                    key=lambda c: c.start_sec,
                )
                if any(a.end_sec > b.start_sec for a, b in pairwise(burns)):
                    raise ValueError("overlapping same-actor burns forbidden")
                for burn in burns:
                    if burn.thrust_n > self._propulsion[actor].max_thrust_n:
                        raise ValueError("nominal thrust exceeds hardware profile")
                    if any(
                        c.actor == actor
                        and c.kind == "impulse"
                        and burn.start_sec <= c.start_sec < burn.end_sec
                        for c in ledger.values()
                    ):
                        raise ValueError("impulse during same-actor burn forbidden")
            candidate = self._new_candidate()
            candidate._controls = ledger
            candidate._packets = dict(self._packets)
            candidate._posterior = self._posterior
            JointNavigationStream.receive(candidate, at_sec=at_sec, packets=packets)
            self._controls, self._packets, self._posterior = (
                candidate._controls,
                candidate._packets,
                candidate._posterior,
            )
            self._diagnostics, self._nominal_masses = (
                candidate._diagnostics,
                candidate._nominal_masses,
            )
            return self.observe()

    def _new_candidate(self):
        return ControlledJointStream(self._prior, self._propulsion, self._settings)

    def _initial_state(self):
        return self._prior

    def _evaluate(self, ledger, at_sec):
        posterior = self._initial_state()
        masses = {a: p.initial_mass_kg for a, p in self._propulsion.items()}
        controls = sorted(
            self._controls.values(), key=lambda c: (c.start_sec, c.actor, c.command_id)
        )
        packets = sorted(
            [p for p in ledger.values() if not p.dropped],
            key=lambda p: (p.acquired_sec, p.actor, p.packet_id),
        )
        times = {0.0, at_sec, *[p.acquired_sec for p in packets]}
        for c in controls:
            times.add(c.start_sec)
            if c.end_sec is not None and c.end_sec <= at_sec:
                times.add(c.end_sec)
        diagnostics = []
        for clock in sorted(times):
            if clock > posterior.at_sec:
                active = {
                    c.actor: c
                    for c in controls
                    if c.kind == "finite_burn"
                    and c.start_sec <= (clock + posterior.at_sec) / 2 < c.end_sec
                }
                posterior, masses = self._integrate(posterior, clock, masses, active)
            for packet in (p for p in packets if p.acquired_sec == clock):
                posterior, info = posterior.update(
                    actor=packet.actor,
                    value_si=packet.value_si,
                    noise_covariance_si=packet.noise_covariance_si,
                    at_sec=clock,
                    epoch_utc=packet.epoch_utc,
                )
                diagnostics.append({"packet_id": packet.packet_id, **info})
            for c in (
                c for c in controls if c.kind == "impulse" and c.start_sec == clock
            ):
                offset = 6 * self._prior.actors.index(c.actor)
                x, p = np.array(posterior.state_si), np.array(posterior.covariance_si)
                x[offset + 3 : offset + 6] += c.delta_v_m_s
                p[offset + 3 : offset + 6, offset + 3 : offset + 6] += (
                    c.velocity_covariance_si
                )
                masses[c.actor] *= math.exp(
                    -np.linalg.norm(c.delta_v_m_s)
                    / (self._propulsion[c.actor].isp_s * G0_M_S2)
                )
                if masses[c.actor] < self._propulsion[c.actor].dry_mass_kg:
                    raise ValueError("nominal impulse exhausts propellant")
                posterior = type(posterior)(
                    actors=posterior.actors,
                    epoch_utc=posterior.epoch_utc,
                    at_sec=clock,
                    state_si=x.tolist(),
                    covariance_si=covariance_matrix(p, len(x)).tolist(),
                )
        self._nominal_masses = masses
        return posterior, diagnostics

    def _integrate(self, prior, end, masses, active, *, sample_times=None):
        left = prior.at_sec
        if sample_times is not None and (
            len(sample_times) > 128
            or any(not math.isfinite(t) or not left <= t <= end for t in sample_times)
        ):
            raise ValueError(
                "bounded dense sample times within propagation arc required"
            )
        flows = {
            a: (
                active[a].thrust_n / (self._propulsion[a].isp_s * G0_M_S2)
                if a in active
                else 0.0
            )
            for a in prior.actors
        }
        final_masses = {a: masses[a] - flows[a] * (end - left) for a in prior.actors}
        if any(final_masses[a] < self._propulsion[a].dry_mass_kg for a in prior.actors):
            raise ValueError("nominal finite burn exhausts propellant")
        noise = np.zeros((12, 12))
        velocity = [3, 4, 5, 9, 10, 11]
        noise[np.ix_(velocity, velocity)] = self._settings.acceleration_psd_si

        def derivative(clock, value):
            rate, jac = np.zeros(12), np.zeros((12, 12))
            for index, actor in enumerate(prior.actors):
                offset = 6 * index
                x = value[offset : offset + 6]
                r, v = x[:3], x[3:]
                radius = np.linalg.norm(r)
                if not R_EARTH_EQUATOR < radius <= 1e9 or np.linalg.norm(v) > 1e5:
                    raise ValueError(
                        "controlled estimate outside Earth-orbit applicability"
                    )
                rate[offset : offset + 3] = v
                rate[offset + 3 : offset + 6] = -MU_EARTH * r / radius**3
                jac[offset : offset + 3, offset + 3 : offset + 6] = np.eye(3)
                jac[offset + 3 : offset + 6, offset : offset + 3] = MU_EARTH * (
                    3 * np.outer(r, r) / radius**5 - np.eye(3) / radius**3
                )
                if actor in active:
                    c = active[actor]
                    acceleration = c.thrust_n / (
                        masses[actor] - flows[actor] * (clock - left)
                    )
                    direction = np.asarray(c.direction)
                    if c.frame == "RTN":
                        jac[offset + 3 : offset + 6, offset : offset + 6] += (
                            acceleration * rtn_direction_jacobian(x, direction)
                        )
                        direction = rtn_basis(r, v) @ direction
                    rate[offset + 3 : offset + 6] += acceleration * direction
            p = value[12:].reshape(12, 12)
            return np.concatenate((rate, (jac @ p + p @ jac.T + noise).ravel()))

        sol = solve_ivp(
            derivative,
            (left, end),
            np.concatenate((prior.state_si, np.asarray(prior.covariance_si).ravel())),
            method="DOP853",
            rtol=1e-10,
            atol=1e-10,
            max_step=5.0,
            dense_output=sample_times is not None,
        )
        if not sol.success or not np.isfinite(sol.y[:, -1]).all():
            raise ValueError("controlled joint propagation failed")
        final = sol.y[:, -1]
        endpoint = JointCartesianEstimate(
            actors=prior.actors,
            epoch_utc=prior.epoch_utc,
            at_sec=end,
            state_si=final[:12].tolist(),
            covariance_si=covariance_matrix(final[12:].reshape(12, 12), 12).tolist(),
        )
        if sample_times is None:
            return endpoint, final_masses
        samples = []
        for clock in sample_times:
            value = sol.sol(clock)
            samples.append(
                JointCartesianEstimate(
                    actors=prior.actors,
                    epoch_utc=prior.epoch_utc,
                    at_sec=clock,
                    state_si=value[:12].tolist(),
                    covariance_si=covariance_matrix(
                        value[12:].reshape(12, 12), 12
                    ).tolist(),
                )
            )
        return endpoint, final_masses, samples

    def observe(self):
        with self._lock:
            result = super().observe()
            result.update(
                schema="space-env.controlled-joint-observation/1",
                control_count=len(self._controls),
                nominal_mass_kg=dict(self._nominal_masses),
                scope="central joint EKF with known nominal impulses/GCRS/RTN burns and deterministic mass; delayed packet replay, no actual engine-bias/attitude/mass uncertainty or physical safety guarantee",
            )
            return result

    def checkpoint(self):
        with self._lock:
            body = super().checkpoint()
            body.pop("sha256")
            body["schema"] = "space-env.controlled-joint-checkpoint/1"
            body["propulsion"] = {
                a: p.model_dump(mode="json") for a, p in self._propulsion.items()
            }
            body["controls"] = [
                c.model_dump(mode="json") for _, c in sorted(self._controls.items())
            ]
            return {**body, "sha256": digest(body)}

    @classmethod
    def from_checkpoint(cls, payload):
        from space_env.llm.episode import sources

        keys = {
            "schema",
            "prior",
            "settings",
            "packets",
            "time_sec",
            "observation_sha256",
            "model_sources",
            "sha256",
            "propulsion",
            "controls",
        }
        if (
            not isinstance(payload, dict)
            or set(payload) != keys
            or payload["schema"] != "space-env.controlled-joint-checkpoint/1"
            or payload["model_sources"] != sources()
            or payload["sha256"]
            != digest({k: v for k, v in payload.items() if k != "sha256"})
        ):
            raise ValueError("controlled joint checkpoint schema/source/seal mismatch")
        result = cls(payload["prior"], payload["propulsion"], payload["settings"])
        result.receive(
            at_sec=payload["time_sec"],
            packets=payload["packets"],
            controls=payload["controls"],
        )
        if result.checkpoint() != payload:
            raise ValueError("controlled joint checkpoint replay mismatch")
        return result
