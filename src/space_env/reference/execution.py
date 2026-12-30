"""Deterministic, per-actor finite-burn biases in the commanded steering frame.

These are privileged truth parameters, not an attitude dynamics model or a
random process. Estimators continue to use the accepted nominal command.
"""

from dataclasses import dataclass

import numpy as np
from pydantic import Field, model_validator

from space_env.reference.thrust import FiniteThrust, RtnThrust
from space_env.runtime.schema import FiniteScalar, StrictModel


class FiniteBurnError(StrictModel):
    thrust_scale: float = Field(default=1.0, gt=0, le=2, strict=True)
    isp_scale: float = Field(default=1.0, gt=0, le=2, strict=True)
    rotation_vector_rad: tuple[FiniteScalar, FiniteScalar, FiniteScalar] = (
        0.0,
        0.0,
        0.0,
    )

    @model_validator(mode="after")
    def angle_bound(self):
        if np.linalg.norm(self.rotation_vector_rad) > np.pi:
            raise ValueError("execution rotation angle must not exceed pi radians")
        return self

    def rotate(self, direction):
        vector = np.asarray(self.rotation_vector_rad)
        angle = np.linalg.norm(vector)
        if angle == 0:
            return np.asarray(direction, dtype=float)
        axis = vector / angle
        value = np.asarray(direction, dtype=float)
        # Rodrigues formula, including the stable small-angle limit.
        return (
            value
            + np.sin(angle) * np.cross(axis, value)
            + 2 * np.sin(angle / 2) ** 2 * np.cross(axis, np.cross(axis, value))
        )


class _ExecutionManifest:
    def manifest(self):
        result = super().manifest()
        result["execution_error"] = self.execution_error.model_dump(mode="json")
        result["execution_model"] = "space-env.constant-finite-burn-bias/1"
        result["execution_scope"] = (
            "fixed thrust/Isp factors and rotation in command frame; "
            "no jitter, lag, ADCS dynamics or in-flight calibration"
        )
        return result


@dataclass(frozen=True)
class BiasedFiniteThrust(_ExecutionManifest, FiniteThrust):
    execution_error: FiniteBurnError
    requested_thrust_n: float
    requested_isp_s: float
    requested_direction: tuple[float, float, float]


@dataclass(frozen=True)
class BiasedRtnThrust(_ExecutionManifest, RtnThrust):
    execution_error: FiniteBurnError
    requested_thrust_n: float
    requested_isp_s: float
    requested_direction: tuple[float, float, float]


def apply_execution_error(thrust, error, state_si):
    """Return an actual physical law; never mutate the accepted command."""
    if error is None:
        return thrust
    error = FiniteBurnError.model_validate(error)
    requested = (
        thrust.direction_rtn if isinstance(thrust, RtnThrust) else thrust.direction_gcrs
    )
    actual = tuple(float(v) for v in error.rotate(requested))
    common = {
        "thrust_n": thrust.thrust_n * error.thrust_scale,
        "isp_s": thrust.isp_s * error.isp_scale,
        "dry_mass_kg": thrust.dry_mass_kg,
        "execution_error": error,
        "requested_thrust_n": thrust.thrust_n,
        "requested_isp_s": thrust.isp_s,
        "requested_direction": requested,
    }
    if isinstance(thrust, RtnThrust):
        from space_env.core.relative import rtn_basis

        initial = rtn_basis(state_si[:3], state_si[3:]) @ np.asarray(actual)
        return BiasedRtnThrust(
            direction_gcrs=tuple(initial), direction_rtn=actual, **common
        )
    return BiasedFiniteThrust(direction_gcrs=actual, **common)
