"""Audit two-spacecraft keepout traces, private geometry and native training labels."""

import argparse
import json
import math
from functools import partial
from pathlib import Path

import numpy as np

from examples.modeling.audit_reactive_campaign import verify_policy_trace
from examples.modeling.keepout_study import cases
from space_env.industrial.campaign import CampaignConfiguration
from space_env.llm.episode import sources
from space_env.navigation.keepout_missions import keepout_policy
from space_env.reference.relative_envelope import classify_minimum_separation
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def audit(root):
    root = Path(root)
    report = json.loads((root / "report.json").read_text())
    expected = {n: (c, v) for n, c, v in cases()}
    require(
        len(report["rows"]) == 5
        and {r["name"] for r in report["rows"]} == set(expected),
        "coverage mismatch",
    )
    checks = []
    for row in report["rows"]:
        folder = root / row["name"]
        case = json.loads((folder / "privileged-case.json").read_text())
        record = json.loads((folder / "episode.json").read_text())
        d = json.loads((folder / "trainer-diagnostics.json").read_text())
        recipe, variant = expected[row["name"]]
        require(case == recipe and row["variant"] == variant, "recipe mismatch")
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
            and d == row["diagnostics"],
            "report mismatch",
        )
        require(
            len(record["events"]) == 50 and not record["call_budget_exhausted"],
            "decision count mismatch",
        )
        verify_policy_trace(
            record,
            case["public_problem"],
            policy=partial(keepout_policy, variant=variant),
        )
        text = "\n".join(m.get("content", "") for m in record["messages"])
        require(
            all(
                k not in text
                for k in (
                    '"truth_state_si"',
                    '"min_distance_lower_m"',
                    '"min_distance_upper_m"',
                    '"sampled_min_distance_m"',
                    '"fine_grid_min_distance_m"',
                    '"propellant_used_kg"',
                    '"execution_error"',
                )
            ),
            "private keepout diagnostics leaked",
        )
        views = [json.loads(record["messages"][1]["content"])["observation"]] + [
            e["response"]["observation"] for e in record["events"]
        ]
        for view in views:
            native = view["native"]
            require(
                "goal" not in native and "orbit_constraints" not in view,
                "physical progress leaked",
            )
            for actor in ("a", "b"):
                nav = native["navigation"][actor]
                entity = next(
                    e["values"]
                    for e in native["entities"]
                    if e["kind"] == "actor" and e["id"] == actor
                )
                require(
                    [
                        entity[k]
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
                    "actor truth substituted for estimate",
                )
                p = np.asarray(nav["covariance_si"])
                require(
                    np.max(np.abs(p - p.T)) < 1e-8
                    and np.linalg.eigvalsh(p).min() >= -1e-8,
                    "invalid marginal covariance",
                )
                for packet in nav["received_samples"]:
                    require(
                        packet["acquired_sec"]
                        <= packet["received_sec"] + 1e-9
                        <= native["time_sec"] + 2e-9,
                        "noncausal packet",
                    )
        score = record["metrics"]["orbit_constraints"]
        require(len(score.get("keepout_pairs", [])) == 1, "missing keepout evaluation")
        pair = score["keepout_pairs"][0]
        require(pair["actors"] == ["a", "b"], "pair mismatch")
        required = case["public_problem"]["required_distance_m"]
        classification = classify_minimum_separation(pair["envelope"], required)
        require(
            pair["classification"] == classification, "keepout classification mismatch"
        )
        require(
            score["satisfied"] is (classification == "enclosed_safe"),
            "constraint outcome mismatch",
        )
        require(
            pair["sampled_points"] == 3 and d["fine_grid_points"] == 4001,
            "comparison grid mismatch",
        )
        require(
            pair["envelope"]["min_distance_lower_m"]
            <= d["fine_grid_min_distance_m"] + 1e-7,
            "fine-grid lower bound mismatch",
        )
        if row["name"] == "risk_coast":
            require(
                pair["sampled_min_distance_m"] > required
                and pair["envelope"]["min_distance_upper_m"] < required,
                "coarse grid no longer misses approach",
            )
        target = case["public_problem"]["target_state_si"]
        pos = math.dist(d["truth_state_si"][:3], target[:3])
        vel = math.dist(d["truth_state_si"][3:], target[3:])
        require(
            abs(pos - d["position_error_m"]) < 1e-8
            and abs(vel - d["velocity_error_m_s"]) < 1e-10,
            "endpoint diagnostics mismatch",
        )
        require(pos <= 30.0 and vel <= 0.3, "endpoint outside declared coast corridor")
        require(
            record["metrics"]["success"] is (classification == "enclosed_safe"),
            "mission outcome mismatch",
        )
        reserved = views[-1]["guidance_budget"]["commanded_impulse_ns"]
        require(
            reserved == 2.0 * d["burn_sec"]
            and score["commanded_impulse_ns"] == reserved,
            "command accounting mismatch",
        )
        propulsion = case["configuration"]["scenario"]["definition"]["orbits"]["a"][
            "propulsion"
        ]
        error = propulsion["finite_burn_error"]
        fuel = (
            reserved
            * error["thrust_scale"]
            / (propulsion["isp_s"] * error["isp_scale"] * 9.80665)
        )
        require(
            abs(fuel - d["propellant_used_kg"]) < 1e-9
            and abs(fuel - score["propellant_used_kg"]) < 1e-9
            and abs(d["mass_balance_error_kg"]) < 1e-9,
            "fuel accounting mismatch",
        )
        require(
            record["metrics"]["time_sec"] == 100.0 and record["metrics"]["terminal"],
            "terminal epoch mismatch",
        )
        require(
            record["events"][-1]["response"]["reward"]
            == (1.0 if classification == "enclosed_safe" else -2.0),
            "terminal reward mismatch",
        )
        for fmt in ("rl", "sft"):
            file = folder / (fmt + ".jsonl")
            eligible = fmt == "rl" or record["metrics"]["success"]
            require(file.exists() is eligible, "training eligibility mismatch")
            if eligible:
                data = json.loads(file.read_text())
                require(
                    data["source_record_sha256"] == record["sha256"]
                    and data["messages"] == record["messages"]
                    and data["policy_origin"] == "scripted_public",
                    "training provenance mismatch",
                )
        checks.append(
            {
                "name": row["name"],
                "success": record["metrics"]["success"],
                "keepout": classification,
                "public_views": len(views),
                "passed": True,
            }
        )
    return {
        "checks": checks,
        "scope": "public estimate/causality, private terminal pair bounds, fuel and training provenance; native replay in exporter; no physical collision or distributed-control qualification",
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
