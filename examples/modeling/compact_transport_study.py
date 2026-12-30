"""Paired transport study; scripted teacher sees FULL PUBLIC data in both arms.

This measures canonical UTF8 bytes and physical/replay parity, not LLM quality.
"""

import argparse
import json
from pathlib import Path

from examples.modeling.geodata_mission_study import inputs
from space_env.industrial.compact import READ_TOOL, size
from space_env.industrial.workbench import (
    MissionWorkbench,
    mission_timeline,
    save_mission,
    select_action,
    verify_mission,
)
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_mission import compile_geo_mission


def references(value):
    if isinstance(value, dict):
        if "reference_id" in value:
            yield value
        for child in value.values():
            yield from references(child)
    elif isinstance(value, list):
        for child in value:
            yield from references(child)


def measurements(record):
    initial = json.loads(record["messages"][1]["content"])["observation"]
    observations = [
        initial,
        *[
            e["response"]["observation"]
            for e in record["events"]
            if "observation" in e["response"]
        ],
    ]
    return {
        "messages_bytes": size(record["messages"]),
        "observation_bytes": [size(v) for v in observations],
        "response_bytes": [size(e["response"]) for e in record["events"]],
        "record_bytes": size(record),
        "calls": len(record["events"]),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    case = compile_geo_mission(*inputs())
    atomic_write(a.output / "case.json", canonical_json(case))
    full = MissionWorkbench.from_geographic_case(case)
    compact = MissionWorkbench.from_geographic_case(case, transport={})
    benches = {"full": full, "compact": compact}
    # An explicit bounded public read, recorded in compact messages only.
    d = next(references(compact.episode.observe()))
    before = compact.episode._session.checkpoint()
    read = compact.step(
        "read-detail",
        {"expected_revision": 0, "reference_id": d["reference_id"], "max_chars": 1024},
        owner="scripted_public",
        name=READ_TOOL,
    )
    if "error" in read or compact.episode._session.checkpoint() != before:
        raise ValueError("read changed native state or failed")
    while not full.episode.done:
        view = full.episode._session.observe()
        rev = view["revision"]
        action = select_action(view, full.contract, "reactive")
        for w in benches.values():
            result = w.step(
                f"step-{rev}",
                {
                    "expected_revision": rev,
                    "idempotency_key": f"decision-{rev}",
                    "action": action,
                },
                owner="scripted_public",
            )
            if "error" in result:
                raise ValueError("paired native action rejected")
        if full.episode._session.checkpoint() != compact.episode._session.checkpoint():
            raise ValueError("native state differs across transports")
        print("revision", rev + 1, flush=True)
    records = {name: w.record() for name, w in benches.items()}
    for name, record in records.items():
        atomic_write(a.output / (name + "-record.json"), canonical_json(record))
    if not all(r["metrics"]["success"] for r in records.values()):
        raise ValueError("reachable control did not succeed")
    if mission_timeline(records["full"]) != mission_timeline(records["compact"]):
        raise ValueError("full operator timeline changed")
    rows = {}
    for name, record in records.items():
        save_mission(record, a.output / name)
        verified = verify_mission(a.output / name)
        rows[name] = {
            **measurements(record),
            "verified": verified,
            "record_sha256": record["sha256"],
        }
    atomic_write(
        a.output / "study.json",
        canonical_json(
            {
                "schema": "space-env.compact-transport-study/1",
                "case_sha256": case["sha256"],
                "arms": rows,
                "final_checkpoint_equal": records["full"]["final"]
                == records["compact"]["final"],
                "metrics_equal": records["full"]["metrics"]
                == records["compact"]["metrics"],
                "operator_timeline_equal": True,
                "messages_byte_reduction_fraction": 1
                - rows["compact"]["messages_bytes"] / rows["full"]["messages_bytes"],
                "scope": "Same full-public scripted teacher and physical actions in both arms; one extra read in compact arm. Canonical JSON UTF8 bytes, not tokenizer/context or model performance. Larger trainer record retains full public audit. No LLM inference/training, real imagery or flight validation.",
                "source_sha256": digest(records["compact"]["initial"]["sources"]),
            }
        ),
    )
    print("saved", a.output, flush=True)


if __name__ == "__main__":
    main()
