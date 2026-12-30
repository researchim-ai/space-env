"""Fresh native optical bundle, synchronous/worker parity and stopped controls."""

import argparse
import hashlib
from pathlib import Path
from threading import Event
from time import perf_counter

from examples.modeling.usable_coverage_study import inputs
from space_env.industrial.bundle_worker import (
    BundleVerificationError,
    VerificationCancelled,
    verify_mission_isolated,
)
from space_env.industrial.workbench import (
    BundleReadLimits,
    MissionWorkbench,
    save_mission,
    verify_mission,
)
from space_env.llm.episode import sources
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_mission import compile_geo_mission


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    case = compile_geo_mission(*inputs("clear"))
    session = MissionWorkbench.from_geographic_case(case, transport={})
    while not session.episode.done:
        response = session.baseline_step(session.episode.observe()["revision"])
        if "error" in response:
            raise ValueError("native action rejected")
    record = session.record()
    assert record["metrics"]["success"]
    directory = args.output / "bundle"
    manifest = save_mission(record, directory)
    assert {"rl.jsonl", "sft.jsonl"} <= manifest["files"].keys()
    original = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.iterdir()
    }
    observations = []
    for mode, verifier in [
        ("synchronous", verify_mission),
        ("worker", verify_mission_isolated),
    ]:
        start = perf_counter()
        result = verifier(directory)
        observations.append(
            {"mode": mode, "seconds": perf_counter() - start, "verified": result}
        )
    assert observations[0]["verified"] == observations[1]["verified"]
    cancelled = Event()
    cancelled.set()
    controls = []
    for label, kwargs, expected in [
        (
            "byte-budget",
            {"limits": BundleReadLimits(max_total_bytes=1)},
            BundleVerificationError,
        ),
        ("deadline", {"timeout_sec": 0.000001}, TimeoutError),
        ("pre-cancelled", {"cancel_event": cancelled}, VerificationCancelled),
    ]:
        try:
            verify_mission_isolated(directory, **kwargs)
        except expected:
            controls.append(
                {"case": label, "error": expected.__name__, "accepted": False}
            )
        else:
            raise AssertionError("stopped or rejected verification accepted")
    assert original == {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.iterdir()
    }
    body = {
        "schema": "space-env.bundle-worker-study/1",
        "sources": sources(),
        "manifest_sha256": manifest["sha256"],
        "bundle_unchanged": True,
        "observations": observations,
        "controls": controls,
        "scope": "One short synthetic clear optical mission with native RL/SFT exports. Local timing includes fresh interpreter overhead; not an RSS/CPU sandbox or large-mission throughput qualification. No LLM inference or training.",
    }
    result = {**body, "sha256": digest(body)}
    atomic_write(args.output / "summary.json", canonical_json(result))
    print(canonical_json({k: v for k, v in body.items() if k != "sources"}))


if __name__ == "__main__":
    main()
