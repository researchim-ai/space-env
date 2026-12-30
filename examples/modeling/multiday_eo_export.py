"""Reconstruct the native order stream before exporting offline scheduling examples."""

import argparse
from pathlib import Path

from space_env.scaling.multiday_eo import verify_campaign
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def export(source, output):
    result = verify_campaign(source)
    orders = {o["id"]: o for o in result["orders"]}
    fleet = "fleet" in result["specification"]
    priorities = {o["id"]: o["priority"] for o in result["specification"]["orders"]}
    archive = result.get("archive")
    credits = (
        {
            key: p["available_sec"]
            for key, p in archive["products"].items()
            if p["on_time"]
        }
        if archive
        else {
            key: o["delivered_sec"]
            for key, o in orders.items()
            if o["status"] == "completed"
        }
    )
    decisions = result["decisions"]
    rows = []
    demonstrations = []
    credited = set()
    for i, decision in enumerate(decisions):
        view = decision["view"]
        rid = decision["selected"]
        following = decisions[i + 1]["view"] if i + 1 < len(decisions) else None
        end = following["time_sec"] if following else result["time_sec"]
        # Parallel dispatches may share a timestamp. Credit each ACK on
        # (current decision, next decision], including concurrent deliveries.
        deliveries = sorted(
            key for key, at in credits.items() if view["time_sec"] < at <= end
        )
        if credited.intersection(deliveries):
            raise ValueError("delivery credit mismatch")
        credited.update(deliveries)
        reward = sum(priorities[key] for key in deliveries)
        rows.append(
            {
                "observation": view,
                "action": rid,
                "reward": reward,
                **({"delivered_orders": deliveries} if fleet else {}),
                "elapsed_sec": end - view["time_sec"],
                "next_observation": following,
                "terminated": following is None,
            }
        )
        if len(credits) == len(orders) and len(view["options"]) > 1:
            demonstrations.append(
                {
                    "messages": [
                        {
                            "role": "system",
                            "content": "Choose one fleet action. Maximize priority available in the archive by deadline. Return its id as JSON."
                            if archive
                            else "Choose one available fleet action. Maximize priority delivered by deadline. Return its id as JSON."
                            if fleet
                            else "Choose one currently available order for the next operation. Maximize priority delivered by deadline. Return its id as JSON.",
                        },
                        {"role": "user", "content": canonical_json(view)},
                        {"role": "assistant", "content": canonical_json({"id": rid})},
                    ]
                }
            )
    if credited != set(credits):
        raise ValueError("missing delivery credit")
    dest = Path(output)
    dest.mkdir(parents=True, exist_ok=False)
    for name, items in (("rl", rows), ("sft", demonstrations)):
        if name == "rl" or items:
            atomic_write(
                dest / f"{name}.jsonl",
                "".join(canonical_json(row) + "\n" for row in items),
            )
    body = {
        "schema": "space-env.fleet-eo-data/1"
        if fleet
        else "space-env.multiday-eo-data/1",
        "campaign_sha256": result["sha256"],
        "orders": len(orders),
        "completed": result["completed"],
        **(
            {"reward_basis": "archive_on_time", "archive_on_time": len(credits)}
            if archive
            else {}
        ),
        "rl_steps": len(rows),
        "return": sum(row["reward"] for row in rows),
        "sft_choices": len(demonstrations),
        "rl_sha256": digest(rows),
        "sft_sha256": digest(demonstrations),
        "scope": "Offline scheduling examples. SFT includes nontrivial decisions in fully completed runs. No automatic split or optimality claim.",
    }
    atomic_write(dest / "manifest.json", canonical_json(body))
    return body


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(canonical_json(export(args.source, args.output)))
