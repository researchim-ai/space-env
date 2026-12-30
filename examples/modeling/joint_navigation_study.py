"""Paired Monte Carlo for a matched affine GCRS/Gaussian estimation kernel.

Not native orbital truth or sensor calibration. Every trial is retained. The
batch arithmetic is crosschecked against the serializable public kernel at
each step; NEES/NIS samples are independent across seeds within each profile.
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import numpy as np
from scipy.stats import chi2

from space_env.industrial.session import environment_identity
from space_env.llm.episode import sources
from space_env.navigation.joint import JointCartesianEstimate
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def _summary(values, dimension):
    count = len(values)
    interval = chi2.ppf([0.025, 0.975], count * dimension) / count
    average = float(np.mean(values))
    return {
        "dimension": dimension,
        "mean": average,
        "mean_95_percent_interval": interval.tolist(),
        "inside_interval": bool(interval[0] <= average <= interval[1]),
    }


def run(seeds=256):
    if type(seeds) is not int or not 32 <= seeds <= 4096:
        raise ValueError("integer seed count in [32,4096] required")
    source_manifest = sources()
    epoch = "2026-11-18T00:00:00Z"
    dt, steps = 2.0, 8
    transition = np.eye(6)
    transition[:3, 3:] = np.eye(3) * dt
    phi = np.kron(np.eye(2), transition)
    marginal = np.diag([16.0] * 3 + [0.01] * 3)
    g = np.vstack((np.eye(3) * dt**2 / 2, np.eye(3) * dt))
    process_factor = np.kron(np.linalg.cholesky([[1.0, 0.6], [0.6, 1.0]]), g * 0.01)
    q = process_factor @ process_factor.T
    relative_map = np.hstack((-np.eye(6), np.eye(6)))
    initial_mean = np.array(
        [-7e6, 0.0, 0.0, 0.0, 0.0, -7546.0, -7e6, 5.0, 100.0, 0.0, 0.0, -7548.0]
    )
    profiles = []
    for rho in (-0.9, 0.0, 0.9):
        for aiding in (False, True):
            prior = np.kron([[1.0, rho], [rho, 1.0]], marginal)
            joint = JointCartesianEstimate(
                actors=("a", "b"),
                epoch_utc=epoch,
                at_sec=0.0,
                state_si=initial_mean.tolist(),
                covariance_si=prior.tolist(),
            )
            # Same standardized draws across profiles: paired comparisons only.
            rngs = [np.random.default_rng(seed) for seed in range(seeds)]
            truth = (
                initial_mean
                + np.array([r.normal(size=12) for r in rngs])
                @ np.linalg.cholesky(prior).T
            )
            means = np.repeat(initial_mean[None, :], seeds, axis=0)
            largest_difference = 0.0
            nis = np.zeros(seeds)
            for step in range(1, steps + 1):
                truth = (
                    truth @ phi.T
                    + np.array([r.normal(size=6) for r in rngs]) @ process_factor.T
                )
                means = means @ phi.T
                joint = joint.predict(
                    at_sec=step * dt,
                    predicted_state_si=means[0].tolist(),
                    transitions=[transition, transition],
                    process_covariance_si=q,
                )
                for actor in ("a", "b", "relative"):
                    h = np.zeros((3, 12))
                    if actor == "relative":
                        h[:, :3], h[:, 6:9] = -np.eye(3), np.eye(3)
                        sigma = 0.2
                    else:
                        offset = 0 if actor == "a" else 6
                        h[:, offset : offset + 3] = np.eye(3)
                        sigma = 1.5
                    # Draw even when relative aiding is disabled to preserve
                    # identical process/absolute measurement draws across modes.
                    measurement = (
                        truth @ h.T + np.array([r.normal(size=3) for r in rngs]) * sigma
                    )
                    if actor == "relative" and not aiding:
                        continue
                    p = np.asarray(joint.covariance_si)
                    s = h @ p @ h.T + np.eye(3) * sigma**2
                    gain = np.linalg.solve(s, h @ p).T
                    innovation = measurement - means @ h.T
                    means += innovation @ gain.T
                    nis = np.einsum(
                        "ni,in->n", innovation, np.linalg.solve(s, innovation.T)
                    )
                    joint, diagnostic = joint.update(
                        actor=actor,
                        value_si=measurement[0].tolist(),
                        noise_covariance_si=np.eye(3) * sigma**2,
                        at_sec=step * dt,
                        epoch_utc=epoch,
                    )
                    discrepancy = float(np.max(np.abs(means[0] - joint.state_si)))
                    largest_difference = max(largest_difference, discrepancy)
                    if discrepancy > 1e-8 or not np.isclose(
                        nis[0], diagnostic["nis"], atol=1e-10
                    ):
                        raise ValueError("batch and kernel update disagree")
                if step == steps // 2:
                    joint = JointCartesianEstimate.model_validate_json(
                        joint.model_dump_json()
                    )
            errors = truth - means
            p = np.asarray(joint.covariance_si)
            relative_errors = errors @ relative_map.T
            relative_p = np.asarray(joint.relative()["covariance_si"])
            nees = np.einsum("ni,in->n", errors, np.linalg.solve(p, errors.T))
            relative_nees = np.einsum(
                "ni,in->n",
                relative_errors,
                np.linalg.solve(relative_p, relative_errors.T),
            )
            naive = p[:6, :6] + p[6:, 6:]
            naive_nees = np.einsum(
                "ni,in->n", relative_errors, np.linalg.solve(naive, relative_errors.T)
            )
            attempts = [
                {
                    "seed": seed,
                    "status": "completed",
                    "joint_nees": float(nees[seed]),
                    "relative_nees": float(relative_nees[seed]),
                    "last_nis": float(nis[seed]),
                    "naive_relative_nees": float(naive_nees[seed]),
                }
                for seed in range(seeds)
            ]
            profiles.append(
                {
                    "initial_correlation": rho,
                    "relative_aiding": aiding,
                    "attempts": attempts,
                    "completed": seeds,
                    "joint_nees": _summary(nees, 12),
                    "relative_nees": _summary(relative_nees, 6),
                    "last_nis": _summary(nis, 3),
                    "naive_relative_nees": _summary(naive_nees, 6),
                    "final_relative_position_trace_m2": float(
                        np.trace(relative_p[:3, :3])
                    ),
                    "batch_kernel_max_state_difference_si": largest_difference,
                }
            )
    if source_manifest != sources():
        raise ValueError("package sources changed during study")
    body = {
        "schema": "space-env.joint-navigation-study/1",
        "sources": source_manifest,
        "environment": environment_identity(),
        "driver_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "seeds": list(range(seeds)),
        "steps": steps,
        "dt_sec": dt,
        "process_acceleration_sigma_m_s2": 0.01,
        "process_correlation": 0.6,
        "profiles": profiles,
        "scope": "matched affine Cartesian/Gaussian consistency only, no native orbital propagation; profiles are paired, no flight calibration, Pc, nonlinear coverage, LLM inference or training. Pointwise 95% intervals are not simultaneous tests and may fail by chance. No attempts filtered.",
    }
    return {**body, "sha256": digest(body)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seeds", type=int, default=256)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output file")
    result = run(args.seeds)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(args.output, canonical_json(result))
    print(
        canonical_json(
            {"profiles": len(result["profiles"]), "seeds_per_profile": args.seeds}
        )
    )


if __name__ == "__main__":
    main()
