"""Local admission/memory observations on a native synthetic optical bundle."""

import argparse
import gc
import json
import shutil
import tracemalloc
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from examples.modeling.usable_coverage_study import inputs
from space_env.industrial import workbench
from space_env.industrial.workbench import BundleReadLimits, MissionWorkbench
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
    directory = args.output / "valid"
    manifest = workbench.save_mission(record, directory)
    assert {"rl.jsonl", "sft.jsonl"} <= manifest["files"].keys()
    sizes = {p.name: p.stat().st_size for p in directory.iterdir()}
    exact = BundleReadLimits(
        max_file_bytes=max(sizes.values()),
        max_total_bytes=sum(sizes.values()),
        max_manifest_bytes=sizes["manifest.json"],
    )
    actual = workbench.prepare_training
    calls = []

    def counted(value):
        calls.append(True)
        return actual(value)

    with patch.object(workbench, "prepare_training", counted):
        verified = workbench.verify_mission(directory, limits=exact)
    assert verified["valid"] and len(calls) == 1
    memory = []
    # These are Python allocator observations for preflight only. No claims
    # about peak replay RSS, large-constellation throughput or old-code speed.
    for retain in (True, False):
        for repeat in range(3):
            gc.collect()
            tracemalloc.start()
            start = perf_counter()
            _, documents, hashes = workbench._bundle_preflight(
                directory, exact, retain_documents=retain
            )
            elapsed = perf_counter() - start
            current, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            assert hashes.keys() == sizes.keys()
            memory.append(
                {
                    "retain_documents": retain,
                    "repeat": repeat,
                    "retained_documents": sorted(documents),
                    "traced_current_bytes": current,
                    "traced_peak_bytes": peak,
                    "seconds": elapsed,
                }
            )
            del documents

    oversized = args.output / "oversized"
    shutil.copytree(directory, oversized)
    with (oversized / "timeline.json").open("wb") as stream:
        stream.truncate(exact.max_file_bytes + 1)
    with patch.object(workbench, "prepare_training", counted):
        before = len(calls)
        try:
            workbench.verify_mission(oversized, limits=exact)
        except ValueError as exc:
            rejection = str(exc)
        else:
            raise AssertionError("over-budget bundle accepted")
    assert len(calls) == before
    assert "limit" in rejection
    body = {
        "schema": "space-env.bundle-limits-study/1",
        "sources": sources(),
        "record_sha256": record["sha256"],
        "success": True,
        "verified": verified,
        "sizes": sizes,
        "exact_limits": exact.model_dump(),
        "valid_native_replays": 1,
        "oversized_native_replays": 0,
        "oversized_rejection": rejection,
        "memory_observations": memory,
        "scope": "One short synthetic clear optical mission; native export and full replay. Tracemalloc covers preflight only, not process RSS or replay. Input byte/depth admission is not a worker sandbox, streaming JSON parser, archive importer or hardware accuracy qualification.",
    }
    result = {**body, "sha256": digest(body)}
    atomic_write(args.output / "summary.json", canonical_json(result))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
