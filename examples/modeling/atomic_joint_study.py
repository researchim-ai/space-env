"""Atomic native/joint control traces with cancellation, losses and rejection.

Same-declared-model consistency and transactional replay, not an LLM benchmark.
"""

import argparse
import json
import shutil
from pathlib import Path

import numpy as np

from examples.modeling.controlled_joint_study import configuration as build_controlled
from examples.modeling.controlled_joint_study import run as reference_run
from space_env.industrial.session import environment_identity
from space_env.llm.episode import sources
from space_env.navigation.joint_task import AtomicJointTaskSession
from space_env.simulation.snapshot import atomic_write, canonical_json, digest

PROFILES = [
    "rtn_blackout",
    "rtn_cancel",
    "dual_burn",
    "impulse_then_rtn",
    "biased_rtn",
    "busy_rejected",
]


def configuration(profile):
    if profile not in PROFILES:
        raise ValueError("unknown atomic joint profile")
    cfg = build_controlled("dual_burn" if profile == "busy_rejected" else profile)
    cfg.pop("propulsion")
    return cfg


def request(profile, index):
    selected = "wait"
    if index == 0:
        selected = "kick" if profile == "impulse_then_rtn" else "burn_a"
    elif index == 1:
        selected = (
            "burn_a"
            if profile in {"impulse_then_rtn", "busy_rejected"}
            else ("stop" if profile == "rtn_cancel" else "wait")
        )
    return {
        "choices": {
            "a": [selected],
            "b": [
                "burn_b"
                if index == 0 and profile in {"dual_burn", "busy_rejected"}
                else "wait"
            ],
        },
        "expected_revision": index,
        "idempotency_key": str(index),
        "advance_sec": 2.0,
    }


def run(profile):
    cfg = configuration(profile)
    session = AtomicJointTaskSession(**cfg)
    trace, transitions = [session.observe()], []
    restored = None
    for index in range(4):
        command = request(profile, index)
        result = session.step(**command)
        if session.step(**command) != result:
            raise ValueError("atomic joint cached response mismatch")
        if restored is not None and restored.step(**command) != result:
            raise ValueError("atomic joint checkpoint continuation mismatch")
        if index == 1:
            restored = AtomicJointTaskSession.from_checkpoint(session.checkpoint())
        trace.append(result["observation"])
        transitions.append(result)
    if profile != "busy_rejected":
        _, reference, _, _, _, _ = reference_run(profile)
        if reference != [row["joint_navigation"] for row in trace]:
            raise ValueError("atomic and separate bridge disagree")
    elif transitions[1]["feedback"]["accepted"]:
        raise ValueError("busy native command was not rejected")
    providers = session._native._runtime._backend.mission.ephemerides
    truth = np.concatenate([providers[a].state(8.0) for a in ("a", "b")])
    error = np.asarray(trace[-1]["joint_navigation"]["joint"]["state_si"]) - truth
    diagnostic = {
        "position_error_m": {
            a: float(np.linalg.norm(error[6 * i : 6 * i + 3]))
            for i, a in enumerate(("a", "b"))
        },
        "actual_mass_kg": {a: providers[a].mass(8.0) for a in ("a", "b")},
        "nominal_mass_kg": trace[-1]["joint_navigation"]["nominal_mass_kg"],
        "control_count": trace[-1]["joint_navigation"]["control_count"],
        "received_packet_count": trace[-1]["joint_navigation"]["received_packet_count"],
        "accepted_decisions": sum(t["feedback"]["accepted"] for t in transitions),
        "revision": session.revision,
        "terminated": transitions[-1]["terminated"],
        "checkpoint_continuation_equal": True,
        "separate_bridge_equal": None if profile == "busy_rejected" else True,
        "scope": "trainer-only native physical error/mass; short synthetic consistency check, no flight calibration",
    }
    if not diagnostic["terminated"] or diagnostic["revision"] != 4:
        raise ValueError("atomic joint terminal clock mismatch")
    return cfg, trace, transitions, session.checkpoint(), diagnostic


def audit(root):
    root = Path(root)
    report = json.loads((root / "report.json").read_text())
    if (
        report["sources"] != sources()
        or report["profiles"] != PROFILES
        or report["sha256"]
        != digest({k: v for k, v in report.items() if k != "sha256"})
    ):
        raise ValueError("atomic joint source/coverage/seal mismatch")
    summary = []
    for profile in PROFILES:
        actual = run(profile)
        for name, expected in zip(
            (
                "configuration.json",
                "public-trace.json",
                "transitions.json",
                "checkpoint.json",
                "trainer-diagnostics.json",
            ),
            actual,
        ):
            if json.loads((root / profile / name).read_text()) != expected:
                raise ValueError(
                    "atomic joint study replay mismatch: " + profile + "/" + name
                )
        summary.append({"profile": profile, **actual[-1]})
    if report["summary"] != summary:
        raise ValueError("atomic joint summary mismatch")
    return {
        "exact_replay": True,
        "profiles": summary,
        "scope": "same-source atomic native/joint execution and public response consistency, not external physics validation",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    if args.audit:
        result = audit(args.output)
        atomic_write(args.output / "audit.json", canonical_json(result))
        print(canonical_json(result))
        return
    args.output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(__file__, args.output / "executed-driver.py")
    manifest = sources()
    summary = []
    for profile in PROFILES:
        values = run(profile)
        folder = args.output / profile
        folder.mkdir()
        for name, value in zip(
            (
                "configuration.json",
                "public-trace.json",
                "transitions.json",
                "checkpoint.json",
                "trainer-diagnostics.json",
            ),
            values,
        ):
            atomic_write(folder / name, canonical_json(value))
        summary.append({"profile": profile, **values[-1]})
        print(profile, values[-1]["accepted_decisions"], values[-1]["position_error_m"])
    if sources() != manifest:
        raise ValueError("sources changed during atomic joint study")
    body = {
        "schema": "space-env.atomic-joint-study/1",
        "sources": manifest,
        "environment": environment_identity(),
        "profiles": PROFILES,
        "summary": summary,
        "scope": "central two-actor atomic control traces, scripted plans only; no mission-goal benchmark, SFT/RL export, LLM inference, Pc or flight qualification",
    }
    atomic_write(
        args.output / "report.json", canonical_json({**body, "sha256": digest(body)})
    )


if __name__ == "__main__":
    main()
