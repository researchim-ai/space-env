"""Native coasting packet streams: latency inversion, losses and exact replay.

Synthetic sensor trace qualification, not LLM training data or flight calibration.
"""

import argparse
import copy
import json
import shutil
from pathlib import Path

import numpy as np

from space_env.industrial.session import environment_identity
from space_env.llm.episode import sources
from space_env.navigation.joint import JointCartesianEstimate
from space_env.navigation.joint_coast import JointCoastNavigation
from space_env.navigation.joint_stream import (
    JointNavigationStream,
    native_position_packets,
)
from space_env.navigation.keepout_missions import keepout_mission
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def configuration(profile):
    if profile not in {"nominal", "latency_inversion", "dropout"}:
        raise ValueError("unknown stream study profile")
    cfg = keepout_mission()["configuration"]
    scenario, sensors = cfg["scenario"], cfg["task"]["navigation_sensors"]
    scenario["definition"]["horizon_sec"] = 8.0
    for actor, sensor in sensors.items():
        sensor.update(
            cadence_sec=2.0,
            latency_sec=0.0
            if profile == "nominal"
            else (1.5 if actor == "a" else 0.25),
            dropout_probability=0.4 if profile == "dropout" else 0.0,
            continuous_power_w=0.0,
            minimum_soc=0.0,
        )
    a, b = [np.asarray(sensors[k]["initial_covariance_si"]) for k in ("a", "b")]
    cross = np.diag(np.sqrt(np.diag(a) * np.diag(b))) * 0.6
    prior = JointCartesianEstimate(
        actors=("a", "b"),
        at_sec=0.0,
        epoch_utc=scenario["definition"]["orbits"]["a"]["initial"]["epoch_utc"],
        state_si=sensors["a"]["initial_estimate_si"]
        + sensors["b"]["initial_estimate_si"],
        covariance_si=np.block([[a, cross], [cross.T, b]]).tolist(),
    )
    return {
        "scenario": scenario,
        "sensors": sensors,
        "prior": prior.model_dump(mode="json"),
    }


def run(profile):
    cfg = configuration(profile)
    session = JointCoastNavigation(**cfg)
    trace = [session.observe()]
    restored = None
    for i in range(8):
        request = {"dt_sec": 1.0, "expected_revision": i, "idempotency_key": str(i)}
        view = session.advance(**request)
        if restored is not None and restored.advance(**request) != view:
            raise ValueError("native joint continuation mismatch")
        if i == 3:
            restored = JointCoastNavigation.from_checkpoint(session.checkpoint())
        # Repeated command delivery must return the original result unchanged.
        if session.advance(**request) != view:
            raise ValueError("native joint idempotency mismatch")
        trace.append(view)
    histories = {a: session._native.measurement_history(a) for a in ("a", "b")}
    packets = []
    for actor, rows in histories.items():
        packets.extend(native_position_packets(actor, rows, cfg["prior"]["epoch_utc"]))
    offline = JointNavigationStream(cfg["prior"], session._configuration["settings"])
    batch = offline.receive(at_sec=8.0, packets=list(reversed(packets)))
    if batch != {k: v for k, v in trace[-1].items() if k != "revision"}:
        raise ValueError("batch and delivered streaming posterior disagree")
    for view in trace:
        if any(p["at_sec"] > view["time_sec"] for p in view["diagnostics"]):
            raise ValueError("future measurement consumed")
    truth = np.concatenate(
        [session._native._state(session._native._runtime, a, 8.0) for a in ("a", "b")]
    )
    error = np.asarray(trace[-1]["joint"]["state_si"]) - truth
    diagnostics = {
        "joint_error_si": error.tolist(),
        "relative_position_error_m": float(np.linalg.norm(error[6:9] - error[:3])),
        "packet_count": trace[-1]["received_packet_count"],
        "measurement_count": trace[-1]["measurement_count"],
        "dropped_count": trace[-1]["dropped_count"],
        "checkpoint_continuation_equal": True,
        "batch_stream_equal": True,
        "scope": "trainer-only synthetic truth error, not statistical consistency or calibration",
    }
    return cfg, trace, histories, session.checkpoint(), diagnostics


def audit(root):
    root = Path(root)
    report = json.loads((root / "report.json").read_text())
    if report["sources"] != sources():
        raise ValueError("stream study source mismatch")
    if report["sha256"] != digest({k: v for k, v in report.items() if k != "sha256"}):
        raise ValueError("stream study seal mismatch")
    if report["profiles"] != ["nominal", "latency_inversion", "dropout"]:
        raise ValueError("stream study coverage mismatch")
    rows = []
    for name in report["profiles"]:
        actual = run(name)
        for file, expected in zip(
            (
                "configuration.json",
                "public-trace.json",
                "received-history.json",
                "checkpoint.json",
                "trainer-diagnostics.json",
            ),
            actual,
        ):
            stored = json.loads((root / name / file).read_text())
            if stored != expected:
                raise ValueError("stream study replay mismatch: " + name + "/" + file)
        rows.append({"profile": name, **actual[-1]})
    if report["summary"] != rows:
        raise ValueError("stream study summary mismatch")
    return {
        "exact_replay": True,
        "profiles": rows,
        "scope": "same-source native packet/replay consistency; no external physics qualification",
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
    names = ["nominal", "latency_inversion", "dropout"]
    summary = []
    for profile in names:
        cfg, trace, histories, checkpoint, diagnostics = run(profile)
        folder = args.output / profile
        folder.mkdir()
        for file, value in [
            ("configuration.json", cfg),
            ("public-trace.json", trace),
            ("received-history.json", histories),
            ("checkpoint.json", checkpoint),
            ("trainer-diagnostics.json", diagnostics),
        ]:
            atomic_write(folder / file, canonical_json(value))
        summary.append({"profile": profile, **diagnostics})
        print(profile, diagnostics["measurement_count"], diagnostics["dropped_count"])
    if sources() != manifest:
        raise ValueError("sources changed during native stream study")
    body = {
        "schema": "space-env.joint-stream-study/1",
        "sources": manifest,
        "environment": environment_identity(),
        "profiles": names,
        "summary": copy.deepcopy(summary),
        "scope": "synthetic two-body coasting navigation traces; no agent benchmark, SFT/RL corpus, collision probability or flight qualification",
    }
    atomic_write(
        args.output / "report.json", canonical_json({**body, "sha256": digest(body)})
    )


if __name__ == "__main__":
    main()
