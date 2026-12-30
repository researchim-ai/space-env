"""Audit public sensor views and separate trainer-only RTN tracking diagnostics."""

import argparse
import json
import math
from pathlib import Path

import numpy as np

from examples.modeling.audit_reactive_campaign import verify_policy_trace
from space_env.industrial.campaign import CampaignConfiguration
from space_env.llm.episode import sources
from space_env.navigation.rtn_missions import estimated_rtn_policy
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def audit(root):
    root = Path(root)
    report = json.loads((root / "report.json").read_text())
    expected = {"nominal", "delayed", "blackout", "cancel", "no_contact"}
    require(
        len(report["rows"]) == 5 and {r["profile"] for r in report["rows"]} == expected,
        "coverage mismatch",
    )
    identity = sources()
    checks = []
    for row in report["rows"]:
        folder = root / row["profile"]
        case = json.loads((folder / "privileged-case.json").read_text())
        record = json.loads((folder / "episode.json").read_text())
        diagnostics = json.loads((folder / "trainer-diagnostics.json").read_text())
        require(
            record["sha256"]
            == digest({k: v for k, v in record.items() if k != "sha256"}),
            "episode seal mismatch",
        )
        require(record["initial"]["sources"] == identity, "historical source mismatch")
        require(
            record["sha256"] == row["episode_sha256"]
            and record["metrics"] == row["metrics"]
            and diagnostics == row["diagnostics"],
            "report mismatch",
        )
        require(
            CampaignConfiguration.model_validate(case["configuration"]).model_dump(
                mode="json", by_alias=True
            )
            == record["initial"]["configuration"],
            "configuration mismatch",
        )
        require(
            record["metrics"]["success"] is (row["profile"] != "no_contact")
            and not record["call_budget_exhausted"],
            "unexpected delivery outcome",
        )
        verify_policy_trace(record, case["public_problem"], policy=estimated_rtn_policy)
        require(
            '"truth_state_si"' not in json.dumps(record["messages"]),
            "trainer truth leaked to messages",
        )
        views = [json.loads(record["messages"][1]["content"])["observation"]]
        views.extend(e["response"]["observation"] for e in record["events"])
        for view in views:
            public = view["native"]
            require("goal" not in public, "physical residual in public view")
            nav = public["navigation"]["a"]
            require(
                nav["prediction_profile"]["control"] == "rtn_finite_burn",
                "wrong estimator profile",
            )
            actor = next(
                e["values"]
                for e in public["entities"]
                if e["kind"] == "actor" and e["id"] == "a"
            )
            estimate = [
                actor[k]
                for k in ("r_x_m", "r_y_m", "r_z_m", "v_x_m_s", "v_y_m_s", "v_z_m_s")
            ]
            require(
                estimate == nav["estimate_si"],
                "actor state not projected from estimate",
            )
            covariance = np.asarray(nav["covariance_si"])
            require(
                np.max(np.abs(covariance - covariance.T)) < 1e-8
                and np.linalg.eigvalsh(covariance).min() >= -1e-8,
                "invalid covariance",
            )
            for packet in nav["received_samples"]:
                require(
                    packet["acquired_sec"]
                    <= packet["received_sec"] + 1e-9
                    <= public["time_sec"] + 2e-9,
                    "noncausal packet",
                )
        final = views[-1]["native"]["navigation"]["a"]
        require(
            final["estimate_si"] == diagnostics["estimate_si"]
            and final["covariance_si"] == diagnostics["covariance_si"],
            "diagnostic endpoint mismatch",
        )
        error = np.asarray(final["estimate_si"]) - diagnostics["truth_state_si"]
        require(
            abs(math.hypot(*error[:3]) - diagnostics["position_error_m"]) < 1e-9,
            "tracking error mismatch",
        )
        require(abs(diagnostics["mass_error_kg"]) < 1e-9, "fuel balance mismatch")
        require(
            diagnostics["executed_burn_sec"]
            == (10.0 if row["profile"] == "cancel" else 20.0),
            "burn/abort timing mismatch",
        )
        if row["profile"] == "blackout":
            require(
                diagnostics["accepted_measurements"] == 0,
                "blackout has accepted measurement",
            )
        for fmt in ("rl", "sft"):
            file = folder / (fmt + ".jsonl")
            if not file.exists():
                require(fmt == "sft" and row["profile"] != "nominal", "missing export")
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
        checks.append({"profile": row["profile"], "views": len(views), "passed": True})
    return {
        "checks": checks,
        "scope": "archive, current estimated-view projection, PSD/packet clocks, separate tracking diagnostics and exports; no global sensor calibration or LLM training",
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
