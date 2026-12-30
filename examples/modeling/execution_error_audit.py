"""Audit constant execution-error archives and separation from nominal EKF inputs."""

import argparse
import json
import math
from pathlib import Path

import numpy as np

from examples.modeling.audit_reactive_campaign import verify_policy_trace
from examples.modeling.execution_error_study import cases
from space_env.industrial.campaign import CampaignConfiguration
from space_env.llm.episode import sources
from space_env.navigation.rtn_missions import estimated_rtn_policy
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def require(condition, message):
    if not condition:
        raise ValueError(message)


def audit(root):
    root = Path(root)
    report = json.loads((root / "report.json").read_text())
    expected = dict(cases())
    require(
        len(report["rows"]) == len(expected)
        and {r["name"] for r in report["rows"]} == set(expected),
        "coverage mismatch",
    )
    checks = []
    for row in report["rows"]:
        folder = root / row["name"]
        case = json.loads((folder / "privileged-case.json").read_text())
        require(case == expected[row["name"]], "recipe mismatch")
        record = json.loads((folder / "episode.json").read_text())
        diagnostics = json.loads((folder / "trainer-diagnostics.json").read_text())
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
            row["episode_sha256"] == record["sha256"]
            and row["metrics"] == record["metrics"]
            and row["diagnostics"] == diagnostics,
            "report mismatch",
        )
        require(
            record["metrics"]["success"] is (case["profile"] != "no_contact")
            and not record["call_budget_exhausted"],
            "unexpected delivery outcome",
        )
        verify_policy_trace(record, case["public_problem"], policy=estimated_rtn_policy)
        text = json.dumps(record["messages"])
        require(
            all(
                k not in text
                for k in (
                    "execution_error",
                    "rotation_vector_rad",
                    "truth_state_si",
                    "requested_isp_s",
                )
            ),
            "privileged data in agent messages",
        )
        views = [json.loads(record["messages"][1]["content"])["observation"]]
        views += [e["response"]["observation"] for e in record["events"]]
        for view in views:
            public = view["native"]
            require("goal" not in public, "physical goal leaked")
            nav = public["navigation"]["a"]
            actor = next(
                e["values"]
                for e in public["entities"]
                if e["id"] == "a" and e["kind"] == "actor"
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
                "true state substituted for estimate",
            )
            p = np.asarray(nav["covariance_si"])
            require(
                np.max(np.abs(p - p.T)) < 1e-8 and np.linalg.eigvalsh(p).min() >= -1e-8,
                "invalid covariance",
            )
        final = views[-1]["native"]["navigation"]["a"]
        require(
            final["estimate_si"] == diagnostics["estimate_si"]
            and final["covariance_si"] == diagnostics["covariance_si"],
            "diagnostics endpoint mismatch",
        )
        require(
            abs(
                math.dist(diagnostics["truth_state_si"][:3], final["estimate_si"][:3])
                - diagnostics["position_error_m"]
            )
            < 1e-9,
            "tracking error mismatch",
        )
        propulsion = case["configuration"]["scenario"]["definition"]["orbits"]["a"][
            "propulsion"
        ]
        error = propulsion["finite_burn_error"]
        burn = next(m for m in diagnostics["maneuvers"] if m["kind"] == "finite_burn")
        execution = burn["execution"]
        require(
            execution["execution_error"] == error
            and execution["requested_thrust_n"] == 0.5,
            "execution provenance mismatch",
        )
        require(
            execution["thrust_n"] == 0.5 * error["thrust_scale"]
            and execution["isp_s"] == propulsion["isp_s"] * error["isp_scale"],
            "actual propulsion mismatch",
        )
        duration = 10.0 if case["profile"] == "cancel" else 20.0
        require(
            diagnostics["executed_burn_sec"] == duration, "abort accounting mismatch"
        )
        mass = (
            propulsion["dry_mass_kg"]
            + propulsion["propellant_kg"]
            - execution["thrust_n"] * duration / (execution["isp_s"] * 9.80665)
        )
        require(
            abs(diagnostics["actual_mass_kg"] - mass) < 1e-9
            and abs(diagnostics["mass_balance_error_kg"]) < 1e-9,
            "mass accounting mismatch",
        )
        for fmt in ("rl", "sft"):
            file = folder / (fmt + ".jsonl")
            if not file.exists():
                require(
                    fmt == "sft" and row["name"] != "nominal", "missing training export"
                )
                continue
            data = json.loads(file.read_text())
            require(
                data["source_record_sha256"] == record["sha256"]
                and data["messages"] == record["messages"]
                and data["policy_origin"] == "scripted_public",
                "training provenance mismatch",
            )
        checks.append({"name": row["name"], "public_views": len(views), "passed": True})
    return {
        "checks": checks,
        "scope": "recipe/archive/public estimated-view and biased mass audit; export performs native cold replay; not flight calibration or bias-estimation validation",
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
