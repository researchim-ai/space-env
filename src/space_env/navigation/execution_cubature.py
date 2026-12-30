"""Third-degree spherical-radial prediction of conditional RV/log-gain moments.

28 deterministic points, nonlinear central/RTN propagation, Gaussian projection
at bounded time intervals. Zero continuous process PSD only. Not a posterior
ensemble, flight calibration, or guaranteed uncertainty coverage.
"""

import math

import numpy as np
from scipy.integrate import solve_ivp

from space_env.core.constants import MU_EARTH, R_EARTH_EQUATOR
from space_env.core.propulsion import G0_M_S2
from space_env.navigation.joint import covariance_matrix


def cubature_points(mean, covariance):
    """Positive-weight points reproducing a PSD Gaussian's first two moments.

    Scaled Cholesky fixes the orientation when positive definite; singular
    covariances use a scaled symmetric eigensquare-root. Only negative eigenvalues
    within the existing PSD roundoff tolerance are set to zero, no jitter.
    """
    mean = np.asarray(mean, dtype=float)
    if mean.shape != (14,) or not np.isfinite(mean).all():
        raise ValueError("finite 14-state cubature mean required")
    p = covariance_matrix(covariance, 14)
    scales = np.sqrt(np.diag(p))
    scales[scales == 0] = 1.0
    normalized = p / np.outer(scales, scales)
    try:
        root = np.linalg.cholesky(normalized)
    except np.linalg.LinAlgError:
        values, vectors = np.linalg.eigh(normalized)
        root = (vectors * np.sqrt(np.maximum(values, 0.0))) @ vectors.T
    offsets = math.sqrt(14.0) * (scales[:, None] * root).T
    return mean + np.vstack((offsets, -offsets))


def moments(points):
    points = np.asarray(points, dtype=float)
    if points.shape != (28, 14) or not np.isfinite(points).all():
        raise ValueError("28 finite 14-state cubature points required")
    offsets = points - points[0]
    average = offsets.mean(axis=0)
    centered = offsets - average
    return points[0] + average, covariance_matrix(centered.T @ centered / 28.0, 14)


def propagate_cubature(
    prior, end, masses, active, propulsion, *, step_sec, sample_times=None
):
    from space_env.navigation.execution_estimate import ExecutionJointEstimate

    left = prior.at_sec
    if isinstance(end, bool) or not math.isfinite(end) or not left <= end <= 3600:
        raise ValueError("bounded ordered cubature propagation clock required")
    if not 0.25 <= step_sec <= 5.0:
        raise ValueError("bounded cubature integration interval required")
    if sample_times is not None and (
        len(sample_times) > 128
        or any(
            isinstance(t, bool) or not math.isfinite(t) or not left <= t <= end
            for t in sample_times
        )
    ):
        raise ValueError("bounded cubature dense sample times required")
    flows = {
        a: active[a].thrust_n / (propulsion[a].isp_s * G0_M_S2) if a in active else 0.0
        for a in prior.actors
    }
    final_masses = {a: masses[a] - flows[a] * (end - left) for a in prior.actors}
    if any(final_masses[a] < propulsion[a].dry_mass_kg for a in prior.actors):
        raise ValueError("nominal cubature model exhausts propellant")

    def derivative(clock, flattened):
        x = flattened.reshape(28, 14)
        rate = np.zeros_like(x)
        if np.any(np.abs(x[:, 12:]) > math.log(4.0)):
            raise ValueError("cubature point gain outside [0.25,4]; no clipping")
        for i, actor in enumerate(prior.actors):
            offset = i * 6
            r, v = x[:, offset : offset + 3], x[:, offset + 3 : offset + 6]
            radius = np.linalg.norm(r, axis=1)
            if (
                np.any(radius <= R_EARTH_EQUATOR)
                or np.any(radius > 1e9)
                or np.any(np.linalg.norm(v, axis=1) > 1e5)
            ):
                raise ValueError("cubature point outside Earth-orbit applicability")
            rate[:, offset : offset + 3] = v
            acceleration = -MU_EARTH * r / radius[:, None] ** 3
            if actor in active:
                command = active[actor]
                axis = np.asarray(command.direction)
                if command.frame == "RTN":
                    radial = r / radius[:, None]
                    normal = np.cross(r, v)
                    momentum = np.linalg.norm(normal, axis=1)
                    if np.any(momentum <= 0):
                        raise ValueError("cubature RTN requires nonradial motion")
                    normal /= momentum[:, None]
                    direction = (
                        axis[0] * radial
                        + axis[1] * np.cross(normal, radial)
                        + axis[2] * normal
                    )
                else:
                    direction = axis
                magnitude = (
                    np.exp(x[:, 12 + i])
                    * command.thrust_n
                    / (masses[actor] - flows[actor] * (clock - left))
                )
                acceleration += magnitude[:, None] * direction
            rate[:, offset + 3 : offset + 6] = acceleration
        return rate.ravel()

    def decode(points, clock):
        mean, covariance = moments(points)
        return ExecutionJointEstimate(
            actors=prior.actors,
            epoch_utc=prior.epoch_utc,
            at_sec=clock,
            state_si=mean.tolist(),
            covariance_si=covariance.tolist(),
        )

    current, clock = prior, left
    samples = {left: prior}
    while clock < end:
        right = min(clock + step_sec, end)
        points = cubature_points(current.state_si, current.covariance_si)
        sol = solve_ivp(
            derivative,
            (clock, right),
            points.ravel(),
            method="DOP853",
            rtol=1e-10,
            atol=1e-10,
            max_step=step_sec,
            dense_output=sample_times is not None,
        )
        if not sol.success or not np.isfinite(sol.y[:, -1]).all():
            raise ValueError("cubature propagation failed")
        current = decode(sol.y[:, -1].reshape(28, 14), right)
        if sample_times is not None:
            for t in sample_times:
                if clock < t <= right:
                    samples[t] = (
                        current if t == right else decode(sol.sol(t).reshape(28, 14), t)
                    )
        clock = right
    if sample_times is None:
        return current, final_masses
    return current, final_masses, [samples[t] for t in sample_times]
