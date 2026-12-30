"""Audit radial-envelope archives and exclusion of known sampled false positives."""

import argparse
import json
import math
from pathlib import Path

from examples.modeling.audit_reactive_campaign import verify_policy_trace
from examples.modeling.radial_envelope_study import cases
from space_env.industrial.campaign import CampaignConfiguration
from space_env.llm.episode import sources
from space_env.navigation.constrained_control import constrained_orbit_policy
from space_env.navigation.radial_missions import radial_schedule_policy
from space_env.reference.radial_envelope import classify_radial_envelope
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
        require(case == recipe and variant == row["variant"], "recipe mismatch")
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
            not record["call_budget_exhausted"] and len(record["events"]) == 50,
            "decision count mismatch",
        )
        policy = (
            constrained_orbit_policy
            if variant == "feedback"
            else radial_schedule_policy
        )
        verify_policy_trace(record, case["public_problem"], policy=policy)
        text = "\n".join(m.get("content", "") for m in record["messages"])
        require(
            all(
                k not in text
                for k in (
                    '"truth_state_si"',
                    '"min_radius_lower_m"',
                    '"max_radius_upper_m"',
                    '"min_witness_sec"',
                    '"max_witness_sec"',
                    '"propellant_used_kg"',
                    '"execution_error"',
                )
            ),
            "privileged enclosure data leaked",
        )
        views = [json.loads(record["messages"][1]["content"])["observation"]] + [
            e["response"]["observation"] for e in record["events"]
        ]
        for view in views:
            require(
                "orbit_constraints" not in view and "goal" not in view["native"],
                "physical progress leaked",
            )
            nav = view["native"]["navigation"]["a"]
            actor = next(
                e["values"]
                for e in view["native"]["entities"]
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
                "truth substituted for estimate",
            )
        limits = case["public_problem"]["constraints"]
        shadow = d["shadow_envelope"]
        classification = classify_radial_envelope(
            shadow, limits["min_radius_m"], limits["max_radius_m"]
        )
        require(
            shadow["classification"] == classification and shadow["bounds_available"],
            "shadow enclosure mismatch",
        )
        require(
            shadow["min_radius_lower_m"] <= d["fine_grid_min_radius_m"] + 1e-7
            and shadow["max_radius_upper_m"] >= d["fine_grid_max_radius_m"] - 1e-7,
            "fine-grid crosscheck mismatch",
        )
        score = record["metrics"]["orbit_constraints"]
        if limits.get("radial_envelope") is not None:
            require(
                score["radial_envelope"] == shadow, "native terminal enclosure mismatch"
            )
            require(
                score["satisfied"] is (classification == "enclosed_safe"),
                "native envelope outcome mismatch",
            )
        else:
            require(
                "radial_envelope" not in score
                and row["name"] == "missed_sampled"
                and score["satisfied"],
                "unexpected sampled control",
            )
            require(
                classification == "violation",
                "sampled control no longer exposes missed violation",
            )
        target = case["public_problem"]["target_state_si"]
        pos = math.dist(d["truth_state_si"][:3], target[:3])
        vel = math.dist(d["truth_state_si"][3:], target[3:])
        require(
            abs(pos - d["position_error_m"]) < 1e-8
            and abs(vel - d["velocity_error_m_s"]) < 1e-10,
            "endpoint mismatch",
        )
        geometric = (
            pos <= case["public_problem"]["position_tolerance_m"]
            and vel <= case["public_problem"]["velocity_tolerance_m_s"]
        )
        require(
            record["metrics"]["success"] is (geometric and score["satisfied"]),
            "mission outcome mismatch",
        )
        eligible_rl = not (
            record["metrics"]["success"] and classification != "enclosed_safe"
        )
        eligible_sft = (
            record["metrics"]["success"] and classification == "enclosed_safe"
        )
        require(
            d["eligible_rl"] is eligible_rl and d["eligible_sft"] is eligible_sft,
            "training eligibility mismatch",
        )
        for fmt, eligible in [("rl", eligible_rl), ("sft", eligible_sft)]:
            file = folder / (fmt + ".jsonl")
            require(file.exists() is eligible, "unsafe or missing training export")
            if eligible:
                data = json.loads(file.read_text())
                require(
                    data["source_record_sha256"] == record["sha256"]
                    and data["messages"] == record["messages"]
                    and data["policy_origin"] == "scripted_public",
                    "training provenance mismatch",
                )
        if not eligible_rl:
            control = json.loads((folder / "control-replay.json").read_text())
            require(control["valid"], "control not natively replayed")
        checks.append(
            {
                "name": row["name"],
                "success": record["metrics"]["success"],
                "envelope": classification,
                "eligible_rl": eligible_rl,
                "eligible_sft": eligible_sft,
                "public_views": len(views),
                "passed": True,
            }
        )
    return {
        "checks": checks,
        "scope": "archive/public policy, terminal enclosure consistency and training exclusions; native replay in exporter/control verifier; not independent force or flight validation",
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
