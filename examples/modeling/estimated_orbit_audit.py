"""Audit endpoint-only scoring, estimated public views and policy provenance."""

import argparse
import json
import math
from functools import partial
from pathlib import Path

import numpy as np

from examples.modeling.audit_reactive_campaign import verify_policy_trace
from examples.modeling.estimated_orbit_study import cases
from space_env.industrial.campaign import CampaignConfiguration
from space_env.llm.episode import sources
from space_env.navigation.orbit_control import orbit_control_policy
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def audit(root):
    root = Path(root)
    report = json.loads((root / "report.json").read_text())
    expected = {name: (case, variant) for name, case, variant in cases()}
    require(
        len(report["rows"]) == len(expected)
        and {r["name"] for r in report["rows"]} == set(expected),
        "coverage mismatch",
    )
    checks = []
    for row in report["rows"]:
        folder = root / row["name"]
        case = json.loads((folder / "privileged-case.json").read_text())
        recipe, variant = expected[row["name"]]
        require(case == recipe and row["variant"] == variant, "recipe mismatch")
        record = json.loads((folder / "episode.json").read_text())
        d = json.loads((folder / "trainer-diagnostics.json").read_text())
        require(
            record["sha256"]
            == digest({k: v for k, v in record.items() if k != "sha256"}),
            "seal mismatch",
        )
        require(record["initial"]["sources"] == sources(), "source mismatch")
        require(
            record["initial"]["configuration"]
            == CampaignConfiguration.model_validate(case["configuration"]).model_dump(
                mode="json", by_alias=True
            ),
            "configuration mismatch",
        )
        require(
            record["sha256"] == row["episode_sha256"]
            and record["metrics"] == row["metrics"]
            and row["diagnostics"] == d,
            "report mismatch",
        )
        require(
            not record["call_budget_exhausted"] and len(record["events"]) == 50,
            "decision budget mismatch",
        )
        verify_policy_trace(
            record,
            case["public_problem"],
            policy=partial(orbit_control_policy, variant=variant),
        )
        text = json.dumps(record["messages"])
        require(
            all(
                k not in text
                for k in (
                    "truth_state_si",
                    "execution_error",
                    "rotation_vector_rad",
                    "tracking_position_error_m",
                )
            ),
            "privileged data leaked",
        )
        views = [json.loads(record["messages"][1]["content"])["observation"]] + [
            e["response"]["observation"] for e in record["events"]
        ]
        for view in views:
            native = view["native"]
            require("goal" not in native, "physical goal residual leaked")
            nav = native["navigation"]["a"]
            actor = next(
                e["values"]
                for e in native["entities"]
                if e["kind"] == "actor" and e["id"] == "a"
            )
            require(
                [
                    actor[k]
                    for k in (
                        "r_x_m",
                        "r_y_m",
                        "r_z_m",
                        "v_x_m_s",
                        "v_y_m_s",
                        "v_z_m_s",
                    )
                ]
                == nav["estimate_si"],
                "actor state not projected from estimate",
            )
            p = np.asarray(nav["covariance_si"])
            require(
                np.max(np.abs(p - p.T)) < 1e-8 and np.linalg.eigvalsh(p).min() >= -1e-8,
                "invalid covariance",
            )
            for packet in nav["received_samples"]:
                require(
                    packet["acquired_sec"]
                    <= packet["received_sec"] + 1e-9
                    <= native["time_sec"] + 2e-9,
                    "noncausal packet",
                )
        final = views[-1]["native"]["navigation"]["a"]
        require(
            final["estimate_si"] == d["estimate_si"]
            and final["covariance_si"] == d["covariance_si"],
            "tracking endpoint mismatch",
        )
        target = case["public_problem"]["target_state_si"]
        pos = math.dist(d["truth_state_si"][:3], target[:3])
        vel = math.dist(d["truth_state_si"][3:], target[3:])
        require(
            abs(pos - d["position_error_m"]) < 1e-8
            and abs(vel - d["velocity_error_m_s"]) < 1e-10,
            "physical endpoint error mismatch",
        )
        success = pos <= 2.0 and vel <= 0.06 and d["burn_sec"] > 0
        require(
            success is d["endpoint_success"]
            and success is record["metrics"]["success"],
            "endpoint outcome mismatch",
        )
        require(
            record["metrics"]["terminal"] and record["metrics"]["time_sec"] == 100.0,
            "terminal epoch mismatch",
        )
        settings = case["configuration"]["scenario"]["definition"]["orbits"]["a"][
            "propulsion"
        ]
        error = settings["finite_burn_error"]
        mass = (
            settings["dry_mass_kg"]
            + settings["propellant_kg"]
            - 2.0
            * error["thrust_scale"]
            * d["burn_sec"]
            / (settings["isp_s"] * error["isp_scale"] * 9.80665)
        )
        require(
            abs(mass - d["actual_mass_kg"]) < 1e-9
            and abs(d["mass_balance_error_kg"]) < 1e-9,
            "mass accounting mismatch",
        )
        if case["profile"] == "blackout":
            require(d["accepted_measurements"] == 0, "blackout has measurements")
        for fmt in ("rl", "sft"):
            file = folder / (fmt + ".jsonl")
            if not file.exists():
                require(
                    fmt == "sft" and not (success and variant == "feedback"),
                    "missing export",
                )
                continue
            data = json.loads(file.read_text())
            require(
                data["source_record_sha256"] == record["sha256"]
                and data["messages"] == record["messages"]
                and data["policy_origin"] == "scripted_public",
                "export provenance mismatch",
            )
        checks.append(
            {
                "name": row["name"],
                "success": success,
                "public_views": len(views),
                "passed": True,
            }
        )
    return {
        "checks": checks,
        "scope": "archive/projection/causality/public policy and native terminal diagnostics; export performs native replay; shared synthetic central model, not competitor or flight qualification",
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
