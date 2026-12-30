"""Terminal-only sampled orbit/fuel scoring and public nominal command accounting."""

import math

import numpy as np
from pydantic import Field, model_serializer, model_validator

from space_env.reference.radial_envelope import (
    RadialEnvelopeSettings,
    classify_radial_envelope,
    radial_envelope,
)
from space_env.reference.relative_envelope import (
    RelativeEnvelopeSettings,
    classify_minimum_separation,
    relative_distance_envelope,
)
from space_env.runtime.schema import StrictModel


class KeepoutPair(StrictModel):
    actors: tuple[str, str]
    min_distance_m: float = Field(gt=0, le=1e9, strict=True)
    envelope: RelativeEnvelopeSettings = Field(default_factory=RelativeEnvelopeSettings)

    @model_validator(mode="after")
    def distinct_actors(self):
        if self.actors[0] == self.actors[1] or any(
            not a.strip() or len(a) > 128 for a in self.actors
        ):
            raise ValueError("keepout pair requires two distinct nonblank actors")
        return self


class SampledOrbitConstraints(StrictModel):
    actor: str = Field(min_length=1, max_length=128)
    min_radius_m: float = Field(gt=6.4e6, le=1e9, strict=True)
    max_radius_m: float = Field(gt=6.4e6, le=1e9, strict=True)
    max_propellant_used_kg: float = Field(gt=0, le=1e4, strict=True)
    max_commanded_impulse_ns: float = Field(gt=0, le=1e8, strict=True)
    sample_sec: float = Field(default=1.0, ge=0.1, le=60, strict=True)
    violation_penalty: float = Field(default=1.0, ge=0, le=100, strict=True)
    radial_envelope: RadialEnvelopeSettings | None = None
    keepout_pairs: tuple[KeepoutPair, ...] = Field(default=(), max_length=28)

    @model_serializer(mode="wrap")
    def omit_absent_envelope(self, handler):
        value = handler(self)
        if self.radial_envelope is None:
            value.pop("radial_envelope", None)
        if not self.keepout_pairs:
            value.pop("keepout_pairs", None)
        return value

    @model_validator(mode="after")
    def ordered(self):
        if self.min_radius_m >= self.max_radius_m:
            raise ValueError("orbit radius corridor must have positive width")
        keys = [tuple(sorted(p.actors)) for p in self.keepout_pairs]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate unordered keepout pair")
        return self


def commanded_burn_accounting(runtime, actor):
    """Known full-command reservations, never actual thrust/mass or hidden faults.

    Accepted commands reserve their full requested impulse. Cancellation does
    not refund a reservation; this deliberately avoids inferred firing times.
    """
    commands = [
        r["command"]
        for r in runtime.command_status()
        if r["command"]["actor_id"] == actor
        and r["command"]["kind"] == "finite_burn"
        and r["status"] != "rejected"
    ]
    impulse = math.fsum(c["burn"]["thrust_n"] * c["duration_sec"] for c in commands)
    return {
        "actor": actor,
        "commanded_impulse_ns": impulse,
        "accepted_burn_count": len(commands),
        "scope": "full requested impulse reservations; cancellation gives no refund; not actual delivered impulse or fuel",
    }


def evaluate_orbit_constraints(runtime, spec):
    """Trusted sampled history and actual mass. Caller must enforce terminal use."""
    provider = runtime._backend.mission.ephemerides[spec.actor]
    now = runtime.time_sec
    count = math.ceil(now / spec.sample_sec)
    if count > 4096:
        raise ValueError("sampled orbit constraints exceed 4097-point budget")
    times = np.minimum(np.arange(count + 1) * spec.sample_sec, now)
    radii = np.array([np.linalg.norm(provider.state(float(t))[:3]) for t in times])
    lower = int(np.argmin(radii))
    upper = int(np.argmax(radii))
    used = provider.model.mass_kg - provider.mass(now)
    commands = commanded_burn_accounting(runtime, spec.actor)
    failures = []
    enclosure = None
    if spec.radial_envelope is not None:
        enclosure = radial_envelope(provider, 0.0, now, spec.radial_envelope)
        classification = classify_radial_envelope(
            enclosure, spec.min_radius_m, spec.max_radius_m
        )
        enclosure["classification"] = classification
        if classification == "unresolved":
            failures.append("radial_envelope_unresolved:" + spec.actor)
        elif classification == "violation":
            if enclosure["min_radius_upper_m"] < spec.min_radius_m:
                failures.append("envelope_radius_low:" + spec.actor)
            if enclosure["max_radius_lower_m"] > spec.max_radius_m:
                failures.append("envelope_radius_high:" + spec.actor)
    else:
        if radii[lower] < spec.min_radius_m - 1e-6:
            failures.append("sampled_radius_low:" + spec.actor)
        if radii[upper] > spec.max_radius_m + 1e-6:
            failures.append("sampled_radius_high:" + spec.actor)
    if used > spec.max_propellant_used_kg + 1e-10:
        failures.append("propellant_budget:" + spec.actor)
    if commands["commanded_impulse_ns"] > spec.max_commanded_impulse_ns + 1e-9:
        failures.append("command_impulse_budget:" + spec.actor)
    keepouts = []
    for pair in spec.keepout_pairs:
        ephemerides = runtime._backend.mission.ephemerides
        distances = [
            float(
                np.linalg.norm(
                    ephemerides[pair.actors[0]].state(float(t))[:3]
                    - ephemerides[pair.actors[1]].state(float(t))[:3]
                )
            )
            for t in times
        ]
        closest_sample = int(np.argmin(distances))
        result = relative_distance_envelope(
            ephemerides[pair.actors[0]],
            ephemerides[pair.actors[1]],
            0.0,
            now,
            pair.envelope,
        )
        classification = classify_minimum_separation(result, pair.min_distance_m)
        identifier = ":".join(sorted(pair.actors))
        if classification != "enclosed_safe":
            failures.append(
                (
                    "relative_keepout:"
                    if classification == "violation"
                    else "relative_keepout_unresolved:"
                )
                + identifier
            )
        keepouts.append(
            {
                "actors": list(pair.actors),
                "required_distance_m": pair.min_distance_m,
                "classification": classification,
                "envelope": result,
                "sampled_min_distance_m": distances[closest_sample],
                "sampled_min_at_sec": float(times[closest_sample]),
                "sampled_points": len(times),
            }
        )
    return {
        "actor": spec.actor,
        "satisfied": not failures,
        "failures": failures,
        "penalty": spec.violation_penalty * len(failures),
        "samples": len(times),
        "sample_sec": spec.sample_sec,
        "min_radius_m": float(radii[lower]),
        "min_radius_at_sec": float(times[lower]),
        "max_radius_m": float(radii[upper]),
        "max_radius_at_sec": float(times[upper]),
        "propellant_used_kg": used,
        "commanded_impulse_ns": commands["commanded_impulse_ns"],
        **({"radial_envelope": enclosure} if enclosure is not None else {}),
        **({"keepout_pairs": keepouts} if keepouts else {}),
        "scope": "trainer-only cubic/relative-interpolant bounds and endpoint fuel; no physical trajectory error bound"
        if enclosure is not None or keepouts
        else "trainer-only fixed-grid radius and actual endpoint fuel; no continuous-time safety certificate",
    }
