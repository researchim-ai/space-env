"""Outward-rounded Bernstein bounds on stored piecewise cubic position.

Encloses the represented polynomial, not the ODE solution or real spacecraft.
No scan-grid or simple-root assumptions; ambiguous/budget cases stay unresolved.
"""

import math
from itertools import pairwise

import numpy as np
from pydantic import Field

from space_env.runtime.schema import StrictModel


class RadialEnvelopeSettings(StrictModel):
    tolerance_m: float = Field(default=0.001, ge=1e-5, le=1.0, strict=True)
    max_pieces: int = Field(default=4096, ge=1, le=16384, strict=True)
    max_subdivisions: int = Field(default=32768, ge=0, le=131072, strict=True)
    max_depth: int = Field(default=24, ge=0, le=40, strict=True)


class EnvelopeError(ValueError):
    pass


def _out(lo, hi):
    if not math.isfinite(lo) or not math.isfinite(hi):
        raise EnvelopeError("nonfinite interval arithmetic")
    result = (math.nextafter(lo, -math.inf), math.nextafter(hi, math.inf))
    if not all(math.isfinite(x) for x in result):
        raise EnvelopeError("interval arithmetic overflow")
    return result


def _add(a, b):
    return _out(a[0] + b[0], a[1] + b[1])


def _mul(a, b):
    values = [a[0] * b[0], a[0] * b[1], a[1] * b[0], a[1] * b[1]]
    return _out(min(values), max(values))


def _ratio(n, d):
    return _out(n / d, n / d)


def _sum(values):
    value = (0.0, 0.0)
    for term in values:
        value = _add(value, term)
    return value


def _powers(value):
    return [(1.0, 1.0), value, _mul(value, value), _mul(_mul(value, value), value)]


def _position_bernstein(piece):
    coefficients = np.asarray(piece["coefficients_m"], dtype=float)
    left, right, origin = (piece[k] for k in ("start_sec", "end_sec", "origin_sec"))
    error = piece.get("time_roundoff_sec", 0.0)
    if (
        coefficients.shape != (4, 3)
        or not np.isfinite(coefficients).all()
        or not all(math.isfinite(t) for t in (left, right, origin, error))
        or not right > left
        or error < 0
    ):
        raise EnvelopeError("invalid cubic position piece")
    z0 = _add(_out(left - origin, left - origin), (-error, error))
    h = _out(right - left, right - left)
    zpow, hpow = _powers(z0), _powers(h)
    # Shift/scale the ascending power basis to u in [0,1], then cubic Bernstein.
    powers = []
    for k in range(4):
        powers.append(
            [
                _mul(
                    hpow[k],
                    _sum(
                        _mul(
                            _mul(
                                (coefficients[j, axis], coefficients[j, axis]),
                                (float(math.comb(j, k)),) * 2,
                            ),
                            zpow[j - k],
                        )
                        for j in range(k, 4)
                    ),
                )
                for axis in range(3)
            ]
        )
    control = []
    for i in range(4):
        control.append(
            [
                _sum(
                    _mul(powers[k][axis], _ratio(math.comb(i, k), math.comb(3, k)))
                    for k in range(i + 1)
                )
                for axis in range(3)
            ]
        )
    return control


def _squared_norm_bernstein(control):
    return [
        _sum(
            _mul(
                _mul(control[i][axis], control[j][axis]),
                _ratio(math.comb(3, i) * math.comb(3, j), math.comb(6, k)),
            )
            for axis in range(3)
            for i in range(4)
            for j in range(4)
            if i + j == k
        )
        for k in range(7)
    ]


def _squared_radius_bernstein(piece):
    return _squared_norm_bernstein(_position_bernstein(piece))


def _split(coefficients):
    layer = list(coefficients)
    left = [layer[0]]
    right = [layer[-1]]
    while len(layer) > 1:
        layer = [_mul(_add(a, b), (0.5, 0.5)) for a, b in pairwise(layer)]
        left.append(layer[0])
        right.append(layer[-1])
    return left, list(reversed(right))


def _sqrt(interval):
    if interval[1] < 0:
        raise EnvelopeError("negative squared-radius upper bound")
    lo = math.sqrt(max(0.0, interval[0]))
    hi = math.sqrt(max(0.0, interval[1]))
    return max(0.0, math.nextafter(lo, -math.inf)), math.nextafter(hi, math.inf)


def _norm_envelope(
    provider,
    start_sec,
    end_sec,
    settings=None,
    *,
    coefficient_builder=_squared_radius_bernstein,
):
    settings = RadialEnvelopeSettings.model_validate(
        {} if settings is None else settings
    )
    if (
        any(isinstance(t, bool) or not math.isfinite(t) for t in (start_sec, end_sec))
        or not 0 <= start_sec < end_sec
    ):
        raise ValueError("positive finite radial-envelope coverage required")
    result = {
        "method": "outward-rounded Bernstein squared-radius/1",
        "coverage_sec": [float(start_sec), float(end_sec)],
        "pieces": 0,
        "subdivisions": 0,
        "resolved": True,
        "bounds_available": False,
        "scope": "stored cubic-position interpolant only; no ODE/interpolation/physical error bound",
    }
    minimum_lo = math.inf
    minimum_hi = math.inf
    maximum_lo = -math.inf
    maximum_hi = -math.inf
    min_witness = max_witness = start_sec
    cursor = start_sec
    previous_error = 0.0
    try:
        method = getattr(provider, "position_polynomial_pieces", None)
        if not callable(method):
            raise EnvelopeError("provider has no cubic audit surface")
        for piece in method(start_sec, end_sec):
            result["pieces"] += 1
            if result["pieces"] > settings.max_pieces:
                raise EnvelopeError("piece budget exhausted before complete coverage")
            left, right = piece["start_sec"], piece["end_sec"]
            time_error = piece.get("time_roundoff_sec", 0.0)
            if (
                not math.isfinite(time_error)
                or time_error < 0
                or abs(left - cursor) > previous_error + time_error
                or left < start_sec - time_error
                or right > end_sec + time_error
            ):
                raise EnvelopeError(
                    "piece coverage gap/overlap or out-of-range interval"
                )
            cursor = right
            previous_error = time_error
            stack = [(coefficient_builder(piece), left, right, 0)]
            while stack:
                coeffs, left, right, depth = stack.pop()
                split_left, split_right = _split(coeffs)
                midpoint = (left + right) / 2
                witnesses = [
                    (_sqrt(coeffs[0]), left),
                    (_sqrt(split_left[-1]), midpoint),
                    (_sqrt(coeffs[-1]), right),
                ]
                low, high = _sqrt(
                    (min(c[0] for c in coeffs), max(c[1] for c in coeffs))
                )
                min_sample, tmin = min(witnesses, key=lambda x: x[0][1])
                max_sample, tmax = max(witnesses, key=lambda x: x[0][0])
                tight = (
                    min_sample[1] - low <= settings.tolerance_m
                    and high - max_sample[0] <= settings.tolerance_m
                )
                if (
                    not tight
                    and depth < settings.max_depth
                    and result["subdivisions"] < settings.max_subdivisions
                    and left < midpoint < right
                ):
                    result["subdivisions"] += 1
                    stack.append((split_right, midpoint, right, depth + 1))
                    stack.append((split_left, left, midpoint, depth + 1))
                    continue
                result["resolved"] &= tight
                minimum_lo = min(minimum_lo, low)
                maximum_hi = max(maximum_hi, high)
                if min_sample[1] < minimum_hi:
                    minimum_hi = min_sample[1]
                    min_witness = tmin
                if max_sample[0] > maximum_lo:
                    maximum_lo = max_sample[0]
                    max_witness = tmax
        if not result["pieces"] or abs(cursor - end_sec) > previous_error:
            raise EnvelopeError("incomplete polynomial coverage")
    except (ValueError, TypeError, KeyError, OverflowError, FloatingPointError) as exc:
        return {
            **result,
            "resolved": False,
            "bounds_available": False,
            "reason": str(exc),
        }
    return {
        **result,
        "bounds_available": True,
        "min_radius_lower_m": minimum_lo,
        "min_radius_upper_m": minimum_hi,
        "max_radius_lower_m": maximum_lo,
        "max_radius_upper_m": maximum_hi,
        "min_witness_sec": float(min_witness),
        "max_witness_sec": float(max_witness),
    }


def radial_envelope(provider, start_sec, end_sec, settings=None):
    """Enclose the radius of the stored position interpolant on a closed interval."""
    return _norm_envelope(provider, start_sec, end_sec, settings)


def classify_radial_envelope(result, min_radius_m, max_radius_m):
    if (
        not all(math.isfinite(x) for x in (min_radius_m, max_radius_m))
        or not 0 < min_radius_m < max_radius_m
    ):
        raise ValueError("ordered positive radial corridor required")
    if not result["bounds_available"]:
        return "unresolved"
    if (
        result["min_radius_upper_m"] < min_radius_m
        or result["max_radius_lower_m"] > max_radius_m
    ):
        return "violation"
    if (
        result["min_radius_lower_m"] >= min_radius_m
        and result["max_radius_upper_m"] <= max_radius_m
    ):
        return "enclosed_safe"
    return "unresolved"
