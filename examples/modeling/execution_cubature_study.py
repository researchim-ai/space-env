"""Paired EKF/cubature study on seeds not used in the initial EKF diagnosis."""

import argparse
import hashlib
from pathlib import Path

from examples.modeling.execution_consistency_study import (
    PROFILES,
    metric_summary,
    trial,
)
from space_env.industrial.session import environment_identity
from space_env.llm.episode import sources
from space_env.simulation.snapshot import atomic_write, canonical_json, digest

METHODS = ("ekf", "cubature")


def run(seeds=64, start_seed=128):
    if (
        type(seeds) is not int
        or not 4 <= seeds <= 256
        or type(start_seed) is not int
        or not 0 <= start_seed <= 100000
    ):
        raise ValueError("bounded integer seed count [4,256] and start seed required")
    before = sources()
    profiles = []
    for profile in PROFILES:
        methods = []
        for method in METHODS:
            attempts = [
                trial(
                    seed,
                    profile,
                    prediction_method=method,
                    check_replay=seed == start_seed,
                )
                for seed in range(start_seed, start_seed + seeds)
            ]
            methods.append(
                {
                    "method": method,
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
        profiles.append({"profile": profile, "methods": methods})
    if before != sources():
        raise ValueError("package changed during comparison")
    body = {
        "schema": "space-env.execution-cubature-study/1",
        "sources": before,
        "environment": environment_identity(),
        "drivers_sha256": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (
                Path(__file__),
                Path(__file__).with_name("execution_consistency_study.py"),
            )
        },
        "seeds": list(range(start_seed, start_seed + seeds)),
        "profiles": profiles,
        "scope": "Paired synthetic nonlinear conditional acceleration-gain study; third-degree cubature Gaussian prediction versus EKF. Zero continuous process PSD, central gravity, nominal mass flow, fixed geometry, 16 seconds. Seed pairs share truth and measurement draws; no time/profile pooling. Default seeds 128..191 not used in initial diagnosis. Reference RK4 shares SI constants. Negative controls and failed attempts retained. Gaussian projection/chi-square bands approximate, not calibrated flight confidence, safety/Pc, physical thrust/mass/Isp identification or competitor superiority. No LLM training/inference or SFT/RL export.",
    }
    return {**body, "sha256": digest(body)}


def audit(report):
    if not isinstance(report, dict) or report.get("sha256") != digest(
        {k: v for k, v in report.items() if k != "sha256"}
    ):
        raise ValueError("comparison seal mismatch")
    seeds = report.get("seeds")
    if (
        not isinstance(seeds, list)
        or not 4 <= len(seeds) <= 256
        or any(type(s) is not int for s in seeds)
        or seeds != list(range(seeds[0], seeds[0] + len(seeds)))
    ):
        raise ValueError("seed coverage mismatch")
    if [p.get("profile") for p in report.get("profiles", [])] != list(PROFILES):
        raise ValueError("profile coverage mismatch")
    for p in report["profiles"]:
        if [m.get("method") for m in p.get("methods", [])] != list(METHODS):
            raise ValueError("method coverage mismatch")
        for m in p["methods"]:
            if [a.get("seed") for a in m.get("attempts", [])] != seeds:
                raise ValueError("attempt coverage mismatch")
    if (
        report.get("sources") != sources()
        or report.get("environment") != environment_identity()
    ):
        raise ValueError("source/environment mismatch")
    if run(len(seeds), seeds[0]) != report:
        raise ValueError("comparison numerical replay mismatch")
    return {
        "exact_numerical_replay": True,
        "attempts": len(seeds) * len(PROFILES) * len(METHODS),
        "report_sha256": report["sha256"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--seeds", type=int, default=64)
    parser.add_argument("--start-seed", type=int, default=128)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output")
    report = run(args.seeds, args.start_seed)
    result = audit(report) if args.audit else {"sha256": report["sha256"]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(args.output, canonical_json(report))
    print(canonical_json(result))


if __name__ == "__main__":
    main()
