"""Paired internal-report timing on native forks; not a throughput benchmark."""

import argparse
import json
import time
from pathlib import Path

from space_env.industrial.adaptive_coverage import (
    AdaptiveCoverageSession,
    adaptive_policy,
)
from space_env.reference.operations import ReferenceDownlinkMission
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--case", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--coast-sec", type=float, default=60.0)
    p.add_argument("--warmup-calls", type=int, default=14)
    a = p.parse_args()
    if not 0 <= a.warmup_calls <= 512:
        p.error("warmup calls must be within 0..512")
    a.output.mkdir(parents=True, exist_ok=False)
    s = AdaptiveCoverageSession(json.loads(a.case.read_text())["configuration"])
    for i in range(a.warmup_calls):
        if s._done:
            break
        s.step(
            adaptive_policy(s.observe()),
            expected_revision=s.revision,
            idempotency_key=f"warmup-{i}",
        )
    runtimes = {name: s._runtime.fork() for name in ("materialized", "report-free")}
    original = ReferenceDownlinkMission.step

    def with_report(self, *args, **kwargs):
        kwargs["_emit_report"] = True
        return original(self, *args, **kwargs)

    results = {}
    try:
        for name, runtime in runtimes.items():
            ReferenceDownlinkMission.step = (
                with_report if name == "materialized" else original
            )
            start = time.perf_counter()
            runtime.advance(
                a.coast_sec,
                expected_revision=runtime.revision,
                idempotency_key="paired-coast",
            )
            elapsed = time.perf_counter() - start
            state = {
                "observation": runtime.observe(),
                "report": runtime.report(),
                "commands": runtime.command_status(),
            }
            result = {
                "state": state,
                "state_sha256": digest(state),
                "elapsed_sec": elapsed,
            }
            atomic_write(a.output / (name + ".json"), canonical_json(result))
            results[name] = result
    finally:
        ReferenceDownlinkMission.step = original
    valid = results["materialized"]["state"] == results["report-free"]["state"]
    summary = {
        "valid": valid,
        "coast_sec": a.coast_sec,
        "same_initial_native_fork": True,
        "wall_sec": {k: v["elapsed_sec"] for k, v in results.items()},
        "single_pair_speedup": results["materialized"]["elapsed_sec"]
        / results["report-free"]["elapsed_sec"],
        "scope": "One local paired native coast, same initial fork and physics. Full observation/report/commands parity; no statistical or whole-platform speed claim. Run in a dedicated process: reference report mode is patched temporarily.",
    }
    atomic_write(a.output / "summary.json", canonical_json(summary))
    print(canonical_json(summary))
    if not valid:
        raise ValueError("native report-mode parity failed")


if __name__ == "__main__":
    main()
