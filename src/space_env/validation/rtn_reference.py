"""Separate fixed-step RK4 central+RTN reference, not native force/solver calls.

Used for synthetic constructive targets and step-halving checks. Shares SI
constants, not native basis, derivative, propagation, mass or integrator helpers.
"""

import math

import numpy as np

from space_env.core.constants import MU_EARTH


def integrate_rtn(
    state,
    *,
    mass_kg,
    thrust_n,
    isp_s,
    duration_sec,
    horizon_sec,
    direction_rtn,
    step_sec=0.25,
    frozen=False,
):
    if type(frozen) is not bool or any(
        isinstance(v, bool) or not math.isfinite(v)
        for v in (mass_kg, thrust_n, isp_s, duration_sec, horizon_sec, step_sec)
    ):
        raise ValueError("finite reference controls and boolean frame mode required")
    if not (
        0 <= duration_sec <= horizon_sec <= 3600
        and 0 < step_sec <= 1
        and mass_kg > 0
        and thrust_n > 0
        and isp_s > 0
    ):
        raise ValueError("bounded positive reference configuration required")
    x = np.asarray(state, dtype=float).copy()
    axis = np.asarray(direction_rtn, dtype=float)
    if (
        x.shape != (6,)
        or axis.shape != (3,)
        or not np.all(np.isfinite(x))
        or not np.all(np.isfinite(axis))
        or not math.isclose(float(np.linalg.norm(axis)), 1, abs_tol=1e-12, rel_tol=0)
    ):
        raise ValueError("finite reference state and unit RTN direction required")
    flow = thrust_n / (isp_s * 9.80665)
    if mass_kg - flow * duration_sec <= 0:
        raise ValueError("reference mass would be nonpositive")

    def orient(y):
        radius_squared = float(y[:3] @ y[:3])
        if not math.isfinite(radius_squared) or radius_squared <= 0:
            raise ValueError("reference radius must be nonzero and finite")
        radial = y[:3] / math.sqrt(radius_squared)
        normal = np.cross(y[:3], y[3:])
        momentum_squared = float(normal @ normal)
        if not math.isfinite(momentum_squared) or momentum_squared <= 0:
            raise ValueError("reference RTN frame requires nonradial motion")
        normal /= math.sqrt(momentum_squared)
        transverse = np.cross(normal, radial)
        return axis[0] * radial + axis[1] * transverse + axis[2] * normal

    initial_direction = orient(x)
    clock = 0.0
    for end, powered in [(duration_sec, True), (horizon_sec, False)]:
        if end <= clock:
            continue
        n = math.ceil((end - clock) / step_sec)
        h = (end - clock) / n

        def rhs(t, y, powered=powered):
            radius = math.sqrt(float(y[:3] @ y[:3]))
            acceleration = -MU_EARTH * y[:3] / radius**3
            if powered:
                acceleration += (
                    thrust_n
                    / (mass_kg - flow * t)
                    * (initial_direction if frozen else orient(y))
                )
            return np.concatenate((y[3:], acceleration))

        for _ in range(n):
            k1 = rhs(clock, x)
            k2 = rhs(clock + h / 2, x + h * k1 / 2)
            k3 = rhs(clock + h / 2, x + h * k2 / 2)
            k4 = rhs(clock + h, x + h * k3)
            x += h * (k1 + 2 * k2 + 2 * k3 + k4) / 6
            clock += h
        clock = end
    return {
        "state_si": x.tolist(),
        "mass_kg": mass_kg - flow * duration_sec,
        "method": "independent fixed-step RK4 central+constant-flow RTN; shared MU_EARTH/g0; not flight calibration",
    }
