"""Bounded nominal geometric forecasts; never execution or service guarantees."""

import copy
import math

from pydantic import Field, model_validator

from space_env.reference.acquisition import acquisition_windows
from space_env.reference.geometry_events import (
    SearchSettings,
    positive_windows,
    provider_boundaries,
)
from space_env.runtime.schema import StrictModel
from space_env.simulation.snapshot import digest


class CalendarSettings(StrictModel):
    search: SearchSettings = Field(
        default_factory=lambda: SearchSettings(scan_sec=30.0)
    )
    max_pairs: int = Field(default=256, ge=1, le=512, strict=True)
    max_total_evaluations: int = Field(default=200000, ge=2, le=2000000, strict=True)

    @model_validator(mode="after")
    def budget(self):
        if self.search.max_evaluations > self.max_total_evaluations:
            raise ValueError("pair budget exceeds total calendar budget")
        return self


def build_calendar(
    providers, targets, sensors, stations, *, start_sec, end_sec, settings=None
):
    """SDK preflight forecast on supplied nominal trajectories, no native advance.

    Inputs are trusted declared geometry. Never feed a hidden future execution
    trajectory to this function and expose its output as an agent forecast.
    """
    settings = CalendarSettings.model_validate({} if settings is None else settings)
    if (
        any(
            isinstance(t, bool)
            or not isinstance(t, (float, int))
            or not math.isfinite(t)
            for t in (start_sec, end_sec)
        )
        or not 0 <= start_sec < end_sec <= 259200
    ):
        raise ValueError("ordered finite calendar coverage required")
    if not providers or set(providers) != set(sensors):
        raise ValueError("one declared sensor per calendar actor required")
    if len({t.id for t in targets}) != len(targets) or len(
        {s.name for s in stations}
    ) != len(stations):
        raise ValueError("unique target and station IDs required")
    pairs = len(providers) * (len(targets) + len(stations))
    if not pairs or pairs > settings.max_pairs:
        raise ValueError("calendar pair budget exceeded or empty")
    if any(end_sec > p.duration_sec for p in providers.values()):
        raise ValueError("calendar outside supplied trajectory coverage")
    minimum = math.ceil((end_sec - start_sec) / settings.search.scan_sec) + 1
    if minimum * pairs > settings.max_total_evaluations:
        raise ValueError("calendar grid exceeds total budget")
    rows, used = [], 0
    for actor, provider in sorted(providers.items()):
        for kind, entities in (
            ("acquisition", sorted(targets, key=lambda t: t.id)),
            ("ground", sorted(stations, key=lambda s: s.name)),
        ):
            for entity in entities:
                remaining = settings.max_total_evaluations - used
                if remaining < 2:
                    raise ValueError("calendar total evaluation budget exhausted")
                search = settings.search.model_copy(
                    update={
                        "max_evaluations": min(
                            remaining, settings.search.max_evaluations
                        )
                    }
                )
                if kind == "acquisition":
                    forecast = acquisition_windows(
                        provider,
                        entity,
                        sensors[actor],
                        start_sec=start_sec,
                        end_sec=end_sec,
                        settings=search,
                    )
                    details = forecast["search_details"]
                    windows = [
                        {
                            "start_sec": w["usable_start_sec"],
                            "end_sec": w["usable_end_sec"],
                        }
                        for w in forecast["opportunities"]
                    ]
                    name = entity.id
                else:
                    details = positive_windows(
                        lambda t, provider=provider, entity=entity: (
                            provider.look(entity, t)["elevation_deg"]
                            - entity.min_elevation_deg
                        ),
                        start_sec,
                        end_sec,
                        settings=search,
                        boundaries=provider_boundaries(provider),
                    )
                    windows = []
                    for w in details["windows"]:
                        left = w["start_sec"] + (
                            0 if w["clipped_start"] else search.root_tolerance_sec
                        )
                        right = w["end_sec"] - (
                            0 if w["clipped_end"] else search.root_tolerance_sec
                        )
                        if left < right:
                            windows.append({"start_sec": left, "end_sec": right})
                    name = entity.name
                evaluations = details["evaluations"] if details is not None else 0
                used += evaluations
                rows.append(
                    {
                        "actor": actor,
                        "kind": kind,
                        "entity_id": name,
                        "windows": windows,
                        "evaluations": evaluations,
                    }
                )
    body = {
        "schema": "space-env.access-calendar/1",
        "coverage_sec": [float(start_sec), float(end_sec)],
        "trajectories": {a: p.sha256 for a, p in sorted(providers.items())},
        "geometry_sha256": digest({
            "targets": [t.model_dump(mode="json") for t in sorted(targets, key=lambda t: t.id)],
            "sensors": {a: s.model_dump(mode="json") for a, s in sorted(sensors.items())},
            "stations": [s.model_dump(mode="json") for s in sorted(stations, key=lambda s: s.name)],
        }),
        "settings": settings.model_dump(mode="json"),
        "evaluations": used,
        "rows": rows,
        "scope": "Declared nominal point-target/ground geometry forecast, sampled brackets with guarded roots. Narrow windows may be missed. No future faults, slew, tracking, quality, resources, reservations, RF rate or delivery guarantee.",
    }
    return body | {"sha256": digest(body)}


def current_calendar(calendar, now, target_ids, station_ids):
    """Detach remaining declared forecasts for currently released geography."""
    rows = []
    for row in calendar["rows"]:
        allowed = target_ids if row["kind"] == "acquisition" else station_ids
        if row["entity_id"] in allowed:
            rows.append(
                {
                    **copy.deepcopy(row),
                    "windows": [
                        copy.deepcopy(w) for w in row["windows"] if w["end_sec"] > now
                    ],
                }
            )
    return {
        "schema": calendar["schema"],
        "calendar_sha256": calendar["sha256"],
        "coverage_sec": list(calendar["coverage_sec"]),
        "as_of_sec": float(now),
        "scope": calendar["scope"],
        "rows": rows,
    }


def next_calendar_boundary(view, now):
    return min(
        (
            w[k]
            for r in view["rows"]
            for w in r["windows"]
            for k in ("start_sec", "end_sec")
            if w[k] > now
        ),
        default=None,
    )
