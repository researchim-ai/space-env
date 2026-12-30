"""Public budget/corridor screening with terminal actual-trajectory constraints."""

import argparse
import math
import shutil
from pathlib import Path

import numpy as np

from space_env.industrial.agent import IndustrialEpisode, export_training
from space_env.industrial.campaign import AgentCampaignSession
from space_env.navigation.constrained_control import (
    constrained_orbit_control,
    screened_orbit_decision,
)
from space_env.navigation.orbit_control import orbit_control_policy
from space_env.simulation.snapshot import atomic_write, canonical_json


def cases():
    mission = {"error": {"thrust_scale": 0.6, "rotation_vector_rad": [0.15, 0.0, 0.0]}}
    yield "bounded", constrained_orbit_control({"mission": mission}), "screened"
    yield (
        "delayed",
        constrained_orbit_control(
            {"mission": {**mission, "sensor_profile": "delayed"}}
        ),
        "screened",
    )
    for prefix, patch in (
        ("fuel", {"max_propellant_used_kg": 0.001}),
        ("corridor", {"corridor_half_width_m": 0.1}),
        ("impulse", {"max_commanded_impulse_ns": 4.0}),
    ):
        case = constrained_orbit_control({"mission": mission, **patch})
        yield prefix + "_tight", case, "screened"
        yield "unshielded_" + prefix, case, "unshielded"


def run(case, *, variant="screened"):
    if variant not in {"screened", "unshielded"}:
        raise ValueError("unknown constrained study policy")
    ep = IndustrialEpisode(
        AgentCampaignSession(case["configuration"]),
        max_calls=64,
        policy_origin="scripted_public",
        task_text=case["public_brief"]
        + " Public problem: "
        + canonical_json(case["public_problem"]),
    )
    decisions = []
    while not ep.done:
        view = ep.observe()
        decision = screened_orbit_decision(view, case["public_problem"])
        action = (
            decision["action"]
            if variant == "screened"
            else orbit_control_policy(view, case["public_problem"])
        )
        decisions.append(
            {
                "time_sec": view["native"]["time_sec"],
                "selected": action,
                "screened_proposal": decision,
            }
        )
        i = len(ep._events)
        ep.call(
            str(i),
            canonical_json(
                {
                    "expected_revision": view["revision"],
                    "idempotency_key": str(i),
                    "action": action,
                }
            ),
        )
    record = ep.record()
    runtime = ep._session._native._session._runtime
    provider = runtime._backend.mission.ephemerides["a"]
    truth = provider.state(runtime.time_sec)
    residual = truth - np.asarray(case["public_problem"]["target_state_si"])
    duration = sum(
        m["end_sec"] - m["time_sec"]
        for m in provider.maneuvers
        if m["kind"] == "finite_burn"
    )
    propulsion = case["configuration"]["scenario"]["definition"]["orbits"]["a"][
        "propulsion"
    ]
    error = propulsion["finite_burn_error"]
    expected = (
        propulsion["dry_mass_kg"]
        + propulsion["propellant_kg"]
        - 2.0
        * error["thrust_scale"]
        * duration
        / (propulsion["isp_s"] * error["isp_scale"] * 9.80665)
    )
    geometric = bool(
        np.linalg.norm(residual[:3]) <= 2.0
        and np.linalg.norm(residual[3:]) <= 0.06
        and duration > 0
    )
    return record, {
        "variant": variant,
        "truth_state_si": truth.tolist(),
        "position_error_m": float(np.linalg.norm(residual[:3])),
        "velocity_error_m_s": float(np.linalg.norm(residual[3:])),
        "geometric_endpoint_success": geometric,
        "burn_sec": duration,
        "actual_mass_kg": provider.mass(runtime.time_sec),
        "mass_balance_error_kg": provider.mass(runtime.time_sec) - expected,
        "abstentions": sum(
            d["screened_proposal"]["status"] == "abstain_no_screened_plan"
            for d in decisions
        ),
        "decisions": decisions,
        "scope": "trainer-only actual endpoint/fuel plus public screening explanations; fixed-grid radial safety only, no continuous/probabilistic certificate",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(__file__, args.output / "executed-driver.py")
    rows = []
    for name, case, variant in cases():
        record, d = run(case, variant=variant)
        assert len(record["events"]) == 50 and not record["call_budget_exhausted"]
        assert record["metrics"]["success"] is (
            d["geometric_endpoint_success"]
            and record["metrics"]["orbit_constraints"]["satisfied"]
        )
        assert abs(d["mass_balance_error_kg"]) < 1e-9 and math.isfinite(
            d["position_error_m"]
        )
        folder = args.output / name
        folder.mkdir()
        for file, value in [
            ("privileged-case.json", case),
            ("episode.json", record),
            ("trainer-diagnostics.json", d),
        ]:
            atomic_write(folder / file, canonical_json(value))
        export_training(record, folder / "rl.jsonl")
        if record["metrics"]["success"] and variant == "screened":
            export_training(record, folder / "sft.jsonl", format="sft")
        rows.append(
            {
                "name": name,
                "variant": variant,
                "episode_sha256": record["sha256"],
                "metrics": record["metrics"],
                "position_error_m": d["position_error_m"],
                "geometric_endpoint_success": d["geometric_endpoint_success"],
                "abstentions": d["abstentions"],
            }
        )
        atomic_write(
            args.output / "report.json",
            canonical_json(
                {
                    "rows": rows,
                    "scope": "8 synthetic paired budget/corridor cases; all train/scripted_public, no LLM inference, continuous safety or general robustness claim",
                }
            ),
        )
        print(
            name,
            record["metrics"]["success"],
            d["geometric_endpoint_success"],
            record["metrics"]["orbit_constraints"]["satisfied"],
            d["position_error_m"],
            flush=True,
        )


if __name__ == "__main__":
    main()
