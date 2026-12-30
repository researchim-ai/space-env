"""Frozen phased-fleet direct/continuation controls with separate profiled runs."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from space_env.llm.episode import sources
from space_env.scaling.benchmark import run_scale
from space_env.scaling.phased import phased_fleet_workload
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def manifest(horizon=7200.0):
    workloads = []
    for mode in ["nominal", "ground_outage"]:
        cfg = {
            "id": "phased-" + mode,
            "actors": 2,
            "planes": 2,
            "products": 6,
            "release_epochs": 3,
            "horizon_sec": horizon,
            "decision_sec": min(60.0, horizon / 12),
            "repeats": 1,
            "mode": mode,
            "min_completion_fraction": 0.25 if mode == "nominal" else 0.0,
        }
        w = phased_fleet_workload(cfg)
        w["comparison_group"] = w["id"]
        workloads.extend(
            [
                w,
                {
                    **w,
                    "id": w["id"] + "-resumed",
                    "resume_after_decisions": 3,
                    "resume_in_new_process": True,
                },
            ]
        )
    return {"id": "phased-fleet-profile", "workers": 2, "workloads": workloads}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--horizon-sec", type=float, default=7200.0)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    frozen = manifest(args.horizon_sec)
    atomic_write(args.output / "study-manifest.json", canonical_json(frozen))
    result = run_scale(frozen, args.output / "scale")
    controls = []
    for w in frozen["workloads"][::2]:
        input_path = args.output / (w["id"] + ".json")
        profile_path = args.output / (w["id"] + "-profile.json")
        atomic_write(input_path, canonical_json(w))
        subprocess.run(
            [
                sys.executable,
                "-m",
                "space_env.scaling.profiling",
                str(input_path),
                str(profile_path),
            ],
            check=True,
            timeout=w["timeout_sec"],
        )
        profile = json.loads(profile_path.read_text())
        assert profile["sha256"] == digest(
            {k: v for k, v in profile.items() if k != "sha256"}
        )
        original = next(row for row in result["rows"] if row["id"] == w["id"])
        measured = profile["result"]
        host = {"decision_wall_sec", "process_peak_rss_bytes"}
        parity = all(
            original.get(k) == measured[k]
            for k in ["trace_sha256", "native_backend_sha256", "verified_export_rows"]
        )
        parity &= {
            k: v for k, v in original.get("metrics", {}).items() if k not in host
        } == {k: v for k, v in measured["metrics"].items() if k not in host}
        controls.append(
            {
                "id": w["id"],
                "physical_and_trace_parity": parity,
                "profile_passed": measured["passed"],
                "profile": profile_path.name,
            }
        )
    body = {
        "schema": "space-env.phased-profile-study/1",
        "sources": sources(),
        "horizon_sec": args.horizon_sec,
        "scale_sha256": result["sha256"],
        "controls": controls,
        "scale_ok": result["ok"],
        "scope": "Two synthetic fixed-ephemeris J2-propagated actors, three ready/deadline epochs of preloaded metadata products; no EO generation or flight hardware. Direct and fresh-process continuation plus separately instrumented full replay/export. All failed service gates remain in denominator; profiler does not waive performance gates.",
    }
    atomic_write(
        args.output / "summary.json", canonical_json({**body, "sha256": digest(body)})
    )
    print(canonical_json({k: v for k, v in body.items() if k != "sources"}), flush=True)


if __name__ == "__main__":
    main()
