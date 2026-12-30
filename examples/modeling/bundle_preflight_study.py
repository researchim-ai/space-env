"""Same native replay, early corruption rejection; local operation counts, not an SLA."""

import argparse
import json
import shutil
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from examples.modeling.usable_coverage_study import inputs
from space_env.industrial import workbench
from space_env.industrial.workbench import (
    MissionWorkbench,
    mission_report,
    mission_timeline,
)
from space_env.llm.episode import sources
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_mission import compile_geo_mission


def prepare_training(record):
    return workbench.prepare_training(record)


def reference_verify(output):
    directory = Path(output)
    manifest = json.loads((directory / "manifest.json").read_text())
    if manifest.get("schema") != "space-env.mission-workbench-bundle/1" or manifest.get(
        "sha256"
    ) != digest({k: v for k, v in manifest.items() if k != "sha256"}):
        raise ValueError("bundle manifest mismatch")
    record = json.loads((directory / "episode.json").read_text())
    prepared = prepare_training(record)
    record, verified = prepared["record"], prepared["verified"]
    report = mission_report(record)
    expected = {"episode.json", "report.json", "timeline.json", "rl.jsonl"} | (
        {"sft.jsonl"} if report["sft_eligible"] else set()
    )
    if "data_sources" in report:
        expected.add("data-sources.json")
    if set(manifest["files"]) != expected or {
        p.name for p in directory.iterdir()
    } != expected | {"manifest.json"}:
        raise ValueError("bundle file coverage mismatch")
    if (
        manifest["verified"] != verified
        or manifest["record_sha256"] != record["sha256"]
        or manifest["scope"] != report["scope"]
    ):
        raise ValueError("bundle provenance mismatch")
    for name in expected:
        if (
            digest(json.loads((directory / name).read_text()))
            != manifest["files"][name]
        ):
            raise ValueError("bundle content mismatch")
    if json.loads((directory / "report.json").read_text()) != report or json.loads(
        (directory / "timeline.json").read_text()
    ) != mission_timeline(record):
        raise ValueError("bundle public summary mismatch")
    if (
        "data_sources" in report
        and json.loads((directory / "data-sources.json").read_text())
        != report["data_sources"]
    ):
        raise ValueError("bundle data source notices mismatch")
    for format, row in prepared["rows"].items():
        if (canonical_json(row) + "\n").encode() != (
            directory / (format + ".jsonl")
        ).read_bytes():
            raise ValueError("bundle training export mismatch")
    return verified


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    case = compile_geo_mission(*inputs("clear"))
    w = MissionWorkbench.from_geographic_case(case, transport={})
    while not w.episode.done:
        response = w.baseline_step(w.episode.observe()["revision"])
        if "error" in response:
            raise ValueError("native action rejected")
    record = w.record()
    assert record["metrics"]["success"]
    atomic_write(args.output / "case.json", canonical_json(case))
    workbench.save_mission(record, args.output / "valid")
    original = workbench.prepare_training
    rows = []
    for scenario in ["valid", "bad-checksum", "resealed-summary"]:
        directory = args.output / scenario
        if scenario != "valid":
            shutil.copytree(args.output / "valid", directory)
        if scenario != "valid":
            report = json.loads((directory / "report.json").read_text())
            report["time_sec"] = 999.0
            (directory / "report.json").write_text(canonical_json(report))
            if scenario == "resealed-summary":
                manifest = json.loads((directory / "manifest.json").read_text())
                manifest["files"]["report.json"] = digest(report)
                manifest["sha256"] = digest(
                    {k: v for k, v in manifest.items() if k != "sha256"}
                )
                (directory / "manifest.json").write_text(canonical_json(manifest))
        row = {"scenario": scenario}
        for name, verifier in [
            ("original-order", reference_verify),
            ("preflight", workbench.verify_mission),
        ]:
            calls = []

            def counted(value, _calls=calls):
                _calls.append(True)
                return original(value)

            start = perf_counter()
            with patch.object(workbench, "prepare_training", counted):
                try:
                    result = verifier(directory)
                    accepted = True
                    assert result["valid"]
                except ValueError:
                    accepted = False
            row[name] = {
                "native_replays": len(calls),
                "seconds": perf_counter() - start,
                "accepted": accepted,
            }
        assert (
            row["original-order"]["accepted"]
            == row["preflight"]["accepted"]
            == (scenario == "valid")
        )
        assert row["preflight"]["native_replays"] == (
            0 if scenario == "bad-checksum" else 1
        )
        assert row["original-order"]["native_replays"] == 1
        rows.append(row)
        print(canonical_json(row), flush=True)
    body = {
        "schema": "space-env.bundle-preflight-study/1",
        "rows": rows,
        "sources": sources(),
        "scope": "Original verification order versus preflight on one short synthetic optical mission. Valid and fully resealed summaries still execute native replay. Local timings, not general speed or latency SLA. Corrupt bundles are retained as negative fixtures, never training inputs.",
    }
    atomic_write(
        args.output / "summary.json", canonical_json({**body, "sha256": digest(body)})
    )


if __name__ == "__main__":
    main()
