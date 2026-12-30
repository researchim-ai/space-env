"""Consolidate trusted local exports, preserving episodes and excluding ambiguous labels."""

import argparse
import json
from pathlib import Path

from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def resolve(rows):
    by_prompt = {}
    for row in rows:
        system, user, answer = row["messages"]
        if [m["role"] for m in (system, user, answer)] != [
            "system",
            "user",
            "assistant",
        ]:
            raise ValueError("invalid roles")
        options = json.loads(user["content"])["options"]
        choice = json.loads(answer["content"])["id"]
        if len(options) < 2 or choice not in {o["id"] for o in options}:
            raise ValueError("invalid choice")
        by_prompt.setdefault(digest([system, user]), {})[choice] = row
    clean = [
        next(iter(labels.values())) for labels in by_prompt.values() if len(labels) == 1
    ]
    return clean, {
        "raw": len(rows),
        "duplicates": len(rows) - sum(map(len, by_prompt.values())),
        "ambiguous_prompts": sum(len(labels) > 1 for labels in by_prompt.values()),
        "retained": len(clean),
    }


def collect(roots, output):
    episodes = {}
    labels = []
    for root in roots:
        paths = sorted(Path(root).glob("*/*-data/manifest.json"))
        if not paths:
            raise ValueError("no catalog exports")
        for path in paths:
            manifest = json.loads(path.read_text())
            if (
                manifest["schema"] != "space-env.fleet-eo-data/1"
                or manifest.get("reward_basis") != "archive_on_time"
            ):
                raise ValueError("unexpected data profile")
            campaign = manifest["campaign_sha256"]
            data = {}
            for name, count in (("rl", "rl_steps"), ("sft", "sft_choices")):
                file = path.parent / (name + ".jsonl")
                rows = (
                    [json.loads(line) for line in file.read_text().splitlines()]
                    if file.exists()
                    else []
                )
                if (
                    len(rows) != manifest[count]
                    or digest(rows) != manifest[name + "_sha256"]
                ):
                    raise ValueError(f"{name} export mismatch")
                data[name] = rows
            if campaign in episodes:
                if episodes[campaign]["manifest"] != manifest:
                    raise ValueError("inconsistent duplicate campaign")
                continue
            labels.extend(data["sft"])
            episodes[campaign] = {"manifest": manifest, "steps": data["rl"]}
    clean, stats = resolve(labels)
    body = {
        "episodes": len(episodes),
        "rl_steps": sum(len(e["steps"]) for e in episodes.values()),
        "sft": stats,
        "episodes_sha256": digest(list(episodes.values())),
        "sft_sha256": digest(clean),
    }
    dest = Path(output)
    dest.mkdir(parents=True, exist_ok=False)
    for name, rows in (("episodes", episodes.values()), ("sft", clean)):
        atomic_write(
            dest / (name + ".jsonl"),
            "".join(canonical_json(row) + "\n" for row in rows),
        )
    atomic_write(dest / "manifest.json", canonical_json(body))
    return body


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    parser.add_argument("roots", nargs="+")
    args = parser.parse_args()
    print(canonical_json(collect(args.roots, args.output)))
