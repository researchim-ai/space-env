"""Audit constrained guidance traces, commanded reservations and terminal scores."""

import argparse
import json
import math
from pathlib import Path

import numpy as np

from examples.modeling.constrained_orbit_study import cases
from space_env.industrial.campaign import CampaignConfiguration
from space_env.llm.episode import sources
from space_env.navigation.constrained_control import screened_orbit_decision
from space_env.navigation.orbit_control import orbit_control_policy
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def audit(root):
    root = Path(root)
    report = json.loads((root / "report.json").read_text())
    expected = {n: (c, v) for n, c, v in cases()}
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
            and record["metrics"] == row["metrics"],
            "report mismatch",
        )
        require(
            d["position_error_m"] == row["position_error_m"]
            and d["geometric_endpoint_success"] is row["geometric_endpoint_success"]
            and d["abstentions"] == row["abstentions"],
            "diagnostics mismatch",
        )
        require(
            len(record["events"]) == 50 and not record["call_budget_exhausted"],
            "decision budget mismatch",
        )
        # Inspect decoded message contents: serializing the outer messages list
        # escapes JSON key quotes inside content strings and hides exact keys.
        text = "\n".join(message.get("content", "") for message in record["messages"])
        require(
            all(
                k not in text
                for k in (
                    '"truth_state_si"',
                    '"execution_error"',
                    '"rotation_vector_rad"',
                    '"propellant_used_kg"',
                    '"min_radius_at_sec"',
                    '"max_radius_at_sec"',
                )
            ),
            "privileged diagnostics leaked",
        )
        observation = json.loads(record["messages"][1]["content"])["observation"]
        require(len(d["decisions"]) == 50, "missing screening decisions")
        reserved = 0.0
        accepted_burns = 0
        views = []
        for event, declared in zip(record["events"], d["decisions"]):
            views.append(observation)
            require(
                observation["guidance_budget"]["commanded_impulse_ns"] == reserved
                and observation["guidance_budget"]["accepted_burn_count"]
                == accepted_burns,
                "public command ledger mismatch",
            )
            screening = screened_orbit_decision(observation, case["public_problem"])
            actual = json.loads(event["arguments"])["action"]
            selected = (
                screening["action"]
                if variant == "screened"
                else orbit_control_policy(observation, case["public_problem"])
            )
            require(
                actual == selected
                and declared
                == {
                    "time_sec": observation["native"]["time_sec"],
                    "selected": selected,
                    "screened_proposal": screening,
                },
                "public guidance trace mismatch",
            )
            require(
                event["response"]["feedback"]["accepted"], "unexpected rejected command"
            )
            choices = actual["choices"]["@central"]
            if choices != ["wait"]:
                command = next(
                    a
                    for a in observation["native"]["catalogue"]
                    if a["id"] == choices[0]
                )["commands"][0]
                reserved += command["burn"]["thrust_n"] * command["duration_sec"]
                accepted_burns += 1
                if variant == "screened":
                    require(
                        next(
                            r
                            for r in screening["screening"]
                            if r["action_id"] == choices[0]
                        )["screened"],
                        "selected failed screen",
                    )
            observation = event["response"]["observation"]
        views.append(observation)
        require(
            observation["guidance_budget"]["commanded_impulse_ns"] == reserved,
            "terminal public ledger mismatch",
        )
        for view in views:
            native = view["native"]
            require(
                "goal" not in native and "orbit_constraints" not in view,
                "physical residual in public observation",
            )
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
                "true state substituted for estimate",
            )
            p = np.asarray(nav["covariance_si"])
            require(
                np.max(np.abs(p - p.T)) < 1e-8 and np.linalg.eigvalsh(p).min() >= -1e-8,
                "invalid covariance",
            )
        constraints = record["metrics"]["orbit_constraints"]
        limits = case["public_problem"]["constraints"]
        failures = []
        if constraints["min_radius_m"] < limits["min_radius_m"] - 1e-6:
            failures.append("sampled_radius_low:a")
        if constraints["max_radius_m"] > limits["max_radius_m"] + 1e-6:
            failures.append("sampled_radius_high:a")
        if constraints["propellant_used_kg"] > limits["max_propellant_used_kg"] + 1e-10:
            failures.append("propellant_budget:a")
        if reserved > limits["max_commanded_impulse_ns"] + 1e-9:
            failures.append("command_impulse_budget:a")
        require(
            constraints["failures"] == failures
            and constraints["satisfied"] is (not failures),
            "constraint scoring mismatch",
        )
        require(
            constraints["samples"] == 101
            and constraints["commanded_impulse_ns"] == reserved,
            "constraint sampling/command count mismatch",
        )
        require(
            constraints["penalty"] == limits["violation_penalty"] * len(failures),
            "constraint penalty mismatch",
        )
        target = case["public_problem"]["target_state_si"]
        pos = math.dist(d["truth_state_si"][:3], target[:3])
        vel = math.dist(d["truth_state_si"][3:], target[3:])
        require(
            abs(pos - d["position_error_m"]) < 1e-8
            and abs(vel - d["velocity_error_m_s"]) < 1e-10,
            "endpoint error mismatch",
        )
        geometric = pos <= 2.0 and vel <= 0.06 and d["burn_sec"] > 0
        require(
            geometric is d["geometric_endpoint_success"]
            and record["metrics"]["success"] is (geometric and not failures),
            "mission outcome mismatch",
        )
        require(
            record["metrics"]["terminal"] and record["metrics"]["time_sec"] == 100.0,
            "terminal epoch mismatch",
        )
        settings = case["configuration"]["scenario"]["definition"]["orbits"]["a"][
            "propulsion"
        ]
        error = settings["finite_burn_error"]
        fuel = (
            reserved
            * error["thrust_scale"]
            / (settings["isp_s"] * error["isp_scale"] * 9.80665)
        )
        require(
            abs(fuel - constraints["propellant_used_kg"]) < 1e-9
            and abs(100.0 - fuel - d["actual_mass_kg"]) < 1e-9
            and abs(d["mass_balance_error_kg"]) < 1e-9,
            "actual fuel accounting mismatch",
        )
        final_reward = record["events"][-1]["response"]["reward"]
        require(
            final_reward
            == (1.0 if record["metrics"]["success"] else -1.0) - constraints["penalty"],
            "terminal reward mismatch",
        )
        for fmt in ("rl", "sft"):
            file = folder / (fmt + ".jsonl")
            if not file.exists():
                require(
                    fmt == "sft"
                    and not (record["metrics"]["success"] and variant == "screened"),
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
                "public_views": len(views),
                "success": record["metrics"]["success"],
                "constraints_satisfied": not failures,
                "passed": True,
            }
        )
    return {
        "checks": checks,
        "scope": "public policy/command ledger and terminal sampled diagnostics consistency; native replay executed by export; no continuous safety, coverage or flight qualification",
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
