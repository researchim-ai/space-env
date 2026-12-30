"""Replay a fleet comparison and export decision-level offline RL trajectories."""

import argparse
from pathlib import Path

from space_env.llm.episode import _json
from space_env.scaling.multiday import verify_comparison
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def transitions(record):
    """Reward an acknowledged on-time product once on the completing action."""
    outcomes = {r["id"]: r for r in record["report"]["products"]}
    decisions = record["decisions"]
    rows = []
    for i, decision in enumerate(decisions):
        view = decision["view"]
        selected = decision["selected"]
        next_view = decisions[i + 1]["view"] if i + 1 < len(decisions) else None
        end = next_view["time_sec"] if next_view else record["summary"]["time_sec"]
        reward = 0
        if selected is not None:
            product = outcomes[selected]
            if (
                product["status"] == "delivered_on_time"
                and view["time_sec"] < product["completed_sec"] <= end
            ):
                reward = next(
                    p["priority"] for p in view["products"] if p["id"] == selected
                )
        rows.append(
            {
                "observation": view,
                "action": selected,
                "reward": reward,
                "elapsed_sec": end - view["time_sec"],
                "next_observation": next_view,
                "terminated": next_view is None,
            }
        )
    if sum(r["reward"] for r in rows) != record["summary"]["priority_delivered"]:
        raise ValueError("reward total differs from native delivery")
    return rows


def audit_calls(directory, decisions):
    paths = sorted(directory.glob("inference-*.json"))
    if len(paths) != len(decisions):
        raise ValueError("missing or extra inference evidence")
    seconds = []
    for i, (path, decision) in enumerate(zip(paths, decisions, strict=True)):
        saved = _json(path.read_text())
        response = saved["response"]
        view = decision["view"]
        index = _json(response["message"]["content"])
        if (
            path.name != f"inference-{i:04}.json"
            or saved["view_sha256"] != digest(view)
            or not saved["request"]["messages"][0]["content"].endswith(
                canonical_json(view)
            )
            or saved["request"]["model"] != response["model"]
            or response["model"] != "qwen3.5:4b"
            or response["done_reason"] != "stop"
            or type(index) is not int
            or not 0 <= index < len(view["products"])
            or view["products"][index]["id"] != decision["selected"]
        ):
            raise ValueError("inference evidence mismatch")
        seconds.append(response["total_duration"] / 1e9)
    return {
        "calls": len(seconds),
        "provider_seconds": sum(seconds),
        "max_seconds": max(seconds, default=None),
    }


def export(directory, output):
    directory, output = Path(directory), Path(output)
    result = verify_comparison(directory)
    summary = {}
    files = {}
    for policy, row in result["policies"].items():
        record = _json((directory / f"{policy}.json").read_text())
        if digest(record) != row["sha256"]:
            raise ValueError("record changed since replay")
        rows = transitions(record)
        files[policy] = "".join(canonical_json(r) + "\n" for r in rows)
        summary[policy] = {
            "steps": len(rows),
            "return": sum(r["reward"] for r in rows),
            "trajectory_sha256": digest(rows),
        }
        if policy == "agent" and any(directory.glob("inference-*.json")):
            summary[policy]["inference"] = audit_calls(directory, record["decisions"])
    output.mkdir(exist_ok=False, parents=True)
    for policy, content in files.items():
        atomic_write(output / f"{policy}.jsonl", content)
    manifest = {
        "schema": "space-env.multiday-rl/1",
        "comparison_sha256": result["sha256"],
        "policies": summary,
        "scope": "Decision epochs only. One common evaluation scene. No training split or inference attestation.",
    }
    atomic_write(output / "manifest.json", canonical_json(manifest))
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("output")
    args = parser.parse_args()
    print(canonical_json(export(args.directory, args.output)))
