"""Causal bridge to the existing bounded joint-action/owner planner.

Plans select current catalogue commands; native execution owns request binding.
No assignment ledger edits, product moves, future goals or forecasts in policy.
"""

import copy

from space_env.planning.model import PlanningInput, make_input
from space_env.planning.policy import BaselinePolicy
from space_env.simulation.snapshot import canonical_json, digest


def allocation_observation(session, observation):
    public = make_input(session, conditional_claims=True).view()
    native = copy.deepcopy(observation["native"])
    visible = {r["id"] for r in native["catalogue"]}
    public["actions"] = {k: v for k, v in public["actions"].items() if k in visible}
    routes = {r["action_id"]: r for r in observation.get("relay_routes", [])}
    for row in native["catalogue"]:
        if row.get("command_kinds") == ["relay"] and not routes.get(row["id"], {}).get(
            "available"
        ):
            row["enabled"] = False
    native["action_mask"] = [int(r["enabled"]) for r in native["catalogue"]]
    native["binding"] = digest(native)
    public["observation"] = native
    requests = {r["id"] for r in native["entities"] if r["kind"] == "request"}
    assignments = {}
    for actor in (r["id"] for r in native["entities"] if r["kind"] == "actor"):
        view = session._runtime.observe(actor)["actors"][actor]
        for request in view.get("lifecycle", {}).get("requests", []):
            if request["id"] in requests:
                assignments[request["id"]] = {
                    "actor": request.get("actor"),
                    "status": request["status"],
                    "eligible_actors": list(request["eligible_actors"]),
                }
    return {
        "planning_input": public,
        "request_assignments": assignments,
        "allocation_scope": "current eligible catalogue owners and joint resource claims; native acquisition commits ownership; bounded heuristic, no future feasibility or global optimum",
    }


def allocation_decision(observation):
    if (
        observation.get("schema") != "space-env.agent-campaign-observation/1"
        or "planning_input" not in observation
    ):
        raise ValueError("public allocation observation required")
    value = copy.deepcopy(observation["planning_input"])
    # A cancelled order may still have a perfectly transferable product.
    # Suppress new work for it without changing native masks or custody.
    cancelled = {
        rid
        for rid, state in observation.get("request_assignments", {}).items()
        if state["status"] == "cancelled"
    }
    if cancelled:
        native = value["observation"]
        for index, row in enumerate(native["catalogue"]):
            if row.get("request_ref") in cancelled:
                row.update(enabled=False, reason="request_cancelled")
                native["action_mask"][index] = 0
        native.pop("binding", None)
        native["binding"] = digest(native)
    if (
        value["observation"]["revision"] != observation["revision"]
        or value["observation"]["time_sec"] != observation["native"]["time_sec"]
    ):
        raise ValueError("allocation clock/revision mismatch")
    # Receding current-window search, deliberately no persistent speculative owner.
    # Existing planner excludes duplicate request/job intents and receiver conflicts.
    decision = BaselinePolicy(
        {
            "name": "route_aware_rolling",
            "decision_sec": 1.0,
            "max_nodes": 512,
            "max_candidates": 32,
            "reclaim_acked_downlinks": True,
        }
    ).decide(PlanningInput(canonical_json(value)))
    return {
        "action": {
            "choices": {"@central": decision["action_ids"]},
            "advance_sec": decision["advance_sec"],
        },
        "planning": decision,
    }
