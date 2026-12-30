"""Same-state read reuse versus uncached public reads; never changes native physics."""

import argparse
import platform
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import space_env.industrial.adaptive_coverage as adaptive
from examples.modeling.fleet_monitoring_study import inputs as fleet_inputs
from examples.modeling.thermal_recovery_study import inputs as thermal_inputs
from space_env.llm.episode import sources
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_adaptive import compile_geo_adaptive
from space_env.tasks.observation import _ProjectionReads


@contextmanager
def read_mode(cached, counts=None):
    """Single-threaded measurement scope, restored on exceptions; no exported teacher records."""
    counts = Counter() if counts is None else counts

    class Reads(_ProjectionReads):
        def _read(self, method, *args):
            if not cached or (method, *args) not in self._reads:
                counts[method] += 1
            if cached:
                return super()._read(method, *args)
            return getattr(self._runtime, method)(*args)

        def pointing_observation(self, actor, *, target_id=None, station_id=None):
            key = ("pointing_observation", actor, target_id, station_id)
            if not cached or key not in self._reads:
                counts["pointing_observation"] += 1
            if cached:
                return super().pointing_observation(
                    actor, target_id=target_id, station_id=station_id
                )
            return self._runtime.pointing_observation(
                actor, target_id=target_id, station_id=station_id
            )

    with patch.object(adaptive, "_ProjectionReads", Reads):
        yield counts


def paired(configuration, max_decisions=128):
    sessions = [adaptive.AdaptiveCoverageSession(configuration) for _ in range(2)]
    stats = [{"seconds": 0.0, "reads": Counter()} for _ in sessions]
    observations = []
    for index in range(max_decisions):
        transitions = []
        # Alternate execution order to reduce a consistent first-run advantage.
        for variant in range(2) if index % 2 == 0 else reversed(range(2)):
            session = sessions[variant]
            start = perf_counter()
            with read_mode(bool(variant), stats[variant]["reads"]):
                view = session.observe()
                action = adaptive.adaptive_policy(view)
                response = session.step(
                    action,
                    expected_revision=session.revision,
                    idempotency_key=str(index),
                )
            stats[variant]["seconds"] += perf_counter() - start
            transitions.append(
                (variant, digest(view), digest(action), digest(response))
            )
        transitions.sort()
        if transitions[0][1:] != transitions[1][1:]:
            raise ValueError("public observation/action/transition parity failed")
        observations.append(transitions[0][1:])
        if sessions[0].metrics()["terminal"]:
            break
    if sessions[0].metrics() != sessions[1].metrics():
        raise ValueError("physical metrics parity failed")
    if sessions[0].checkpoint() != sessions[1].checkpoint():
        raise ValueError("native witness/checkpoint parity failed")
    return {
        "decisions": len(observations),
        "terminal": sessions[0].metrics()["terminal"],
        "success": sessions[0].metrics()["success"],
        "time_sec": sessions[0].metrics()["time_sec"],
        "exact_transition_and_checkpoint_parity": True,
        "trace_sha256": digest(observations),
        "uncached": {**stats[0], "reads": dict(stats[0]["reads"])},
        "shared": {**stats[1], "reads": dict(stats[1]["reads"])},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--profiles",
        nargs="+",
        choices=("heated", "capture-fault", "cooperative"),
        default=("heated", "capture-fault", "cooperative"),
    )
    parser.add_argument("--max-decisions", type=int, default=128, choices=range(1, 129))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for profile in args.profiles:
        values = list(
            thermal_inputs() if profile == "heated" else fleet_inputs(profile)
        )
        values[3]["event_wait"] = {}
        case = compile_geo_adaptive(*values)
        atomic_write(args.output / (profile + "-case.json"), canonical_json(case))
        row = {"profile": profile, **paired(case["configuration"], args.max_decisions)}
        rows.append(row)
        print(canonical_json(row), flush=True)
        atomic_write(args.output / (profile + "-result.json"), canonical_json(row))
    body = {
        "schema": "space-env.shared-public-reads-study/1",
        "rows": rows,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "sources": sources(),
        "scope": "Single-process alternating paired runs, same native physics and audit. Timings are local observations, not a latency guarantee. Uncached ablation is not an exported training trajectory. Prefixes marked terminal=false are not completed missions.",
    }
    atomic_write(
        args.output / "summary.json", canonical_json({**body, "sha256": digest(body)})
    )


if __name__ == "__main__":
    main()
