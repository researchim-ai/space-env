"""Event-driven parallel EO scheduling over a synthetic polar formation."""

import copy
import heapq
import math
from typing import Annotated

from pydantic import Field, model_validator

from space_env.runtime import AccessPolicy, MissionRuntime
from space_env.runtime.schema import StrictModel
from space_env.scaling.catalog_fleet import Anchor, initialize
from space_env.scaling.ground_archive import (
    Archive,
    annotate_downlinks,
    archive_observation,
)
from space_env.scaling.multiday_eo import STEPS, Order, Orders, arrival, mutate, scene

Name = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,23}$")]
Phase = Annotated[float, Field(ge=-2, le=2)]
Interval = tuple[
    Annotated[int, Field(ge=0, strict=True)], Annotated[int, Field(gt=0, strict=True)]
]


class Point(StrictModel):
    lat_deg: float = Field(ge=-90, le=90)
    lon_deg: float = Field(ge=-180, le=180)


class Station(Point):
    incidents: tuple[Interval, ...] = Field(default=(), max_length=32)
    outages: tuple[Interval, ...] = Field(default=(), max_length=32)


class Fleet(StrictModel):
    catalog_anchor: Anchor | None = None
    allow_predicted_eop: bool = Field(default=False, strict=True)
    targets: dict[Name, Point] = Field(default_factory=dict, max_length=32)
    losses: dict[Name, Annotated[int, Field(strict=True, ge=0)]] = Field(
        default_factory=dict
    )
    radio_incidents: dict[Name, tuple[Interval, ...]] = Field(default_factory=dict)
    coordination_sec: int = Field(default=0, ge=0, le=3600, strict=True)
    forwarding: dict[Name, tuple[Name, ...]] = Field(default_factory=dict)
    imagers: dict[Name, Phase] = Field(min_length=1, max_length=8)
    gateways: dict[Name, Phase] = Field(min_length=1, max_length=8)
    stations: dict[Name, Station] = Field(min_length=1, max_length=8)
    link_outages: dict[str, tuple[Interval, ...]] = Field(default_factory=dict)
    parallel: bool = Field(default=True, strict=True)


class FleetOrder(Order):
    backup_stations: tuple[Name, ...] = Field(default=(), max_length=7)
    target: Name = "site"
    station: Name | None = None


class Campaign(Orders):
    archive: Archive | None = None
    fleet: Fleet
    orders: tuple[FleetOrder, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def consistent(self):
        f = self.fleet
        phases = [*f.imagers.values(), *f.gateways.values()]
        if len(set(phases)) != len(phases) or set(f.imagers) & set(f.gateways):
            raise ValueError("distinct spacecraft and orbital phases required")
        if self.ground_closed_until_sec or any(
            o.station is not None and o.station not in f.stations for o in self.orders
        ):
            raise ValueError("use named fleet stations and their outages")
        for order in self.orders:
            backups = order.backup_stations
            if backups and (
                not order.station
                or order.station in backups
                or len(set(backups)) != len(backups)
                or set(backups) - set(f.stations)
            ):
                raise ValueError("invalid backup stations")
        if set(f.losses) - set(f.imagers) - set(f.gateways) or any(
            t >= self.horizon_sec for t in f.losses.values()
        ):
            raise ValueError("invalid spacecraft loss")
        if set(f.radio_incidents) - set(f.imagers) - set(f.gateways):
            raise ValueError("unknown spacecraft radio")
        links = {a + ":" + g for a in f.imagers for g in f.gateways}
        if any(o.target not in (f.targets or {"site"}) for o in self.orders):
            raise ValueError("unknown target")
        exits = set(f.gateways) - set(f.forwarding)
        for a, peers in f.forwarding.items():
            if (
                a not in f.gateways
                or not peers
                or a in peers
                or len(set(peers)) != len(peers)
                or set(peers) - set(f.gateways)
            ):
                raise ValueError("invalid forwarding")
            links.update(a + ":" + b for b in peers)
        for _ in f.gateways:
            exits.update(
                a for a, peers in f.forwarding.items() if exits.intersection(peers)
            )
        if exits != set(f.gateways):
            raise ValueError("unreachable ground gateway")
        if set(f.link_outages) - links:
            raise ValueError("unknown fleet link")
        for intervals in [
            *f.radio_incidents.values(),
            *(s.incidents for s in f.stations.values()),
            *(s.outages for s in f.stations.values()),
            *f.link_outages.values(),
        ]:
            previous = 0
            for start, end in intervals:
                if not previous <= start < end <= self.horizon_sec:
                    raise ValueError("invalid or overlapping outages")
                previous = end
        return self


def build_scene(cfg):
    spec = scene(cfg.horizon_sec)
    f = cfg.fleet
    d = spec["definition"]
    ops = d["operations"]
    net, radio = ops["dtn_network"], ops["radio_network"]
    actors = {**f.imagers, **f.gateways}
    spec["actor_order"] = sorted(actors)
    spec["id"] = "fleet-eo"
    for group in (
        d["orbits"],
        ops["vehicles"],
        net["endpoints"],
        radio["transmitters"],
    ):
        template = group["a"]
        group.clear()
        group.update({k: copy.deepcopy(template) for k in actors})
    if f.catalog_anchor:
        if not f.allow_predicted_eop:
            raise ValueError("catalog epoch requires allow_predicted_eop=True")
        d["eop"]["allow_predictions"] = True
        initialize(d["orbits"], actors, f.catalog_anchor)
    else:
        for actor, phase in actors.items():
            initial = d["orbits"][actor]["initial"]
            angle = math.radians(phase)
            for key in ("r_m", "v_m_s"):
                x, y, z = initial[key]
                initial[key] = [
                    x * math.cos(angle) - z * math.sin(angle),
                    y,
                    x * math.sin(angle) + z * math.cos(angle),
                ]
    d["acquisition_sensors"] = {a: {"max_off_nadir_deg": 55.0} for a in f.imagers}
    d["lifecycle"]["payloads"] = {a: {"power_w": 10.0} for a in f.imagers}
    if f.targets:
        d["acquisition_targets"] = [
            {"id": name, **point.model_dump()}
            for name, point in sorted(f.targets.items())
        ]
    net["links"] = [
        dict(
            copy.deepcopy(net["links"][0]),
            source=a,
            destination=g,
            outages=list(f.link_outages.get(a + ":" + g, ())),
        )
        for a in sorted(set(f.imagers) | set(f.forwarding))
        for g in sorted(f.forwarding.get(a, f.gateways))
    ]
    ops["stations"] = [
        {"name": name, "lat_deg": s.lat_deg, "lon_deg": s.lon_deg, "terminals": 1}
        for name, s in sorted(f.stations.items())
    ]
    ops["outages"] = [
        {"station": name, "start_sec": start, "end_sec": end}
        for name, s in sorted(f.stations.items())
        for start, end in s.outages
    ]
    for key in ("receivers", "weather"):
        radio[key] = {name: copy.deepcopy(radio[key]["Ground"]) for name in f.stations}
    for i, name in enumerate(sorted(f.stations)):
        radio["weather"][name]["seed"] = 42 + i
    return spec


def slot(spans, now, duration, deadline, prefix=""):
    for w in spans:
        start = max(now, math.ceil(w[prefix + "start_sec"]))
        if start + duration <= min(deadline, w[prefix + "end_sec"]):
            return start
    return math.inf


def link_start(f, actor, g, now):
    for start, end in f.link_outages.get(actor + ":" + g, ()):
        if now < end and now + 10 > start:
            now = end
    return now


def command_id(op):
    hop = f"-hop{len(op['route'])}" if op["kind"] == "relay" and op["route"] else ""
    return f"{op['kind']}{hop}-{op['attempt']}-{op.get('request_id', op['order_id'])}"


def simulate(cfg, choose):
    f = cfg.fleet
    runtime = MissionRuntime(
        build_scene(cfg),
        access=AccessPolicy(truth=True, forecast=True),
        audit_mode="compact",
    )
    images = {
        a: {
            target: runtime.forecast_acquisition(a, target)["result"]["opportunities"]
            for target in sorted(f.targets or {"site"})
        }
        for a in sorted(f.imagers)
    }
    faults = sorted(
        (start, end, s)
        for s, station in f.stations.items()
        for start, end in station.incidents
    )
    failures = sorted(
        (start, end, actor)
        for actor, spans in f.radio_incidents.items()
        for start, end in spans
    )
    offline = {}
    ready = {}
    paths = {o.id: [] for o in cfg.orders}
    contacts = {
        (g, s): runtime.forecast(g, s)["windows"]
        for g in sorted(f.gateways)
        for s in sorted(f.stations)
    }
    pending = list(cfg.orders)
    losses = sorted((t, node) for node, t in f.losses.items())
    lost = set()
    revision = {o.id: 0 for o in cfg.orders}

    def request_id(rid):
        return f"{rid}.{revision[rid]}" if revision[rid] else rid

    issued = {}
    stations = {}
    owner = {}
    stage = {o.id: 0 for o in pending}
    attempts = {o.id: 0 for o in pending}
    active = {}
    decisions = []

    def issue(o, now):
        event = arrival(request_id(o.id), now, o.deadline_sec, o.priority)
        event["payload"]["request"].update(
            target_id=o.target,
            destination_id=stations[o.id],
            backup_stations=list(o.backup_stations),
            eligible_actors=list(images),
        )
        mutate(runtime, "inject", [event])

    def inventory(actor, rid):
        return any(
            p["id"] == "final-" + request_id(rid) and p["remaining_bits"] > 0
            for p in runtime.inventory(actor)["products"]
        )

    def contact_after_relay(actor, station, ready, deadline, visited=()):
        # Waiting for the first available slot preserves earliest-arrival ordering.
        queue = [(ready, actor)]
        seen = set(visited) | lost
        best = math.inf
        while queue:
            t, node = heapq.heappop(queue)
            if node in seen or t + 10 > deadline or t >= best:
                continue
            seen.add(node)
            if node not in f.forwarding:
                best = min(best, slot(contacts[node, station], t, 10, deadline))
            else:
                for peer in f.forwarding[node]:
                    if peer not in seen:
                        heapq.heappush(queue, (link_start(f, node, peer, t) + 10, peer))
        return best

    def contact_after_image(actor, station, start, deadline):
        return min(
            contact_after_relay(
                g, station, link_start(f, actor, g, start + 15) + 10, deadline
            )
            for g in f.gateways
        )

    def best_contact(actor, order, start, visited=()):
        return min(
            contact_after_relay(actor, s, start, order.deadline_sec, visited)
            for s in (stations[order.id], *order.backup_stations)
        )

    while runtime.time_sec < cfg.horizon_sec:
        now = runtime.time_sec
        while faults and faults[0][0] == now:
            start, end, name = faults.pop(0)
            mutate(
                runtime,
                "inject",
                [
                    {
                        "type": "station_outage_added",
                        "id": f"incident-{name}-{start}",
                        "time_sec": now,
                        "source": "station-monitor",
                        "reason": "unexpected service interruption",
                        "payload": {
                            "station": name,
                            "start_sec": float(start),
                            "end_sec": float(end),
                        },
                    }
                ],
            )
            for g in f.gateways:
                contacts[g, name] = runtime.forecast(g, name)["windows"]
        removed = set()
        while losses and losses[0][0] == now:
            removed.add(losses.pop(0)[1])
        lost.update(removed)
        for rid, (end, op) in list(active.items()):
            if end > now and removed.intersection((op["actor"], op["gateway"])):
                mutate(runtime, "cancel", command_id(op))
                active[rid] = (now, op)
        while failures and failures[0][0] == now:
            _, until, actor = failures.pop(0)
            offline[actor] = until
            for rid, (end, op) in list(active.items()):
                if (
                    end <= now
                    or op["kind"] not in ("relay", "downlink")
                    or actor not in (op["actor"], op["gateway"])
                ):
                    continue
                mutate(runtime, "cancel", command_id(op))
                active[rid] = (now, op)
        for rid, (end, op) in list(active.items()):
            if end > now:
                continue
            del active[rid]
            life = runtime._backend.lifecycle
            kind = op["kind"]
            for node in (op["actor"], op["gateway"]):
                if node is not None:
                    ready[node] = now + f.coordination_sec
            if kind == "imaging":
                ok = "raw-" + request_id(rid) in life.artifacts
                owner[rid] = op["actor"]
            elif kind == "transform":
                ok = "final-" + request_id(rid) in life.artifacts
            elif kind == "relay":
                ok = inventory(op["gateway"], rid)
                if not ok and inventory(op["actor"], rid) and attempts[rid] < 7:
                    attempts[rid] += 1
                    continue
                owner[rid] = op["gateway"]
                attempts[rid] = 0
                if ok:
                    paths[rid].append(owner[rid])
                    if owner[rid] in f.forwarding:
                        continue
            else:
                attempts[rid] += 1
                ok = life.request_state[request_id(rid)]["status"] == "completed"
                if not ok and attempts[rid] < cfg.downlink_attempts:
                    continue
            stage[rid] = stage[rid] + 1 if ok else 4

        # Settle custody first. An acknowledged transfer survives loss of its sender.
        for rid, o in issued.items():
            if owner.get(rid) not in removed or now >= o.deadline_sec:
                continue
            life = runtime._backend.lifecycle
            old = request_id(rid)
            status = life.request_state[old]["status"]
            if status in {"completed", "cancelled", "expired"}:
                continue
            if "final-" + old in life.artifacts and not inventory(owner[rid], rid):
                continue  # all bytes already on the ground, ACK may still be pending
            if status != "failed":
                mutate(
                    runtime,
                    "inject",
                    [
                        {
                            "id": "retire-" + old,
                            "time_sec": now,
                            "type": "request_cancelled",
                            "source": "fleet-monitor",
                            "reason": "spacecraft lost",
                            "payload": {"request_id": old},
                        }
                    ],
                )
            revision[rid] += 1
            owner.pop(rid)
            paths[rid] = []
            stage[rid] = attempts[rid] = 0
            issue(o, now)

        while pending and pending[0].release_sec == now:
            o = pending.pop(0)
            issued[o.id] = o

            # The native request binds its destination for the lifetime of the product.
            def station_rank(s, now=now, o=o):
                first = (
                    min(
                        contact_after_image(
                            a,
                            s,
                            slot(
                                images[a][o.target], now, 5, o.deadline_sec, "usable_"
                            ),
                            o.deadline_sec,
                        )
                        for a in images
                        if a not in lost
                    )
                    if set(images) - lost
                    else math.inf
                )
                queued = sum(
                    station == s and stage[key] < 4 and issued[key].deadline_sec > now
                    for key, station in stations.items()
                )
                return first, queued, s

            stations[o.id] = o.station or min(f.stations, key=station_rank)
            issue(o, now)

        wake = [cfg.horizon_sec, now + 43200]
        if losses:
            wake.append(losses[0][0])
        if failures:
            wake.append(failures[0][0])
        wake.extend(t for t in [*offline.values(), *ready.values()] if t > now)
        if faults:
            wake.append(faults[0][0])
        if pending:
            wake.append(pending[0].release_sec)
        busy = lost | {node for node, t in ready.items() if t > now}
        used = set()
        for end, op in active.values():
            wake.append(end)
            busy.add(op["actor"])
            if op["kind"] == "relay":
                busy.add(op["gateway"])
            if op["kind"] == "downlink":
                used.add(op["station"])
        options = []
        for rid, o in issued.items():
            if rid in active or stage[rid] >= 4 or (active and not f.parallel):
                continue
            kind, _, duration = STEPS[stage[rid]]
            station = stations[rid]
            if now + duration > o.deadline_sec:
                continue
            for actor in images if kind == "imaging" else [owner[rid]]:
                if actor in busy or (
                    kind in ("relay", "downlink") and offline.get(actor, 0) > now
                ):
                    continue
                for gateway in (
                    sorted(f.forwarding.get(actor, f.gateways))
                    if kind == "relay"
                    else [None]
                ):
                    start = now
                    contact = None
                    if kind == "imaging":
                        start = slot(
                            images[actor][o.target],
                            now,
                            duration,
                            o.deadline_sec,
                            "usable_",
                        )
                        if start == now:
                            contact = min(
                                contact_after_image(actor, s, start, o.deadline_sec)
                                for s in (station, *o.backup_stations)
                            )
                            if not math.isfinite(contact):
                                continue
                    elif kind == "relay":
                        if (
                            gateway in busy
                            or gateway in paths[rid]
                            or offline.get(gateway, 0) > now
                        ):
                            continue
                        start = link_start(f, actor, gateway, now)
                        contact = best_contact(gateway, o, start + duration, paths[rid])
                        if not math.isfinite(contact):
                            continue
                    elif kind == "downlink":
                        if not inventory(actor, rid):
                            continue
                        choices = [
                            (
                                slot(contacts[actor, s], now, duration, o.deadline_sec),
                                i,
                                s,
                            )
                            for i, s in enumerate((station, *o.backup_stations))
                            if s not in used
                        ]
                        if not choices:
                            continue
                        start, _, station = min(choices)
                    if start > now:
                        if start + duration <= o.deadline_sec:
                            wake.append(start)
                        continue
                    options.append(
                        {
                            "id": f"{rid}:{kind}:{actor}:{gateway or station}",
                            "order_id": rid,
                            **(
                                {"request_id": request_id(rid)} if revision[rid] else {}
                            ),
                            "target": o.target,
                            "route": list(paths[rid]),
                            "actor": actor,
                            "gateway": gateway,
                            "station": station,
                            "kind": kind,
                            "contact_sec": contact,
                            "priority": o.priority,
                            "deadline_sec": o.deadline_sec,
                            "duration_sec": duration,
                            "attempt": attempts[rid] + 1,
                        }
                    )
        if not options:
            mutate(runtime, "advance", min(wake) - now)
            continue
        view = {
            "time_sec": now,
            "options": options,
            **({"archive": cfg.archive.model_dump(mode="json")} if cfg.archive else {}),
            **({"lost_actors": sorted(lost)} if lost else {}),
            **(
                {"radio_offline_until": {k: t for k, t in offline.items() if t > now}}
                if offline
                else {}
            ),
            "active": [dict(end_sec=t, **op) for t, op in active.values()],
        }
        if cfg.archive:
            backend = runtime._backend
            view["archive_state"] = archive_observation(
                now, backend.mission.receipts, backend.lifecycle.request_state, cfg
            )
            annotate_downlinks(view, backend.mission.remaining)
        selected = (
            choose(copy.deepcopy(view))
            if choose
            else min(
                options,
                key=lambda a: (
                    -a["priority"],
                    a["deadline_sec"],
                    a["contact_sec"] if a["kind"] == "imaging" else now,
                    a["contact_sec"] or now,
                    a["gateway"] in f.forwarding,
                    a["id"],
                ),
            )["id"]
        )
        op = next((a for a in options if a["id"] == selected), None)
        if op is None:
            raise ValueError("unavailable fleet action")
        decisions.append({"view": view, "selected": selected})
        rid = op["order_id"]
        kind = op["kind"]
        native_id = request_id(rid)
        fields = {
            "imaging": {"request_id": native_id},
            "transform": {"job_id": "job-" + native_id},
            "relay": {
                "product_id": "final-" + native_id,
                "destination_id": op["gateway"],
                "relay": {"ttl_sec": op["deadline_sec"] - now},
            },
            "downlink": {
                "product_id": "final-" + native_id,
                "destination_id": op["station"],
            },
        }[kind]
        mutate(
            runtime,
            "submit",
            [
                dict(
                    actor_id=op["actor"],
                    command_id=command_id(op),
                    duration_sec=op["duration_sec"],
                    kind=kind,
                    **fields,
                )
            ],
        )
        active[rid] = (now + op["duration_sec"], op)
    return runtime, decisions


def local_view(view, actor):
    """Project dispatch opportunities for a single spacecraft, without other queues."""
    return {
        "time_sec": view["time_sec"],
        "actor": actor,
        **{
            k: copy.deepcopy(view[k]) for k in ("archive", "archive_state") if k in view
        },
        "options": [copy.deepcopy(o) for o in view["options"] if o["actor"] == actor],
    }


def distributed_policy(policies):
    """Each idle actor proposes one action. Dispatch one winner, then refresh bids."""
    policies = dict(policies)

    def choose(view):
        proposals = []
        for actor in sorted({op["actor"] for op in view["options"]}):
            if actor not in policies:
                raise ValueError(f"missing local policy for {actor}")
            selected = policies[actor](local_view(view, actor))
            proposal = next(
                (
                    op
                    for op in view["options"]
                    if op["actor"] == actor and op["id"] == selected
                ),
                None,
            )
            if proposal is None:
                raise ValueError("unavailable local action")
            proposals.append(proposal)
        return min(
            proposals, key=lambda op: (-op["priority"], op["deadline_sec"], op["id"])
        )["id"]

    return choose
