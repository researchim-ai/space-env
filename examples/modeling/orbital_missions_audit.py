"""Audit orbital demonstration archives; native replay was performed on export."""

import argparse
import json
import math
from functools import partial
from pathlib import Path

from examples.modeling.audit_reactive_campaign import verify_policy_trace
from examples.modeling.orbital_missions_study import MISSIONS
from space_env.industrial.campaign import CampaignConfiguration
from space_env.llm.episode import sources
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.orbital_missions import orbital_mission_policy


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def audit(root):
    root = Path(root)
    report = json.loads((root / "report.json").read_text())
    expected = {(m, v) for m in MISSIONS for v in ("nominal", "wait", "wrong-sign")} | {
        ("no-fuel", "nominal")
    }
    require(
        len(report["rows"]) == 22
        and {(r["mission"], r["variant"]) for r in report["rows"]} == expected,
        "coverage mismatch",
    )
    checked = []
    identity = sources()
    for row in report["rows"]:
        folder = root / (row["mission"] + "-" + row["variant"])
        case = json.loads((folder / "privileged-case.json").read_text())
        record = json.loads((folder / "episode.json").read_text())
        native = json.loads((folder / "native-evaluation.json").read_text())
        require(
            record["sha256"]
            == digest({k: v for k, v in record.items() if k != "sha256"}),
            "episode seal mismatch",
        )
        require(record["initial"]["sources"] == identity, "historical source mismatch")
        require(
            record["sha256"] == row["episode_sha256"]
            and record["metrics"] == row["metrics"]
            and native == row["native_evaluation"],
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
            policy=partial(orbital_mission_policy, variant=row["variant"]),
        )
        last = record["events"][-1]["response"]["observation"]
        actor = next(
            e["values"]
            for e in last["native"]["entities"]
            if e["kind"] == "actor" and e["id"] == "a"
        )
        state = [
            actor[k]
            for k in ("r_x_m", "r_y_m", "r_z_m", "v_x_m_s", "v_y_m_s", "v_z_m_s")
        ]
        require(
            state == native["orbit"]["state_si"],
            "state differs from replayed public endpoint",
        )
        require(
            native["orbit"]["mass_kg"] == actor["mass_kg"]
            and native["orbit"]["propellant_kg"] == actor["propellant_kg"],
            "mass differs from replayed public endpoint",
        )
        propulsion = case["configuration"]["scenario"]["definition"]["orbits"]["a"][
            "propulsion"
        ]
        dv = sum(
            math.hypot(*c["command"]["impulse"]["delta_v_m_s"])
            for c in native["commands"]
            if c["status"] == "completed" and c["command"]["kind"] == "impulse"
        )
        mass = (propulsion["dry_mass_kg"] + propulsion["propellant_kg"]) * math.exp(
            -dv / (propulsion["isp_s"] * 9.80665)
        )
        require(abs(actor["mass_kg"] - mass) < 1e-9, "rocket mass balance mismatch")
        require(
            abs(native["rocket_mass_error_kg"]) < 1e-9, "reported mass balance mismatch"
        )
        if success:
            require(
                native["goal"]["success"]
                and all(
                    e["response"]["feedback"]["accepted"] for e in record["events"]
                ),
                "successful baseline contains rejection",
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
        "scope": "archive integrity, public analytical policy, replay endpoint and rocket mass balance; not independent flight calibration or an extra native replay",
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
