"""Opt-in per-stage cProfile observations; never a substitute for native gates."""

from __future__ import annotations

import argparse
import cProfile
import json
import pstats
import sys
import time
from pathlib import Path

from space_env.llm.episode import sources
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


class StageProfiler:
    """Progress-compatible local profiler. No counters enter policy observations."""

    def __init__(self, top=24):
        if type(top) is not int or not 1 <= top <= 100:
            raise ValueError("top must be an integer in [1, 100]")
        self.top = top
        self.stage = None
        self.rows = []
        self._profile = None

    def _close(self):
        if self._profile is None:
            return
        self._profile.disable()
        elapsed = time.perf_counter() - self._started
        stats = pstats.Stats(self._profile)
        functions = []
        root = Path(__file__).resolve().parents[1]
        for (filename, line, name), (
            primitive,
            calls,
            own,
            cumulative,
            _,
        ) in stats.stats.items():
            try:
                filename = "space_env/" + str(Path(filename).relative_to(root))
            except ValueError:
                pass
            functions.append(
                {
                    "file": filename,
                    "line": line,
                    "function": name,
                    "calls": calls,
                    "primitive_calls": primitive,
                    "self_sec": own,
                    "cumulative_sec": cumulative,
                }
            )
        functions.sort(
            key=lambda r: (-r["cumulative_sec"], r["file"], r["line"], r["function"])
        )
        self.rows.append(
            {
                "stage": self.stage,
                "wall_sec": elapsed,
                "function_count": len(functions),
                "total_calls": stats.total_calls,
                "top_functions": functions[: self.top],
            }
        )
        self._profile = None

    def emit(self, stage, **unused):
        if stage == self.stage:
            return
        self._close()
        if sys.getprofile() is not None:
            raise RuntimeError("stage profiling requires no active caller profiler")
        profile = cProfile.Profile()
        try:
            profile.enable()
        except ValueError as exc:
            # Python 3.12+ monitoring-based cProfile may be active without a
            # sys.getprofile() hook. Never disable a profiler we did not start.
            raise RuntimeError(
                "stage profiling requires no active caller profiler"
            ) from exc
        self._profile = profile
        self.stage = stage
        self._started = time.perf_counter()

    def finish(self):
        self._close()
        return self.rows


def profile_workload(value, *, top=24):
    from space_env.scaling.benchmark import Workload
    from space_env.scaling.worker import measure

    workload = Workload.model_validate(value)
    if workload.resume_in_new_process:
        raise ValueError("profile_workload does not orchestrate a restart producer")
    profiler = StageProfiler(top)
    try:
        result = measure(workload.model_dump(mode="json"), progress=profiler)
    finally:
        rows = profiler.finish()
    body = {
        "schema": "space-env.stage-profile/1",
        "sources": sources(),
        "workload_sha256": digest(workload.model_dump(mode="json")),
        "result": result,
        "stages": rows,
        "scope": "Instrumented consumer-process stages including full native replay/export. cProfile overhead affects latency and RSS; cumulative function times overlap and must not be summed. Not an uninstrumented performance SLA or physical accuracy qualification.",
    }
    return {**body, "sha256": digest(body)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--top", type=int, default=24)
    args = parser.parse_args()
    result = profile_workload(json.loads(args.input.read_text()), top=args.top)
    atomic_write(args.output, canonical_json(result))


if __name__ == "__main__":
    main()
