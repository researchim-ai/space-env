"""Known-command joint navigation over real native task execution.

Two controlled spacecraft, delayed raw sensors, nominal estimator mass and
hidden execution mismatch. Traces only: not an exported agent-training corpus.
"""

import argparse
import json
import shutil
from pathlib import Path

import numpy as np

from examples.modeling.joint_stream_study import configuration as coast_configuration
from space_env.industrial.session import environment_identity
from space_env.llm.episode import sources
from space_env.navigation.joint_controls import ControlledJointStream
from space_env.navigation.joint_stream import native_position_packets
from space_env.navigation.keepout_missions import keepout_mission
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.session import TaskSession

PROFILES = ["rtn_blackout", "rtn_cancel", "dual_burn", "impulse_then_rtn", "biased_rtn"]


def configuration(profile):
    if profile not in PROFILES:
        raise ValueError("unknown controlled joint profile")
    base = coast_configuration("latency_inversion")
    task = keepout_mission()["configuration"]["task"]
    task.pop("goal", None)
    task["navigation_sensors"] = base.pop("sensors")
    for actor, sensor in task["navigation_sensors"].items():
        sensor["control_profile"] = (
            "rtn_finite_burn" if actor == "a" else "inertial_finite_burn"
        )
        own = base["scenario"]["definition"]["orbits"][actor]["initial"]
        sensor["initial_estimate_si"] = [*own["r_m"], *own["v_m_s"]]
        if profile == "rtn_blackout":
            sensor["dropout_probability"] = 1.0
    initial = base["prior"]
    initial["state_si"] = [
        v
        for a in ("a", "b")
        for v in task["navigation_sensors"][a]["initial_estimate_si"]
    ]
    task["actions"] = []
    for actor, frame in [("a", "RTN"), ("b", "GCRS")]:
        task["actions"].append(
            {
                "id": "burn_" + actor,
                "role": actor,
                "kind": "submit",
                "commands": [
                    {
                        "actor_id": actor,
                        "command_id": "burn_" + actor,
                        "kind": "finite_burn",
                        "duration_sec": 6.0 if profile == "rtn_cancel" else 4.0,
                        "burn": {
                            "frame": frame,
                            "thrust_n": 2.0 if actor == "a" else 1.0,
                            ("direction_rtn" if frame == "RTN" else "direction_gcrs"): [
                                0.0,
                                1.0,
                                0.0,
                            ],
                        },
                    }
                ],
            }
        )
    task["actions"].extend(
        [
            {
                "id": "kick",
                "role": "a",
                "kind": "submit",
                "commands": [
                    {
                        "actor_id": "a",
                        "command_id": "kick",
                        "kind": "impulse",
                        "duration_sec": 0.0,
                        "impulse": {"frame": "GCRS", "delta_v_m_s": [0.0, 0.0, 0.2]},
                    }
                ],
            },
            {"id": "stop", "role": "a", "kind": "cancel_actor", "actor": "a"},
        ]
    )
    if profile == "biased_rtn":
        base["scenario"]["definition"]["orbits"]["a"]["propulsion"][
            "finite_burn_error"
        ] = {"thrust_scale": 1.2, "isp_scale": 0.9}
    propulsion = {}
    for actor, orbit in base["scenario"]["definition"]["orbits"].items():
        p = orbit["propulsion"]
        propulsion[actor] = {
            "initial_mass_kg": p["dry_mass_kg"] + p["propellant_kg"],
            "dry_mass_kg": p["dry_mass_kg"],
            "isp_s": p["isp_s"],
            "max_thrust_n": p["max_thrust_n"],
        }
    return {
        "scenario": base["scenario"],
        "task": task,
        "prior": initial,
        "propulsion": propulsion,
        "settings": {
            "horizon_sec": 8.0,
            "acceleration_psd_si": (np.eye(6) * 1e-4).tolist(),
        },
    }


def ingest(task, stream):
    packets, controls = [], []
    for actor in stream._prior.actors:
        packets.extend(
            native_position_packets(
                actor, task.navigation_history(actor), stream._prior.epoch_utc
            )
        )
        controls.extend(task.navigation_controls(actor))
    # Only public delivered measurements/known commands enter this bridge.
    return stream.receive(
        at_sec=task.observe()["time_sec"], packets=packets, controls=controls
    )


def run(profile):
    cfg = configuration(profile)
    task = TaskSession(cfg["scenario"], cfg["task"])
    stream = ControlledJointStream(cfg["prior"], cfg["propulsion"], cfg["settings"])
    trace = [ingest(task, stream)]
    restored = None
    for i in range(4):
        selected = "wait"
        if i == 0:
            selected = "kick" if profile == "impulse_then_rtn" else "burn_a"
        elif i == 1:
            selected = (
                "burn_a"
                if profile == "impulse_then_rtn"
                else ("stop" if profile == "rtn_cancel" else "wait")
            )
        choices = {
            "a": [selected],
            "b": ["burn_b" if i == 0 and profile == "dual_burn" else "wait"],
        }
        task.step(choices, expected_revision=i, idempotency_key=str(i), advance_sec=2.0)
        view = ingest(task, stream)
        if restored is not None:
            other = ingest(task, restored)
            if other != view:
                raise ValueError("controlled joint continuation mismatch")
        if i == 1:
            restored = ControlledJointStream.from_checkpoint(stream.checkpoint())
        trace.append(view)
    histories = {a: task.navigation_history(a) for a in ("a", "b")}
    controls = [c for a in ("a", "b") for c in task.navigation_controls(a)]
    offline = ControlledJointStream(cfg["prior"], cfg["propulsion"], cfg["settings"])
    if ingest(task, offline) != trace[-1]:
        raise ValueError("controlled joint batch/stream mismatch")
    providers = task._runtime._backend.mission.ephemerides
    truth = np.concatenate([providers[a].state(8.0) for a in ("a", "b")])
    error = np.asarray(trace[-1]["joint"]["state_si"]) - truth
    coast = ControlledJointStream(cfg["prior"], cfg["propulsion"], cfg["settings"])
    received = [
        p
        for a in ("a", "b")
        for p in native_position_packets(a, histories[a], coast._prior.epoch_utc)
    ]
    baseline = coast.receive(at_sec=8.0, packets=received)
    baseline_error = np.asarray(baseline["joint"]["state_si"]) - truth
    diagnostics = {
        "joint_error_si": error.tolist(),
        "position_error_m": {
            a: float(np.linalg.norm(error[6 * i : 6 * i + 3]))
            for i, a in enumerate(("a", "b"))
        },
        "coast_baseline_position_error_m": {
            a: float(np.linalg.norm(baseline_error[6 * i : 6 * i + 3]))
            for i, a in enumerate(("a", "b"))
        },
        "actual_mass_kg": {a: providers[a].mass(8.0) for a in ("a", "b")},
        "nominal_mass_kg": trace[-1]["nominal_mass_kg"],
        "control_count": len(controls),
        "measurement_count": trace[-1]["measurement_count"],
        "checkpoint_continuation_equal": True,
        "batch_stream_equal": True,
        "scope": "trainer-only native errors and actual mass; known plan demonstration, no agent benchmark or flight calibration",
    }
    return cfg, trace, histories, controls, stream.checkpoint(), diagnostics


def audit(root):
    root = Path(root)
    report = json.loads((root / "report.json").read_text())
    if (
        report["sources"] != sources()
        or report["profiles"] != PROFILES
        or report["sha256"]
        != digest({k: v for k, v in report.items() if k != "sha256"})
    ):
        raise ValueError("controlled joint study source/coverage/seal mismatch")
    summary = []
    for profile in PROFILES:
        values = run(profile)
        for name, expected in zip(
            (
                "configuration.json",
                "public-trace.json",
                "received-history.json",
                "known-controls.json",
                "checkpoint.json",
                "trainer-diagnostics.json",
            ),
            values,
        ):
            if json.loads((root / profile / name).read_text()) != expected:
                raise ValueError(
                    "controlled joint replay mismatch: " + profile + "/" + name
                )
        summary.append({"profile": profile, **values[-1]})
    if report["summary"] != summary:
        raise ValueError("controlled joint summary mismatch")
    return {
        "exact_replay": True,
        "profiles": summary,
        "scope": "same-source native control/sensor replay, not independent physics qualification",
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
                "received-history.json",
                "known-controls.json",
                "checkpoint.json",
                "trainer-diagnostics.json",
            ),
            values,
        ):
            atomic_write(folder / name, canonical_json(value))
        summary.append({"profile": profile, **values[-1]})
        print(profile, values[-1]["position_error_m"])
    if sources() != manifest:
        raise ValueError("sources changed during controlled joint study")
    body = {
        "schema": "space-env.controlled-joint-study/1",
        "sources": manifest,
        "environment": environment_identity(),
        "profiles": PROFILES,
        "summary": summary,
        "scope": "synthetic task execution, central gravity and nominal command replay; no SFT/RL export, LLM inference, collision probability or calibration",
    }
    atomic_write(
        args.output / "report.json", canonical_json({**body, "sha256": digest(body)})
    )


if __name__ == "__main__":
    main()
