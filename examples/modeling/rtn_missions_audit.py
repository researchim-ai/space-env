"""Integrity and physics-accounting audit of RTN studies; exports replay natively."""

import argparse
import json
import math
from functools import partial
from pathlib import Path

from examples.modeling.audit_reactive_campaign import verify_policy_trace
from space_env.industrial.campaign import CampaignConfiguration
from space_env.llm.episode import sources
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.rtn_missions import AXES, rtn_mission_policy


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def audit(root):
    root = Path(root)
    report = json.loads((root / "report.json").read_text())
    expected = {
        (m, v) for m in AXES for v in ("nominal", "wait", "short", "reverse", "cancel")
    } | {("frozen-direction", "frozen"), ("no-fuel", "nominal")}
    require(
        len(report["rows"]) == 27
        and {(r["mission"], r["variant"]) for r in report["rows"]} == expected,
        "coverage mismatch",
    )
    checked = []
    identity = sources()
    for row in report["rows"]:
        folder = root / (row["mission"] + "-" + row["variant"])
        record = json.loads((folder / "episode.json").read_text())
        case = json.loads((folder / "privileged-case.json").read_text())
        native = json.loads((folder / "native-evaluation.json").read_text())
        require(
            record["sha256"]
            == digest({k: v for k, v in record.items() if k != "sha256"}),
            "episode seal mismatch",
        )
        require(record["initial"]["sources"] == identity, "historical source mismatch")
        require(
            record["sha256"] == row["episode_sha256"]
            and native == row["native_evaluation"]
            and record["metrics"] == row["metrics"],
            "report mismatch",
        )
        require(
            CampaignConfiguration.model_validate(case["configuration"]).model_dump(
                mode="json", by_alias=True
            )
            == record["initial"]["configuration"],
            "configuration mismatch",
        )
        success = row["variant"] == "nominal" and row["mission"] != "no-fuel"
        require(
            record["metrics"]["success"] is success
            and not record["call_budget_exhausted"],
            "unexpected outcome",
        )
        verify_policy_trace(
            record,
            case["public_problem"],
            policy=partial(rtn_mission_policy, variant=row["variant"]),
        )
        view = record["events"][-1]["response"]["observation"]["native"]
        actor = next(
            e["values"]
            for e in view["entities"]
            if e["kind"] == "actor" and e["id"] == "a"
        )
        state = [
            actor[k]
            for k in ("r_x_m", "r_y_m", "r_z_m", "v_x_m_s", "v_y_m_s", "v_z_m_s")
        ]
        require(
            state == native["orbit"]["state_si"]
            and actor["mass_kg"] == native["orbit"]["mass_kg"],
            "endpoint mismatch",
        )
        reference = native["reference"]
        require(
            math.dist(state[:3], reference["state_si"][:3]) < 0.02
            and math.dist(state[3:], reference["state_si"][3:]) < 2e-5,
            "reference trajectory mismatch",
        )
        cancels = [
            m["time_sec"] for m in native["maneuvers"] if m["kind"] == "burn_cancelled"
        ]
        burns = [m for m in native["maneuvers"] if m["kind"] == "finite_burn"]
        duration = sum(
            min([m["end_sec"], *[t for t in cancels if t >= m["time_sec"]]])
            - m["time_sec"]
            for m in burns
        )
        require(duration == native["executed_burn_sec"], "burn time mismatch")
        spec = case["public_problem"]
        expected_mass = (
            90 + spec["propellant_kg"] - spec["thrust_n"] * duration / (300 * 9.80665)
        )
        require(
            abs(expected_mass - actor["mass_kg"]) < 1e-9
            and abs(expected_mass - reference["mass_kg"]) < 1e-9,
            "constant flow mismatch",
        )
        if burns and row["variant"] != "frozen":
            require(
                all(m.get("steering_frame") == "RTN" for m in burns),
                "steering frame mismatch",
            )
        for fmt in ("rl", "sft"):
            file = folder / (fmt + ".jsonl")
            if not file.exists():
                require(fmt == "sft" and not success, "missing training export")
                continue
            exported = json.loads(file.read_text())
            require(
                exported["source_record_sha256"] == record["sha256"]
                and exported["messages"] == record["messages"],
                "training source mismatch",
            )
            require(
                exported["policy_origin"] == "scripted_public",
                "policy provenance mismatch",
            )
            require(fmt != "sft" or success, "failed SFT example")
        checked.append(
            {"mission": row["mission"], "variant": row["variant"], "passed": True}
        )
    return {
        "checks": checked,
        "scope": "archive/public policy, independent trajectory comparison, actual burn/cancel duration and constant-flow mass; native replay performed by export_training, not flight calibration",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    result = audit(args.root)
    atomic_write(args.root / "audit.json", canonical_json(result))
    print(canonical_json(result))


if __name__ == "__main__":
    main()
