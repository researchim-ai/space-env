"""Joint Cartesian EKF augmented by two log effective-acceleration gains.

Gain conditions on declared nominal mass/Isp, not identifiable physical thrust,
mass or Isp calibration. No access to true engine offsets or state providers.
"""

import math
from typing import Literal

import numpy as np
from pydantic import ConfigDict, Field, model_validator
from scipy.integrate import solve_ivp

from space_env.core.constants import MU_EARTH, R_EARTH_EQUATOR
from space_env.core.propulsion import G0_M_S2
from space_env.core.relative import rtn_basis
from space_env.navigation.joint import JointCartesianEstimate, covariance_matrix
from space_env.navigation.joint_controls import ControlledJointStream
from space_env.reference.rtn_linearization import rtn_direction_jacobian
from space_env.reference.time import Epoch
from space_env.runtime.schema import FiniteScalar, StrictModel
from space_env.simulation.snapshot import digest


class ExecutionEstimationSettings(StrictModel):
    model_config = ConfigDict(revalidate_instances="always")
    prediction_method: Literal["ekf", "cubature"] = "ekf"
    cubature_step_sec: float = Field(default=2.0, ge=0.25, le=5.0, strict=True)
    initial_log_gain: tuple[FiniteScalar, FiniteScalar] = (0.0, 0.0)
    initial_log_std: float = Field(default=0.35, ge=0, le=1, strict=True)
    log_gain_psd_per_sec: float = Field(default=1e-6, ge=0, le=0.01, strict=True)


class ExecutionJointEstimate(StrictModel):
    model_config = ConfigDict(revalidate_instances="always")
    schema_version: Literal[1] = 1
    frame: Literal["GCRS"] = "GCRS"
    epoch_utc: str
    actors: tuple[str, str]
    at_sec: float = Field(ge=0, le=1e9, strict=True)
    state_si: tuple[FiniteScalar, ...] = Field(min_length=14, max_length=14)
    covariance_si: tuple[tuple[FiniteScalar, ...], ...]

    @model_validator(mode="after")
    def valid(self):
        Epoch.utc(self.epoch_utc)
        covariance_matrix(self.covariance_si, 14)
        if any(abs(x) > math.log(4.0) for x in self.state_si[12:]):
            raise ValueError(
                "effective gain mean outside [0.25,4] applicability; no clipping"
            )
        self.navigation()
        return self

    def navigation(self):
        return JointCartesianEstimate(
            actors=self.actors,
            epoch_utc=self.epoch_utc,
            at_sec=self.at_sec,
            state_si=self.state_si[:12],
            covariance_si=np.asarray(self.covariance_si)[:12, :12].tolist(),
        )

    def relative(self):
        return self.navigation().relative()

    def update(self, *, actor, value_si, noise_covariance_si, at_sec, epoch_utc):
        if (
            isinstance(at_sec, bool)
            or at_sec != self.at_sec
            or epoch_utc != self.epoch_utc
        ):
            raise ValueError("execution measurement requires same epoch/current clock")
        h = np.zeros((3, 14))
        if actor == "relative":
            h[:, :3], h[:, 6:9] = -np.eye(3), np.eye(3)
        elif actor in self.actors:
            offset = 6 * self.actors.index(actor)
            h[:, offset : offset + 3] = np.eye(3)
        else:
            raise ValueError("execution measurement actor mismatch")
        z = np.asarray(value_si, dtype=float)
        if z.shape != (3,) or not np.isfinite(z).all():
            raise ValueError("finite position measurement required")
        p = np.asarray(self.covariance_si)
        r = covariance_matrix(noise_covariance_si, 3)
        innovation = z - h @ self.state_si
        s = h @ p @ h.T + r
        try:
            np.linalg.cholesky(s)
            gain = np.linalg.solve(s, h @ p).T
            nis = float(innovation @ np.linalg.solve(s, innovation))
        except np.linalg.LinAlgError as exc:
            raise ValueError("execution innovation must be positive definite") from exc
        identity = np.eye(14) - gain @ h
        posterior = identity @ p @ identity.T + gain @ r @ gain.T
        estimate = ExecutionJointEstimate(
            actors=self.actors,
            epoch_utc=self.epoch_utc,
            at_sec=self.at_sec,
            state_si=(np.asarray(self.state_si) + gain @ innovation).tolist(),
            covariance_si=covariance_matrix(posterior, 14).tolist(),
        )
        return estimate, {
            "actor": actor,
            "at_sec": at_sec,
            "innovation_si": innovation.tolist(),
            "innovation_covariance_si": s.tolist(),
            "nis": nis,
        }


class ExecutionControlledJointStream(ControlledJointStream):
    """Same delivered-packet/command replay, with RV/log-gain cross-covariance."""

    def __init__(
        self,
        prior,
        propulsion,
        settings=None,
        execution_estimation=None,
        augmented_prior=None,
    ):
        super().__init__(prior, propulsion, settings)
        self._execution_settings = ExecutionEstimationSettings.model_validate(
            {} if execution_estimation is None else execution_estimation
        )
        if self._execution_settings.prediction_method == "cubature" and (
            self._execution_settings.log_gain_psd_per_sec != 0
            or np.any(np.asarray(self._settings.acceleration_psd_si) != 0)
        ):
            raise ValueError("cubature currently requires zero continuous process PSD")
        if augmented_prior is None:
            p = np.zeros((14, 14))
            p[:12, :12] = self._prior.covariance_si
            p[12:, 12:] = np.eye(2) * self._execution_settings.initial_log_std**2
            augmented_prior = ExecutionJointEstimate(
                actors=self._prior.actors,
                epoch_utc=self._prior.epoch_utc,
                at_sec=0.0,
                state_si=(
                    *self._prior.state_si,
                    *self._execution_settings.initial_log_gain,
                ),
                covariance_si=p.tolist(),
            )
        self._augmented_prior = ExecutionJointEstimate.model_validate(augmented_prior)
        if self._augmented_prior.navigation() != self._prior:
            raise ValueError("execution augmented prior must match navigation marginal")
        self._posterior = self._augmented_prior

    def _initial_state(self):
        return self._augmented_prior

    def _new_candidate(self):
        return ExecutionControlledJointStream(
            self._prior,
            self._propulsion,
            self._settings,
            self._execution_settings,
            self._augmented_prior,
        )

    def _integrate(self, prior, end, masses, active, *, sample_times=None):
        if self._execution_settings.prediction_method == "cubature":
            from space_env.navigation.execution_cubature import propagate_cubature

            return propagate_cubature(
                prior,
                end,
                masses,
                active,
                self._propulsion,
                step_sec=self._execution_settings.cubature_step_sec,
                sample_times=sample_times,
            )
        left = prior.at_sec
        if sample_times is not None and (
            len(sample_times) > 128
            or any(not math.isfinite(t) or not left <= t <= end for t in sample_times)
        ):
            raise ValueError("bounded execution dense sample times required")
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
            raise ValueError("nominal execution model exhausts propellant")
        noise = np.zeros((14, 14))
        velocity = [3, 4, 5, 9, 10, 11]
        noise[np.ix_(velocity, velocity)] = self._settings.acceleration_psd_si
        noise[12:, 12:] = np.eye(2) * self._execution_settings.log_gain_psd_per_sec

        def derivative(clock, value):
            x = value[:14]
            rate = np.zeros(14)
            jac = np.zeros((14, 14))
            for i, actor in enumerate(prior.actors):
                offset = 6 * i
                r = x[offset : offset + 3]
                v = x[offset + 3 : offset + 6]
                radius = np.linalg.norm(r)
                if not R_EARTH_EQUATOR < radius <= 1e9 or np.linalg.norm(v) > 1e5:
                    raise ValueError(
                        "execution estimate outside Earth-orbit applicability"
                    )
                rate[offset : offset + 3] = v
                rate[offset + 3 : offset + 6] = -MU_EARTH * r / radius**3
                jac[offset : offset + 3, offset + 3 : offset + 6] = np.eye(3)
                jac[offset + 3 : offset + 6, offset : offset + 3] = MU_EARTH * (
                    3 * np.outer(r, r) / radius**5 - np.eye(3) / radius**3
                )
                if actor in active:
                    c = active[actor]
                    direction = np.asarray(c.direction)
                    acceleration = (
                        math.exp(x[12 + i])
                        * c.thrust_n
                        / (masses[actor] - flows[actor] * (clock - left))
                    )
                    if c.frame == "RTN":
                        jac[offset + 3 : offset + 6, offset : offset + 6] += (
                            acceleration
                            * rtn_direction_jacobian(x[offset : offset + 6], direction)
                        )
                        direction = rtn_basis(r, v) @ direction
                    applied = acceleration * direction
                    rate[offset + 3 : offset + 6] += applied
                    jac[offset + 3 : offset + 6, 12 + i] = applied
            p = value[14:].reshape(14, 14)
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
            raise ValueError("execution augmented propagation failed")

        def decode(value, clock):
            return ExecutionJointEstimate(
                actors=prior.actors,
                epoch_utc=prior.epoch_utc,
                at_sec=clock,
                state_si=value[:14].tolist(),
                covariance_si=covariance_matrix(
                    value[14:].reshape(14, 14), 14
                ).tolist(),
            )

        result = decode(sol.y[:, -1], end)
        if sample_times is None:
            return result, final_masses
        return result, final_masses, [decode(sol.sol(t), t) for t in sample_times]

    def observe(self):
        with self._lock:
            result = super().observe()
            augmented = self._posterior
            result["joint"] = augmented.navigation().model_dump(mode="json")
            result["execution_estimate"] = {
                "prediction_method": self._execution_settings.prediction_method,
                "posterior": augmented.model_dump(mode="json"),
                "gain_at_log_mean": {
                    a: math.exp(augmented.state_si[12 + i])
                    for i, a in enumerate(augmented.actors)
                },
                "log_gain_std": {
                    a: math.sqrt(augmented.covariance_si[12 + i][12 + i])
                    for i, a in enumerate(augmented.actors)
                },
                "scope": "estimated effective acceleration gain conditional on nominal mass/Isp; not identified physical thrust/mass or calibrated uncertainty",
            }
            result["scope"] = (
                "central augmented joint Gaussian filter with declared EKF/cubature prediction, estimated log effective acceleration gain and nominal deterministic mass; no separately identified physical thrust/mass/Isp or safety guarantee"
            )
            return result

    def checkpoint(self):
        body = super().checkpoint()
        body.pop("sha256")
        body["schema"] = "space-env.execution-joint-checkpoint/1"
        body["execution_estimation"] = self._execution_settings.model_dump(mode="json")
        body["augmented_prior"] = self._augmented_prior.model_dump(mode="json")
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
            "execution_estimation",
            "augmented_prior",
        }
        if (
            not isinstance(payload, dict)
            or set(payload) != keys
            or payload["schema"] != "space-env.execution-joint-checkpoint/1"
            or payload["model_sources"] != sources()
            or payload["sha256"]
            != digest({k: v for k, v in payload.items() if k != "sha256"})
        ):
            raise ValueError("execution checkpoint schema/source/seal mismatch")
        result = cls(
            payload["prior"],
            payload["propulsion"],
            payload["settings"],
            payload["execution_estimation"],
            payload["augmented_prior"],
        )
        result.receive(
            at_sec=payload["time_sec"],
            packets=payload["packets"],
            controls=payload["controls"],
        )
        if result.checkpoint() != payload:
            raise ValueError("execution checkpoint replay mismatch")
        return result


def restore_controlled_joint(payload):
    if (
        isinstance(payload, dict)
        and payload.get("schema") == "space-env.execution-joint-checkpoint/1"
    ):
        return ExecutionControlledJointStream.from_checkpoint(payload)
    return ControlledJointStream.from_checkpoint(payload)
