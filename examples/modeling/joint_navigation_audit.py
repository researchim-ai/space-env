"""Exact local replay audit of the declared matched-linear Monte Carlo study."""

import argparse
import json
from pathlib import Path

from examples.modeling.joint_navigation_study import run
from space_env.llm.episode import sources
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def audit(report):
    body = {k: v for k, v in report.items() if k != "sha256"}
    if report.get("sha256") != digest(body):
        raise ValueError("study seal mismatch")
    if report.get("sources") != sources():
        raise ValueError("study source mismatch")
    seeds = report.get("seeds", [])
    if seeds != list(range(len(seeds))) or not 32 <= len(seeds) <= 4096:
        raise ValueError("study seed coverage mismatch")
    profiles = report.get("profiles", [])
    identities = {(p["initial_correlation"], p["relative_aiding"]) for p in profiles}
    if len(profiles) != 6 or identities != {
        (r, a) for r in (-0.9, 0.0, 0.9) for a in (False, True)
    }:
        raise ValueError("study profile coverage mismatch")
    for profile in profiles:
        if [a["seed"] for a in profile["attempts"]] != seeds:
            raise ValueError("study attempt coverage mismatch")
    expected = run(len(seeds))
    if report != expected:
        raise ValueError("study numerical replay mismatch")
    return {
        "study_sha256": report["sha256"],
        "profiles": len(profiles),
        "attempts": sum(len(p["attempts"]) for p in profiles),
        "exact_replay": True,
        "scope": "same implementation/source exact replay and declared seed/profile coverage; independent statistical/analytic checks live in tests; not external physics validation",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new audit output")
    result = audit(json.loads(args.report.read_text()))
    atomic_write(args.output, canonical_json(result))
    print(canonical_json(result))


if __name__ == "__main__":
    main()
