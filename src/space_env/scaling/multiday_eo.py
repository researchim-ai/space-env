"""Continuous native EO orders, processing, DTN custody and ground delivery."""

import copy
import itertools
import json
import math
from importlib.resources import files
from pathlib import Path

from pydantic import Field, model_validator

from space_env.runtime import AccessPolicy, MissionRuntime, lifecycle_scenario
from space_env.runtime.schema import StrictModel
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def scene(horizon):
    definition = json.loads(
        files("space_env").joinpath("configs/operator_relay.json").read_text()
    )["scenario"]["definition"]
    definition.pop("spacecraft_bus")
    definition.pop("execution")
    definition["horizon_sec"] = float(horizon)
    ops = definition["operations"]
    net = ops["dtn_network"]
    radio = ops["radio_network"]
    ops.update(products=[], outages=[], resource_step_sec=5.0)
    net.update(
        sample_sec=5.0, links=[r for r in net["links"] if r["destination"] == "c"]
    )
    radio.update(sample_sec=5.0)
    # Declare a common sample grid for synthetic fading and the RF budget.
    radio["weather"]["Ground"]["step_sec"] = 5.0
    for group in (
        definition["orbits"],
        ops["vehicles"],
        net["endpoints"],
        radio["transmitters"],
    ):
        group.pop("b")
    for orbit in definition["orbits"].values():
        orbit["integration"] = {"sample_sec": 60.0, "max_step_sec": 60.0}
    for vehicle in ops["vehicles"].values():
        vehicle.update(
            battery_wh=1500.0, memory_bits=100000000.0, solar_mode="ideal_sun_tracking"
        )
    station = ops["stations"][0]
    definition["acquisition_targets"] = [
        {"id": "site", "lat_deg": station["lat_deg"], "lon_deg": station["lon_deg"]}
    ]
    definition["acquisition_sensors"] = {"a": {"max_off_nadir_deg": 55.0}}
    definition["lifecycle"] = {
        "payloads": {"a": {"power_w": 10.0}},
        "execution_step_sec": 5.0,
    }
    scenario = lifecycle_scenario(
        definition, id="continuous-eo", lineage="synthetic-relay"
    )
    scenario["limits"]["max_advance_sec"] = 43200.0
    return scenario


def arrival(rid, now, deadline, priority=1):
    return {
        "id": "arrival-" + rid,
        "type": "request_added",
        "time_sec": now,
        "source": "synthetic-orders",
        "reason": "new collection",
        "payload": {
            "request": {
                "id": rid,
                "target_id": "site",
                "eligible_actors": ["a"],
                "release_sec": now,
                "deadline_sec": float(deadline),
                "priority": priority,
                "acquisition_sec": 5.0,
                "raw_product_id": "raw-" + rid,
                "raw_size_bits": 1000000,
                "delivery_product_id": "final-" + rid,
                "destination_id": "Ground",
            },
            "jobs": [
                {
                    "id": "job-" + rid,
                    "inputs": ["raw-" + rid],
                    "outputs": [{"id": "final-" + rid, "size_bits": 500000}],
                    "work_sec": 10.0,
                    "workspace_bits": 100000,
                    "power_w": 5.0,
                }
            ],
        },
    }


def mutate(runtime, method, arg):
    return getattr(runtime, method)(
        arg,
        expected_revision=runtime.revision,
        idempotency_key=f"op-{runtime.revision}",
    )


STEPS = (
    ("imaging", "a", 5.0),
    ("transform", "a", 10.0),
    ("relay", "a", 10.0),
    ("downlink", "c", 10.0),
)


class Order(StrictModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    release_sec: int = Field(strict=True, ge=0)
    deadline_sec: int = Field(strict=True, gt=0)
    priority: int = Field(strict=True, ge=0)


class Orders(StrictModel):
    downlink_attempts: int = Field(default=4, ge=1, le=8, strict=True)
    horizon_sec: int = Field(default=172800, strict=True, ge=60, le=259200)
    ground_closed_until_sec: int = Field(default=0, strict=True, ge=0)
    orders: tuple[Order, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def check(self):
        if self.ground_closed_until_sec > self.horizon_sec or any(
            not o.release_sec < o.deadline_sec <= self.horizon_sec for o in self.orders
        ):
            raise ValueError("invalid timeline")
        if len({o.id for o in self.orders}) != len(self.orders) or sorted(
            self.orders, key=lambda o: o.release_sec
        ) != list(self.orders):
            raise ValueError("unique orders sorted by release required")
        return self


def evaluate(report, cfg):
    life = report["lifecycle"]
    versions = {}
    fleet = getattr(cfg, "fleet", None)
    for o in cfg.orders:
        ids = [o.id]
        while (
            fleet
            and len(ids) <= len(fleet.losses)
            and f"{o.id}.{len(ids)}" in life["requests"]
        ):
            ids.append(f"{o.id}.{len(ids)}")
        versions[o.id] = ids
    if (
        set(life["requests"]) != {rid for ids in versions.values() for rid in ids}
        or report["time_sec"] != cfg.horizon_sec
    ):
        raise ValueError("incomplete campaign")
    if any(abs(v["balance_error_bits"]) > 0.01 for v in life["ledger"].values()) or any(
        abs(v["balance_error_wh"]) > 1e-7 for v in report["energy_ledger"].values()
    ):
        raise ValueError("conservation failure")
    dtn = report["dtn"]
    if abs(dtn["wire_balance_error_bits"]) > 0.01 or any(
        abs(v) > 0.01 for v in dtn["receiver_balance_error_bits"].values()
    ):
        raise ValueError("DTN conservation failure")
    rows = []
    for o in cfg.orders:
        ids = versions[o.id]
        for old, new in itertools.pairwise(ids):
            prior = life["requests"][old]
            replacement = life["requests"][new]
            holder = prior.get("actor")
            for transfer in dtn["custody_history"]:
                if transfer["product_id"] == "final-" + old:
                    holder = transfer["destination"]
            if (
                prior["status"] not in {"failed", "cancelled"}
                or replacement["release_sec"] != fleet.losses.get(holder)
                or replacement["release_sec"] <= prior["release_sec"]
                or replacement["destination_id"] != prior["destination_id"]
                or replacement["deadline_sec"] != o.deadline_sec
                or replacement["priority"] != o.priority
                or replacement["target_id"] != o.target
            ):
                raise ValueError("invalid loss recovery lineage")
        rid = ids[-1]
        req = life["requests"][rid]
        pid = "final-" + rid
        raw = life["artifacts"].get("raw-" + rid, {})
        final = life["artifacts"].get(pid, {})
        custody = [
            c for c in report["dtn"]["custody_history"] if c["product_id"] == pid
        ]
        receipts = [r for r in report["receipts"] if r["product_id"] == pid]
        delivered = req.get("delivered_sec")
        station = req["destination_id"]
        gateway = custody[-1]["destination"] if custody else None
        source = req.get("actor")
        route = [hop["destination"] for hop in custody]
        previous = source
        last = final.get("created_sec", 0)
        for hop in custody:
            if fleet:
                peers = (
                    fleet.gateways
                    if previous in fleet.imagers
                    else fleet.forwarding.get(previous, ())
                )
            else:
                peers = {"c"} if previous == "a" else ()
            if (
                hop["source"] != previous
                or hop["destination"] not in peers
                or hop["bits"] != 500000
                or hop["time_sec"] < last
            ):
                raise ValueError("missing delivery lineage")
            previous, last = hop["destination"], hop["time_sec"]
        if len(set(route)) != len(route):
            raise ValueError("cyclic delivery lineage")
        if req["status"] == "completed" and not (
            custody
            and (
                not fleet
                or (gateway not in fleet.forwarding and req["target_id"] == o.target)
            )
            and custody[0]["source"] == source == raw["actor"]
            and source in (fleet.imagers if fleet else {"a"})
            and gateway in (fleet.gateways if fleet else {"c"})
            and station in (fleet.stations if fleet else {"Ground"})
            and (not fleet or o.station in (None, station))
            and custody[0]["bits"] == 500000
            and any(
                a["product_id"] == pid
                and rid in a["fulfilled_request_ids"]
                and a["acknowledged_sec"] == delivered
                for a in life["acknowledgements"]
            )
            and math.isclose(
                math.fsum(r["bits"] for r in receipts), 500000, rel_tol=0, abs_tol=0.01
            )
            and all(
                r["actor"] == gateway
                and r["station"] in (station, *getattr(o, "backup_stations", ()))
                for r in receipts
            )
            and o.release_sec
            <= raw["created_sec"]
            <= final["created_sec"]
            <= custody[-1]["time_sec"]
            <= min(r["start_sec"] for r in receipts)
            <= delivered
            <= o.deadline_sec
        ):
            raise ValueError("missing delivery lineage")
        rows.append(
            {
                "id": o.id,
                **({"request_ids": ids} if len(ids) > 1 else {}),
                **(
                    {
                        "receiving_stations": sorted({r["station"] for r in receipts}),
                        "target": o.target,
                        "route": route,
                        "imager": source,
                        "gateway": gateway,
                        "station": station,
                    }
                    if fleet
                    else {}
                ),
                "status": req["status"],
                "reason": req.get("reason"),
                "acquired_sec": raw.get("created_sec"),
                "processed_sec": final.get("created_sec"),
                "custody_sec": custody[-1]["time_sec"] if custody else None,
                "delivered_sec": delivered,
                "cpu_sec": sum(life["jobs"]["job-" + key]["work_sec"] for key in ids),
            }
        )
    extra = {}
    if fleet and cfg.archive:
        from space_env.scaling.ground_archive import archive_report

        extra["archive"] = archive_report(rows, report["receipts"], cfg)
    return {
        **extra,
        "orders": rows,
        "completed": sum(r["status"] == "completed" for r in rows),
        "time_sec": report["time_sec"],
    }


def _config(config):
    if "fleet" in config:
        from space_env.scaling.fleet_eo import Campaign

        return Campaign.model_validate(config)
    return Orders.model_validate(config)


def _simulate(cfg, choose):
    if hasattr(cfg, "fleet"):
        from space_env.scaling.fleet_eo import simulate

        return simulate(cfg, choose)
    spec = scene(cfg.horizon_sec)
    if cfg.ground_closed_until_sec:
        spec["definition"]["operations"]["outages"] = [
            {
                "station": "Ground",
                "start_sec": 0.0,
                "end_sec": cfg.ground_closed_until_sec,
            }
        ]
    access = AccessPolicy(truth=True, forecast=True)
    runtime = MissionRuntime(spec, access=access, audit_mode="compact")
    windows = runtime.forecast_acquisition("a", "site")["result"]["opportunities"]
    contacts = runtime.forecast("c", "Ground")["windows"]
    releases = list(cfg.orders)
    stages = {o.id: 0 for o in cfg.orders}
    attempts = {o.id: 0 for o in cfg.orders}
    issued = {}
    decisions = []
    while runtime.time_sec < runtime.horizon_sec:
        now = runtime.time_sec
        while releases and releases[0].release_sec == now:
            order = releases.pop(0)
            issued[order.id] = order
            mutate(
                runtime,
                "inject",
                [arrival(order.id, now, order.deadline_sec, order.priority)],
            )
        next_release = releases[0].release_sec if releases else runtime.horizon_sec
        eligible = []
        wake = [next_release]
        for rid, o in issued.items():
            if now >= o.deadline_sec:
                continue
            step = stages[rid]
            if step >= 4:
                continue
            kind, actor, duration = STEPS[step]
            if now + duration > o.deadline_sec:
                continue
            if kind in ("imaging", "downlink"):
                spans = windows if kind == "imaging" else contacts
                prefix = "usable_" if kind == "imaging" else ""
                start = next(
                    (
                        max(now, math.ceil(w[prefix + "start_sec"]))
                        for w in spans
                        if max(now, math.ceil(w[prefix + "start_sec"])) + duration
                        <= min(o.deadline_sec, w[prefix + "end_sec"])
                    ),
                    None,
                )
                if start is None:
                    continue
                if start > now:
                    wake.append(start)
                    continue
            if kind == "downlink" and not any(
                p["id"] == "final-" + rid and p["remaining_bits"] > 0
                for p in runtime.inventory("c")["products"]
            ):
                continue
            eligible.append(
                {
                    "id": rid,
                    "kind": kind,
                    "actor": actor,
                    "duration_sec": duration,
                    "attempt": attempts[rid] + 1 if kind == "downlink" else 1,
                    "priority": o.priority,
                    "deadline_sec": o.deadline_sec,
                }
            )
        if not eligible:
            mutate(runtime, "advance", min(43200.0, min(wake) - now))
            continue
        view = {"time_sec": now, "options": eligible}
        rid = (
            choose(copy.deepcopy(view))
            if choose
            else max(eligible, key=lambda a: (a["priority"], -a["deadline_sec"]))["id"]
        )
        option = next((a for a in eligible if a["id"] == rid), None)
        if option is None:
            raise ValueError("unknown or unavailable order")
        decisions.append({"view": view, "selected": rid})
        kind = option["kind"]
        fields = {
            "imaging": {"request_id": rid},
            "transform": {"job_id": "job-" + rid},
            "relay": {
                "product_id": "final-" + rid,
                "destination_id": "c",
                "relay": {"ttl_sec": issued[rid].deadline_sec - now},
            },
            "downlink": {"product_id": "final-" + rid, "destination_id": "Ground"},
        }[kind]
        end = now + option["duration_sec"]
        mutate(
            runtime,
            "submit",
            [
                {
                    "actor_id": option["actor"],
                    "command_id": f"{kind}-{option['attempt']}-{rid}",
                    "duration_sec": option["duration_sec"],
                    "kind": kind,
                    **fields,
                }
            ],
        )
        while releases and releases[0].release_sec < end:
            order = releases.pop(0)
            if runtime.time_sec < order.release_sec:
                mutate(runtime, "advance", order.release_sec - runtime.time_sec)
            issued[order.id] = order
            mutate(
                runtime,
                "inject",
                [
                    arrival(
                        order.id, runtime.time_sec, order.deadline_sec, order.priority
                    )
                ],
            )
        mutate(runtime, "advance", end - runtime.time_sec)
        life = runtime._backend.lifecycle
        ok = {
            "imaging": "raw-" + rid in life.artifacts,
            "transform": "final-" + rid in life.artifacts,
            "relay": any(
                p["id"] == "final-" + rid for p in runtime.inventory("c")["products"]
            ),
            "downlink": life.request_state[rid]["status"] == "completed",
        }[kind]
        if kind == "downlink":
            attempts[rid] += 1
            if not ok and attempts[rid] < cfg.downlink_attempts:
                # Only the existing gateway inventory can fund a retry.
                continue
        stages[rid] = stages[rid] + 1 if ok else 4
    return runtime, decisions


def _results(runtime, decisions, cfg):
    checkpoint = runtime.checkpoint(compact=True)
    report = runtime._backend.report()

    result = evaluate(report, cfg)
    if getattr(getattr(cfg, "fleet", None), "catalog_anchor", None):
        from space_env.scaling.catalog_fleet import snapshot

        result["orbit_source"] = snapshot(cfg.fleet.catalog_anchor)[2]
    body = {
        "schema": "space-env.fleet-eo/1"
        if hasattr(cfg, "fleet")
        else "space-env.multiday-eo/1",
        "specification": cfg.model_dump(mode="json"),
        "decisions": decisions,
        "checkpoint_sha256": checkpoint["sha256"],
        "report_sha256": digest(report),
        **result,
    }
    return checkpoint, report, {**body, "sha256": digest(body)}


def run_campaign(config, output, *, choose=None):
    """Run a trusted scheduling callback on owned current options and replay every operation."""
    cfg = _config(config)
    path = Path(output)
    path.mkdir(parents=True, exist_ok=False)
    runtime, decisions = _simulate(cfg, choose)
    checkpoint, report, summary = _results(runtime, decisions, cfg)
    atomic_write(path / "checkpoint.json", canonical_json(checkpoint))
    restored = MissionRuntime.from_checkpoint(checkpoint, access=runtime.access)
    if digest(report) != digest(restored._backend.report()):
        raise ValueError("cold replay mismatch")
    atomic_write(path / "native.json", canonical_json(report))
    atomic_write(path / "summary.json", canonical_json(summary))
    return summary


def verify_campaign(output):
    """Rebuild the order stream and options from scratch, including the schedule."""
    from space_env.llm.episode import _json

    path = Path(output)
    summary = _json((path / "summary.json").read_text())
    cfg = _config(summary["specification"])
    choices = iter(summary["decisions"])

    def choose(view):
        row = next(choices, None)
        if row is None or canonical_json(view) != canonical_json(row["view"]):
            raise ValueError("EO observation mismatch")
        return row["selected"]

    runtime, decisions = _simulate(cfg, choose)
    checkpoint, report, expected = _results(runtime, decisions, cfg)
    if (
        canonical_json(expected) != canonical_json(summary)
        or canonical_json(checkpoint)
        != canonical_json(_json((path / "checkpoint.json").read_text()))
        or canonical_json(report)
        != canonical_json(_json((path / "native.json").read_text()))
    ):
        raise ValueError("EO campaign replay mismatch")
    return expected
