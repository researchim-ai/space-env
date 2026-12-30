"""Synchronized two-actor Cartesian Gaussian estimation, with cross-covariance.

Caller supplies nominal dynamics/linearizations and independent measurement
noise. This kernel does not infer correlations from separate native filters.
"""

from __future__ import annotations

from typing import Literal

import numpy as np
from pydantic import ConfigDict, Field, model_validator

from space_env.runtime.schema import FiniteScalar, StrictModel


def _matrix(value, rows, columns):
    result = np.asarray(value, dtype=float)
    if result.shape != (rows, columns) or not np.isfinite(result).all():
        raise ValueError(f"expected finite {rows}x{columns} matrix")
    return result.copy()


def covariance_matrix(value, dimension):
    """PSD check in variance-scaled coordinates, including singular marginals.

    Scaling prevents a large position variance from hiding a negative velocity
    variance. Zero-variance rows must have exactly zero cross-covariance.
    """
    matrix = _matrix(value, dimension, dimension)
    diagonal = np.diag(matrix)
    if (diagonal < 0).any():
        raise ValueError("covariance must be positive semidefinite")
    scale = np.sqrt(diagonal)
    zero = scale == 0
    if np.any(matrix[zero, :] != 0) or np.any(matrix[:, zero] != 0):
        raise ValueError("zero variance requires zero cross-covariance")
    scale[zero] = 1.0
    with np.errstate(over="ignore", invalid="ignore"):
        normalized = matrix / scale[:, None] / scale[None, :]
    if not np.isfinite(normalized).all():
        raise ValueError("covariance normalization exceeds numeric range")
    if not np.allclose(normalized, normalized.T, rtol=1e-12, atol=1e-12):
        raise ValueError("covariance must be symmetric")
    if np.linalg.eigvalsh(0.5 * (normalized + normalized.T)).min() < -1e-10:
        raise ValueError("covariance must be positive semidefinite")
    return 0.5 * matrix + 0.5 * matrix.T


def unknown_relative_covariance_bound(first, second):
    """2(Pa+Pb) bounds P(b-a) for every valid unknown cross-covariance.

    This is a matrix upper bound, not an estimated covariance or probability.
    It assumes both marginals describe errors at the same time and in GCRS.
    """
    with np.errstate(over="ignore"):
        bound = 2.0 * (covariance_matrix(first, 6) + covariance_matrix(second, 6))
    if not np.isfinite(bound).all():
        raise ValueError("relative covariance bound exceeds numeric range")
    return bound


class JointCartesianEstimate(StrictModel):
    """Serializable posterior [actor0 r/v, actor1 r/v], SI GCRS at one clock.

    Reference epoch identifies the shared time origin; clocks alone are not
    enough to fuse independent ephemerides. Inputs must already be synchronized.
    """

    model_config = ConfigDict(revalidate_instances="always")
    schema_version: Literal[1] = 1
    frame: Literal["GCRS"] = "GCRS"
    epoch_utc: str = Field(min_length=1, max_length=128)
    actors: tuple[str, str]
    at_sec: float = Field(ge=0, le=1e9, strict=True)
    state_si: tuple[FiniteScalar, ...] = Field(min_length=12, max_length=12)
    covariance_si: tuple[tuple[FiniteScalar, ...], ...]

    @model_validator(mode="after")
    def validate_joint(self):
        if any(not a.strip() or len(a) > 128 for a in self.actors):
            raise ValueError("nonblank bounded actor IDs required")
        if "relative" in self.actors:
            raise ValueError("relative is a reserved measurement selector")
        if self.actors[0] == self.actors[1]:
            raise ValueError("distinct joint actors required")
        # Parse rather than accepting an arbitrary label as an absolute epoch.
        from space_env.reference.time import Epoch

        Epoch.utc(self.epoch_utc)
        covariance_matrix(self.covariance_si, 12)
        return self

    def relative(self):
        """GCRS b-a mean and full covariance, retaining position/velocity terms."""
        transform = np.hstack((-np.eye(6), np.eye(6)))
        state = transform @ np.asarray(self.state_si)
        covariance = transform @ np.asarray(self.covariance_si) @ transform.T
        return {
            "actors": list(self.actors),
            "frame": self.frame,
            "epoch_utc": self.epoch_utc,
            "at_sec": self.at_sec,
            "state_si": state.tolist(),
            "covariance_si": covariance_matrix(covariance, 6).tolist(),
            "covariance_assumption": "declared joint Cartesian Gaussian posterior",
        }

    def predict(
        self, *, at_sec, predicted_state_si, transitions, process_covariance_si
    ):
        """Affine/error-state prediction with independent additive joint noise.

        Two 6x6 STMs may differ. Q is 12x12 and may contain common acceleration
        cross terms. Nominal means are supplied, not linearly extrapolated here.
        No mutual dynamic coupling or impulse/noise calibration is inferred.
        """
        if isinstance(at_sec, bool) or not np.isfinite(at_sec) or at_sec <= self.at_sec:
            raise ValueError("prediction clock must strictly increase")
        phi = np.zeros((12, 12))
        matrices = np.asarray(transitions, dtype=float)
        if matrices.shape != (2, 6, 6) or not np.isfinite(matrices).all():
            raise ValueError("two finite 6x6 transitions required")
        phi[:6, :6], phi[6:, 6:] = matrices
        noise = covariance_matrix(process_covariance_si, 12)
        covariance = phi @ np.asarray(self.covariance_si) @ phi.T + noise
        return JointCartesianEstimate(
            epoch_utc=self.epoch_utc,
            actors=self.actors,
            at_sec=at_sec,
            state_si=predicted_state_si,
            covariance_si=covariance_matrix(covariance, 12).tolist(),
        )

    def update(self, *, actor, value_si, noise_covariance_si, at_sec, epoch_utc):
        """Position fix on one actor or b-a (actor='relative'), Joseph update.

        Measurement noise must be independent of the prior. Same-time repeated
        fixes must be independent, not the same packet twice. No out-of-sequence
        updates: native delayed packet replay is not bypassed by this kernel.
        """
        if (
            isinstance(at_sec, bool)
            or at_sec != self.at_sec
            or epoch_utc != self.epoch_utc
        ):
            raise ValueError("measurement requires identical epoch and current clock")
        h = np.zeros((3, 12))
        if actor == "relative":
            h[:, :3], h[:, 6:9] = -np.eye(3), np.eye(3)
        elif actor in self.actors:
            offset = 6 * self.actors.index(actor)
            h[:, offset : offset + 3] = np.eye(3)
        else:
            raise ValueError("measurement actor outside joint estimate")
        value = np.asarray(value_si, dtype=float)
        if value.shape != (3,) or not np.isfinite(value).all():
            raise ValueError("finite three-vector measurement required")
        noise = covariance_matrix(noise_covariance_si, 3)
        prior = np.asarray(self.covariance_si)
        innovation = value - h @ np.asarray(self.state_si)
        s = h @ prior @ h.T + noise
        # Singular innovations carry no well-defined ordinary Kalman likelihood.
        try:
            np.linalg.cholesky(s)
            gain = np.linalg.solve(s, h @ prior).T
            nis = float(innovation @ np.linalg.solve(s, innovation))
        except np.linalg.LinAlgError as exc:
            raise ValueError("innovation covariance must be positive definite") from exc
        residual = np.eye(12) - gain @ h
        posterior = residual @ prior @ residual.T + gain @ noise @ gain.T
        result = JointCartesianEstimate(
            epoch_utc=self.epoch_utc,
            actors=self.actors,
            at_sec=self.at_sec,
            state_si=(np.asarray(self.state_si) + gain @ innovation).tolist(),
            covariance_si=covariance_matrix(posterior, 12).tolist(),
        )
        return result, {
            "actor": actor,
            "at_sec": self.at_sec,
            "innovation_si": innovation.tolist(),
            "innovation_covariance_si": s.tolist(),
            "nis": nis,
        }
