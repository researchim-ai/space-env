"""Analytic state derivatives of an ideal unit-direction RTN steering law.

The six-state derivative conditions on deterministic thrust, mass and guidance;
it does not model navigation-driven attitude errors or actuator uncertainty.
"""

import math

import numpy as np

from space_env.core.relative import rtn_basis


def _skew(vector):
    x, y, z = vector
    return np.array([[0.0, -z, y], [z, 0.0, -x], [-y, x, 0.0]])


def rtn_direction_jacobian(state_si, direction_rtn):
    state = np.asarray(state_si, dtype=float)
    axis = np.asarray(direction_rtn, dtype=float)
    if (
        state.shape != (6,)
        or axis.shape != (3,)
        or not np.all(np.isfinite(state))
        or not np.all(np.isfinite(axis))
    ):
        raise ValueError("finite six-state and RTN unit vector required")
    if not math.isclose(float(np.linalg.norm(axis)), 1.0, abs_tol=1e-12, rel_tol=0):
        raise ValueError("RTN direction must be unit")
    r, v = state[:3], state[3:]
    basis = rtn_basis(r, v)
    radial, normal = basis[:, 0], basis[:, 2]
    radius = np.linalg.norm(r)
    momentum = np.linalg.norm(np.cross(r, v))
    dr = (np.eye(3) - np.outer(radial, radial)) / radius
    project = (np.eye(3) - np.outer(normal, normal)) / momentum
    dn_r = project @ (-_skew(v))
    dn_v = project @ _skew(r)
    dt_r = -_skew(radial) @ dn_r + _skew(normal) @ dr
    dt_v = -_skew(radial) @ dn_v
    return np.column_stack(
        (
            axis[0] * dr + axis[1] * dt_r + axis[2] * dn_r,
            axis[1] * dt_v + axis[2] * dn_v,
        )
    )
