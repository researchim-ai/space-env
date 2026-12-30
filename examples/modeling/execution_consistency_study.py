"""Paired nonlinear conditional-gain consistency study; not flight calibration.

Independent RK4 truth, production augmented EKF propagation/updates. Only one
terminal sample per independent seed enters each statistic; time samples and
paired profiles are never counted as independent replicates.
"""

from __future__ import annotations

import argparse
import hashlib
import math
from pathlib import Path

import numpy as np
from scipy.stats import chi2

from space_env.industrial.session import environment_identity
from space_env.llm.episode import sources
from space_env.navigation.execution_estimate import ExecutionControlledJointStream
from space_env.navigation.joint import JointCartesianEstimate
from space_env.navigation.joint_controls import JointControl
from space_env.navigation.joint_stream import JointPositionPacket
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.validation.rtn_reference import integrate_rtn

PROFILES = (
    "matched",
    "biased_gain_prior",
    "underreported_noise",
    "direction_error",
    "blackout",
    "passive_b",
)
EPOCH = "2026-11-20T00:00:00Z"
TIMES = tuple(float(t) for t in range(2, 17, 2))


def setup(*, prediction_method="ekf"):
    marginal = np.diag([0.0001] * 3 + [0.000004] * 3)
    prior = JointCartesianEstimate(
        actors=("a", "b"),
        epoch_utc=EPOCH,
        at_sec=0.0,
        state_si=[
            -7e6,
            0.0,
            0.0,
            0.0,
            0.0,
            -7546.0,
            -7e6,
            100.0,
            100.0,
            0.0,
            0.0,
            -7548.0,
        ],
        covariance_si=np.kron([[1.0, 0.4], [0.4, 1.0]], marginal).tolist(),
    )
    prop = {
        a: {
            "initial_mass_kg": 100.0,
            "dry_mass_kg": 90.0,
            "isp_s": 300.0,
            "max_thrust_n": 4.0,
        }
        for a in prior.actors
    }
    stream = ExecutionControlledJointStream(
        prior,
        prop,
        {"horizon_sec": 16.0},
        {
            "initial_log_std": 0.12,
            "log_gain_psd_per_sec": 0.0,
            "prediction_method": prediction_method,
        },
    )
    controls = [
        JointControl(
            actor=a,
            command_id=f"burn-{a}",
            kind="finite_burn",
            start_sec=0.0,
            end_sec=8.0,
            frame="RTN",
            thrust_n=4.0,
            direction=(0.0, 1.0, 0.0) if a == "a" else (0.0, 0.0, 1.0),
        )
        for a in prior.actors
    ]
    return stream, controls


def quadratic(error, covariance):
    """Cholesky-whitened NEES/NIS; no pseudoinverse or discarded dimensions."""
    error, covariance = np.asarray(error), np.asarray(covariance)
    scale = np.sqrt(np.diag(covariance))
    if not np.isfinite(scale).all() or np.any(scale <= 0):
        raise ValueError("positive finite covariance scales required")
    l = np.linalg.cholesky(covariance / np.outer(scale, scale))
    whitened = np.linalg.solve(l, error / scale)
    return float(whitened @ whitened)


def _truth_step(truth, masses, controls, start, step_sec, profile):
    result = truth.copy()
    next_masses = dict(masses)
    for i, actor in enumerate(("a", "b")):
        direction = np.asarray(controls[i].direction)
        if profile == "direction_error" and actor == "a":
            direction = np.array([math.sin(0.6), math.cos(0.6), 0.0])
        powered = start < 8.0 and not (profile == "passive_b" and actor == "b")
        gain = math.exp(truth[12 + i])
        reference = integrate_rtn(
            truth[6 * i : 6 * i + 6],
            mass_kg=masses[actor],
            thrust_n=4.0 * gain,
            # Conditional acceleration gain, SAME nominal commanded mass flow.
            # This is not a claim of separately identified physical Isp.
            isp_s=300.0 * gain,
            duration_sec=2.0 if powered else 0.0,
            horizon_sec=2.0,
            direction_rtn=direction,
            step_sec=step_sec,
        )
        result[6 * i : 6 * i + 6] = reference["state_si"]
        next_masses[actor] = reference["mass_kg"]
    return result, next_masses


def trial(seed, profile, *, step_sec=0.25, check_replay=False, prediction_method="ekf"):
    if profile not in PROFILES or type(seed) is not int or seed < 0:
        raise ValueError("known profile and nonnegative integer seed required")
    if step_sec not in (0.125, 0.25, 0.5):
        raise ValueError("reference step must be 0.125, 0.25 or 0.5 seconds")
    stream, controls = setup(prediction_method=prediction_method)
    posterior = stream._initial_state()
    p0 = np.asarray(posterior.covariance_si)
    rng = np.random.default_rng(seed)
    truth = np.asarray(posterior.state_si) + np.linalg.cholesky(p0) @ rng.normal(
        size=14
    )
    # All profiles draw identical initial/noise standardized samples per seed.
    noise = rng.normal(size=(len(TIMES), 2, 3))
    if profile == "biased_gain_prior":
        truth[12] += math.log(0.65)
    estimate_masses = truth_masses = {"a": 100.0, "b": 100.0}
    packets = []
    diagnostics = []
    try:
        for index, end in enumerate(TIMES):
            start = end - 2.0
            truth, truth_masses = _truth_step(
                truth, truth_masses, controls, start, step_sec, profile
            )
            active = {
                c.actor: c
                for c in controls
                if start < 8.0 and not (profile == "passive_b" and c.actor == "b")
            }
            posterior, estimate_masses = stream._integrate(
                posterior, end, estimate_masses, active
            )
            for i, actor in enumerate(("a", "b")):
                if profile == "blackout":
                    continue
                actual_sigma = 0.025 if profile == "underreported_noise" else 0.005
                z = truth[6 * i : 6 * i + 3] + actual_sigma * noise[index, i]
                packet = JointPositionPacket(
                    actor=actor,
                    packet_id=f"{actor}-{index}",
                    epoch_utc=EPOCH,
                    acquired_sec=end,
                    received_sec=end,
                    value_si=z.tolist(),
                    noise_covariance_si=(np.eye(3) * 0.005**2).tolist(),
                )
                packets.append(packet)
                posterior, diagnostic = posterior.update(
                    actor=actor,
                    value_si=z,
                    noise_covariance_si=packet.noise_covariance_si,
                    at_sec=end,
                    epoch_utc=EPOCH,
                )
                diagnostics.append(diagnostic)
        error = truth - np.asarray(posterior.state_si)
        covariance = np.asarray(posterior.covariance_si)
        relative = np.hstack((-np.eye(6), np.eye(6)))
        last = diagnostics[-1] if diagnostics else None
        metrics = {
            "joint_nees": quadratic(error, covariance),
            "relative_nees": quadratic(
                relative @ error[:12], relative @ covariance[:12, :12] @ relative.T
            ),
            "gain_nees": quadratic(error[12:], covariance[12:, 12:]),
            "last_nis": None
            if last is None
            else quadratic(last["innovation_si"], last["innovation_covariance_si"]),
        }
        replay_difference = None
        if check_replay:
            delivered = stream.receive(
                at_sec=16.0,
                packets=list(reversed(packets)),
                controls=[
                    c
                    for c in controls
                    if not (profile == "passive_b" and c.actor == "b")
                ],
            )["execution_estimate"]["posterior"]
            replay_difference = float(
                np.max(np.abs(np.asarray(delivered["state_si"]) - posterior.state_si))
            )
            if replay_difference > 1e-7 or not np.allclose(
                delivered["covariance_si"], covariance, atol=1e-9, rtol=1e-8
            ):
                raise ValueError("incremental estimator and ledger replay disagree")
        return {
            "seed": seed,
            "status": "completed",
            **metrics,
            "terminal_error_si": error.tolist(),
            "terminal_covariance_si": covariance.tolist(),
            "gain_at_log_mean": np.exp(posterior.state_si[12:]).tolist(),
            "truth_log_gain": truth[12:].tolist(),
            "last_innovation": last,
            "replay_max_state_difference_si": replay_difference,
        }
    except (ValueError, ArithmeticError, np.linalg.LinAlgError) as exc:
        # Retain failed seeds; report their denominator, never silently resample.
        return {"seed": seed, "status": "failed", "error": str(exc)}


def metric_summary(attempts, key, dimension):
    values = [
        a[key] for a in attempts if a["status"] == "completed" and a[key] is not None
    ]
    n, total = len(values), len(attempts)
    if not n:
        return {
            "dimension": dimension,
            "evaluated": 0,
            "attempted": total,
            "mean": None,
            "pointwise_coverage": None,
        }
    # Containment in the nominal 95% ellipsoid, not a two-sided NEES test.
    upper = chi2.ppf(0.95, dimension)
    covered = sum(bool(v <= upper) for v in values)
    coverage = covered / n
    z = 1.959963984540054
    center = (coverage + z * z / (2 * n)) / (1 + z * z / n)
    radius = (
        z
        * math.sqrt(coverage * (1 - coverage) / n + z * z / (4 * n * n))
        / (1 + z * z / n)
    )
    return {
        "dimension": dimension,
        "evaluated": n,
        "attempted": total,
        "mean": float(np.mean(values)),
        "approximate_matched_mean_95_interval": (
            chi2.ppf([0.025, 0.975], n * dimension) / n
        ).tolist(),
        "pointwise_coverage": coverage,
        "ellipsoid_95_threshold": float(upper),
        "coverage_wilson_95_interval": [center - radius, center + radius],
        "covered": covered,
        "covered_per_attempt": covered / total,
    }


def run(seeds=64):
    if type(seeds) is not int or not 4 <= seeds <= 512:
        raise ValueError("integer seed count in [4,512] required")
    before = sources()
    profiles = []
    for profile in PROFILES:
        attempts = [trial(s, profile, check_replay=s == 0) for s in range(seeds)]
        profiles.append(
            {
                "profile": profile,
                "attempts": attempts,
                "completed": sum(a["status"] == "completed" for a in attempts),
                "statistics": {
                    key: metric_summary(attempts, key, dim)
                    for key, dim in (
                        ("joint_nees", 14),
                        ("relative_nees", 6),
                        ("gain_nees", 2),
                        ("last_nis", 3),
                    )
                },
            }
        )
    if sources() != before:
        raise ValueError("package changed during study")
    body = {
        "schema": "space-env.execution-consistency/1",
        "sources": before,
        "environment": environment_identity(),
        "driver_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "seeds": list(range(seeds)),
        "profiles": profiles,
        "reference_step_sec": 0.25,
        "times_sec": list(TIMES),
        "scope": "Synthetic conditional acceleration-gain nonlinear EKF study, central gravity and nominal mass flow only. Independent RK4 truth shares SI constants. One terminal statistic per seed; profiles paired, no pooled time samples. Chi-square bands approximate under matched nonlinear Gaussian assumptions only; pointwise intervals not simultaneous acceptance tests. Failures retained, blackout NIS unavailable. No flight calibration, physical thrust/mass/Isp identification, safety/Pc, mission success benchmark, LLM inference or training.",
    }
    return {**body, "sha256": digest(body)}


def audit(report):
    if not isinstance(report, dict) or report.get("sha256") != digest(
        {k: v for k, v in report.items() if k != "sha256"}
    ):
        raise ValueError("report seal mismatch")
    seeds = report.get("seeds")
    if (
        not isinstance(seeds, list)
        or not 4 <= len(seeds) <= 512
        or seeds != list(range(len(seeds)))
    ):
        raise ValueError("seed coverage mismatch")
    if [p.get("profile") for p in report.get("profiles", [])] != list(PROFILES):
        raise ValueError("profile coverage mismatch")
    for p in report["profiles"]:
        if [a.get("seed") for a in p.get("attempts", [])] != seeds:
            raise ValueError("attempt coverage mismatch")
    if (
        report.get("sources") != sources()
        or report.get("environment") != environment_identity()
    ):
        raise ValueError("source/environment mismatch")
    if run(len(seeds)) != report:
        raise ValueError("numerical replay mismatch")
    return {
        "profiles": len(PROFILES),
        "attempts": len(PROFILES) * len(seeds),
        "exact_numerical_replay": True,
        "report_sha256": report["sha256"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seeds", type=int, default=64)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output file")
    report = run(args.seeds)
    result = audit(report) if args.audit else {"sha256": report["sha256"]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(args.output, canonical_json(report))
    print(canonical_json(result))


if __name__ == "__main__":
    main()
