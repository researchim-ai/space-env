"""Bounded sampled public-change waiting; physical integration is never skipped."""

import copy

from pydantic import Field

from space_env.runtime.schema import FiniteScalar, StrictModel


class EventWaitSpec(StrictModel):
    max_wait_sec: FiniteScalar = Field(default=60.0, ge=0.1, le=600)
    poll_sec: FiniteScalar = Field(default=1.0, ge=0.1, le=10)
    max_polls: int = Field(default=128, ge=1, le=512, strict=True)


def public_signature(view):
    native = view["native"]
    available = sorted(
        row["id"]
        for row, flag in zip(native["catalogue"], native["action_mask"])
        if flag
    )
    proposals = [
        (
            name,
            p["candidate"]["id"],
            sorted(a for a, s in p.get("actor_options", {}).items() if s["available"]),
        )
        for name, p in sorted(view["adaptive"]["proposals"].items())
        if p["enabled"]
    ]
    lifecycle = sorted(
        (e["kind"], e["id"], e["values"].get("status_code"))
        for e in native["entities"]
        if e["kind"] in {"request", "job", "product"}
    )
    safety = sorted(
        (e["id"], e["values"].get("safe"), e["values"].get("status_code"))
        for e in native["entities"]
        if e["kind"] == "actor"
    )
    thermal = []
    for actor, state in sorted(view.get("thermal", {}).get("actors", {}).items()):
        thermal.append(
            (
                actor,
                state["safe"],
                state["recovery_conditions_met"],
                state["recovery_permitted"],
                tuple(state["faults"]),
                tuple(state["safe_reasons"]),
                [
                    (
                        k,
                        n["within_trip_limits"],
                        n["within_recovery_limits"],
                        n["heater_requested"],
                        n["heater_power_w"],
                    )
                    for k, n in sorted(state["nodes"].items())
                ],
            )
        )
    coverage = []
    for name, parent in sorted(view["adaptive"]["parents"].items()):
        objective = parent.get("usable", parent)
        coverage.append(
            (
                name,
                parent["fulfilled"],
                objective["acquired"]["fraction"],
                objective["delivered"]["fraction"],
            )
        )
    return {
        "opportunities": (available, proposals),
        "lifecycle": lifecycle,
        "commands": sorted(
            (r["id"], r["actor"], r["kind"], r["until_sec"])
            for r in view["planning_input"]["active"]
        ),
        "safety": safety,
        "thermal": thermal,
        "coverage": coverage,
        "ground": {
            k: {f: copy.deepcopy(v) for f, v in s.items() if f != "time_sec"}
            for k, s in view["planning_input"]["stations"].items()
        },
        "environment": copy.deepcopy(view["environment_events"]),
    }


def run_event_wait(before, duration, settings, advance, deadline):
    """advance(dt, current_view) -> (new_view, reached_public_goal_boundary).

    Observe only declared public state after each native poll. Persistent
    changes are sampled, not a continuous event-detection certificate.
    """
    start = before["native"]["time_sec"]
    initial = public_signature(before)
    current = before
    reason, changed = "poll_budget", []
    polls = 0
    for _ in range(settings.max_polls):
        remaining = duration - (current["native"]["time_sec"] - start)
        if remaining <= 1e-9:
            reason = "timeout"
            break
        previous_time = current["native"]["time_sec"]
        current, boundary = advance(min(settings.poll_sec, remaining), current)
        polls += 1
        if current["native"]["time_sec"] <= previous_time:
            raise ValueError("event wait requires native clock progress")
        signature = public_signature(current)
        changed = sorted(k for k in initial if initial[k] != signature[k])
        if "environment" in changed:
            reason = "environment_event"
            break
        if current["native"]["time_sec"] >= deadline:
            reason = "mission_deadline"
            break
        if boundary:
            reason = "public_boundary"
            break
        if changed:
            reason = "public_change"
            break
        if current["native"]["time_sec"] - start >= duration - 1e-9:
            reason = "timeout"
            break
    elapsed = current["native"]["time_sec"] - start
    if elapsed <= 0:
        raise ValueError("event wait must advance time")
    return (
        elapsed,
        current,
        {
            "stop_reason": reason,
            "changed": changed,
            "polls": polls,
            "requested_sec": duration,
            "poll_sec": settings.poll_sec,
            "scope": "Sampled public changes, native physics on every poll; no continuous completeness guarantee.",
        },
    )


def wait_report(events):
    waits = [
        (e["response"]["feedback"]["event_wait"], e["response"]["elapsed_sec"])
        for e in events
        if "event_wait" in e.get("response", {}).get("feedback", {})
    ]
    counts = {}
    for row, _ in waits:
        counts[row["stop_reason"]] = counts.get(row["stop_reason"], 0) + 1
    return {
        "schema": "space-env.event-wait-report/1",
        "calls": len(waits),
        "polls": sum(row["polls"] for row, _ in waits),
        "elapsed_sec": sum(dt for _, dt in waits),
        "stop_reasons": counts,
    }
