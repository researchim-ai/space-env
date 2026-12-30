"""Shared FIFO ground backhaul and one serial product assembly worker."""

from pydantic import Field

from space_env.runtime.schema import StrictModel


class Archive(StrictModel):
    rate_bps: int = Field(strict=True, gt=0, le=10**12)
    latency_sec: float = Field(default=0, ge=0, le=86400)
    assembly_sec: float = Field(default=0, ge=0, le=86400)


def archive_report(orders, receipts, cfg):
    """Forward every received fragment, including superseded and partial captures."""
    link_free = 0.0
    arrived = {}
    queue = []
    for slip in sorted(
        receipts, key=lambda r: (r["end_sec"], r["station"], r["product_id"])
    ):
        pid = slip["product_id"]
        start = max(link_free, slip["end_sec"])
        link_free = start + slip["bits"] / cfg.archive.rate_bps
        arrived[pid] = link_free + cfg.archive.latency_sec
        queue.append(
            {
                "product_id": pid,
                "station": slip["station"],
                "bits": slip["bits"],
                "queued_sec": slip["end_sec"],
                "start_sec": start,
                "arrival_sec": arrived[pid],
            }
        )
    deadlines = {o.id: o.deadline_sec for o in cfg.orders}
    jobs = []
    for order in orders:
        if order["status"] == "completed":
            rid = order.get("request_ids", [order["id"]])[-1]
            jobs.append(
                (max(order["delivered_sec"], arrived["final-" + rid]), order["id"])
            )
    worker_free = 0.0
    products = {}
    for ready, key in sorted(jobs):
        start = max(ready, worker_free)
        worker_free = start + cfg.archive.assembly_sec
        products[key] = {
            "start_sec": start,
            "available_sec": worker_free,
            "on_time": worker_free <= deadlines[key.split(".", 1)[0]],
        }
    return {
        "fragments": queue,
        "products": products,
        "on_time": sum(p["on_time"] for p in products.values()),
    }


def archive_observation(now, receipts, requests, cfg):
    """Replay only the received prefix. Future arrivals and unreleased orders are hidden."""
    prefix = [r for r in receipts if r["end_sec"] <= now]
    confirmed = [
        {"id": key, "status": "completed", "delivered_sec": state["delivered_sec"]}
        for key, state in requests.items()
        if state["status"] == "completed" and state["delivered_sec"] <= now
    ]
    # A replacement has its own native ID but inherits the logical deadline.
    report = archive_report(confirmed, prefix, cfg)
    free = max(
        (
            r["start_sec"] + r["bits"] / cfg.archive.rate_bps
            for r in report["fragments"]
        ),
        default=now,
    )
    products = report["products"].values()
    return {
        "link_busy_sec": max(0.0, free - now),
        "pending_bits": max(0.0, free - now) * cfg.archive.rate_bps,
        "assembly_free_sec": max([now, *(p["available_sec"] for p in products)]),
        "ready_count": sum(p["available_sec"] <= now for p in products),
        "pending_count": sum(p["available_sec"] > now for p in products),
    }


def annotate_downlinks(view, remaining):
    """Optimistic completion estimate for each mutually exclusive next downlink."""
    cfg = view["archive"]
    status = view["archive_state"]
    now = view["time_sec"]
    for op in view["options"]:
        if op["kind"] != "downlink":
            continue
        pid = "final-" + op.get("request_id", op["order_id"])
        bits = remaining[pid]
        arrival = (
            now + status["link_busy_sec"] + bits / cfg["rate_bps"] + cfg["latency_sec"]
        )
        finish = max(arrival, status["assembly_free_sec"]) + cfg["assembly_sec"]
        op.update(
            remaining_bits=bits,
            archive_estimate_sec=finish,
            archive_slack_sec=op["deadline_sec"] - finish,
        )


def archive_policy(view):
    """Prefer feasible downlinks by urgency. Use priority for other operations."""

    def rank(op):
        slack = op.get("archive_slack_sec")
        if slack is None:
            return (1, -op["priority"], op["deadline_sec"], op["id"])
        return (0 if slack >= 0 else 2, slack, -op["priority"], op["id"])

    return min(view["options"], key=rank)["id"]
