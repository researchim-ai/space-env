"""Continuous J2 fleet downlink benchmark with current-contact product selection."""

import copy
from pathlib import Path

from pydantic import Field

from space_env.reference.operations import ReferenceDownlinkMission
from space_env.runtime.schema import StrictModel
from space_env.scaling.workloads import fleet_geometry
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


class Campaign(StrictModel):
    days: int = Field(default=2, ge=1, le=3, strict=True)
    actors: int = Field(default=2, ge=1, le=8, strict=True)
    planes: int = Field(default=1, ge=1, le=1, strict=True)
    products_per_wave: int = Field(default=3, ge=1, le=8, strict=True)
    outage_day: int | None = Field(default=None, ge=1, le=3, strict=True)


def scenario(value):
    cfg = Campaign.model_validate(value)
    horizon = cfg.days * 86400
    if cfg.outage_day and cfg.outage_day > cfg.days:
        raise ValueError("outage day outside campaign")
    actors, ephemerides, stations = fleet_geometry(cfg, horizon, sample_sec=60.0)
    stations[0]["terminals"] = 1
    station = stations[0]["name"]
    products = []
    for wave in range(4 * cfg.days):
        for index, actor in enumerate(actors):
            for slot in range(cfg.products_per_wave):
                products.append(
                    {
                        "id": f"{wave}-{index}-{slot}",
                        "actor": actor,
                        "destination": station,
                        "ready_sec": wave * 21600,
                        "deadline_sec": (wave + 1) * 21600,
                        "size_bits": (1 + (slot + index + wave) % 3) * 60000000,
                        "priority": 1 + (wave + 3 * slot + index) % 5,
                    }
                )
    return {
        "schema": "space-env.reference-downlink-spec/1",
        "horizon_sec": horizon,
        "resource_step_sec": 30.0,
        "ephemerides": ephemerides,
        "stations": stations,
        "products": products,
        "vehicles": {
            a: {"memory_bits": 20e9, "battery_wh": 1000.0, "rate_bps": 1e6}
            for a in actors
        },
        "outages": []
        if not cfg.outage_day
        else [
            {
                "station": station,
                "start_sec": (cfg.outage_day - 1) * 86400,
                "end_sec": cfg.outage_day * 86400,
            }
        ],
    }


def candidates(mission):
    now = mission.clock
    current = mission.observation()["actors"]
    return [
        {
            "id": p.id,
            "actor": p.actor,
            "priority": p.priority,
            "deadline_sec": p.deadline_sec,
            "remaining_bits": mission.remaining[p.id],
            "soc": current[p.actor]["soc"],
        }
        for p in mission.products.values()
        if p.ready_sec <= now < p.deadline_sec
        and mission.remaining[p.id] > 0
        and p.destination in current[p.actor]["contacts"]
    ]


def rollout(initial, choose):
    mission = copy.deepcopy(initial)
    decisions = []
    while mission.clock < mission.horizon_sec:
        duration = min(120.0, mission.horizon_sec - mission.clock)
        options = candidates(mission)
        actions, products = {}, {}
        if options:
            view = {
                "time_sec": mission.clock,
                "duration_sec": duration,
                "products": options,
            }
            selected = choose(copy.deepcopy(view))
            if selected is not None:
                if selected not in [r["id"] for r in options]:
                    raise ValueError("invalid product selection")
                product = mission.products[selected]
                actions[product.actor] = product.destination
                products[product.actor] = selected
            decisions.append({"view": view, "selected": selected})
        mission.step(duration, actions, products=products, _emit_report=False)
    report = mission.report()
    if any(
        abs(v["balance_error_wh"]) > 1e-7 for v in report["energy_ledger"].values()
    ) or any(
        abs(v["balance_error_bits"]) > 0.01 for v in report["inventory_ledger"].values()
    ):
        raise ValueError("resource conservation failed")
    delivered = [r for r in report["products"] if r["status"] == "delivered_on_time"]
    return {
        "decisions": decisions,
        "report": report,
        "summary": {
            "orders": len(mission.products),
            "on_time": len(delivered),
            "priority_delivered": sum(
                mission.products[r["id"]].priority for r in delivered
            ),
            "priority_total": sum(p.priority for p in mission.products.values()),
            "calls": len(decisions),
            "time_sec": mission.clock,
            "on_time_bits": report["on_time_bits"],
        },
    }


def replay(initial, record):
    actions = iter(record["decisions"])

    def choose(view):
        row = next(actions, None)
        if row is None or canonical_json(view) != canonical_json(row["view"]):
            raise ValueError("decision observation mismatch")
        return row["selected"]

    if digest(rollout(initial, choose)) != digest(record):
        raise ValueError("campaign replay mismatch")


def compare(value, output, *, agent=None):
    spec = scenario(value)
    initial = ReferenceDownlinkMission(spec)
    directory = Path(output)
    directory.mkdir(parents=True, exist_ok=False)
    atomic_write(directory / "scenario.json", canonical_json(spec))
    policies = {
        "fifo": lambda v: v["products"][0]["id"],
        "priority": lambda v: max(
            v["products"], key=lambda p: (p["priority"], -p["remaining_bits"])
        )["id"],
        "idle": lambda v: None,
    }
    if agent is not None:
        policies["agent"] = agent
    summaries = {}
    for name, policy in policies.items():
        record = rollout(initial, policy)
        replay(initial, record)
        atomic_write(directory / f"{name}.json", canonical_json(record))
        summaries[name] = {**record["summary"], "sha256": digest(record)}
    body = {
        "schema": "space-env.multiday/1",
        "scenario_sha256": digest(spec),
        "policies": summaries,
        "scope": "Synthetic preloaded products, one terminal, fixed J2 ephemerides, battery only, 120 s control grid. Replay validates actions and state, not model identity.",
    }
    result = {**body, "sha256": digest(body)}
    atomic_write(directory / "comparison.json", canonical_json(result))
    return result


def verify_comparison(output):
    """Cold replay from the saved scene. Does not require the inference provider."""
    from space_env.llm.episode import _json

    directory = Path(output)
    result = _json((directory / "comparison.json").read_text())
    spec = _json((directory / "scenario.json").read_text())
    if (
        result.get("schema") != "space-env.multiday/1"
        or result.get("sha256")
        != digest({k: v for k, v in result.items() if k != "sha256"})
        or digest(spec) != result["scenario_sha256"]
    ):
        raise ValueError("invalid multiday comparison or scene")
    if set(result["policies"]) not in (
        {"fifo", "priority", "idle"},
        {"fifo", "priority", "idle", "agent"},
    ):
        raise ValueError("invalid comparison policies")
    initial = ReferenceDownlinkMission(spec)
    for name, row in result["policies"].items():
        record = _json((directory / f"{name}.json").read_text())
        if canonical_json(row) != canonical_json(
            {**record["summary"], "sha256": digest(record)}
        ):
            raise ValueError("policy result mismatch")
        replay(initial, record)
    return result
