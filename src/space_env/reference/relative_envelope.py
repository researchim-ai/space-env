"""Common-clock relative-position enclosures across independently knotted arcs.

Outward interval subtraction occurs after both GCRS cubics are restricted to
the same time interval. This is point-separation geometry, not collision risk.
"""

import math

from space_env.reference.radial_envelope import (
    EnvelopeError,
    RadialEnvelopeSettings,
    _add,
    _norm_envelope,
    _position_bernstein,
    _squared_norm_bernstein,
)


class RelativeEnvelopeSettings(RadialEnvelopeSettings):
    """Same bounded subdivision settings as the radial norm enclosure."""


def _difference_coefficients(piece):
    left = _position_bernstein(piece["left"])
    right = _position_bernstein(piece["right"])
    relative = [
        [_add(left[i][j], (-right[i][j][1], -right[i][j][0])) for j in range(3)]
        for i in range(4)
    ]
    return _squared_norm_bernstein(relative)


def _validated_pieces(provider, start, end, budget):
    method = getattr(provider, "position_polynomial_pieces", None)
    if not callable(method):
        raise EnvelopeError("relative provider lacks cubic audit surface")
    cursor = start
    previous_error = 0.0
    count = 0
    for piece in method(start, end):
        count += 1
        if count > budget:
            raise EnvelopeError("relative input piece budget exhausted")
        left, right = piece["start_sec"], piece["end_sec"]
        error = piece.get("time_roundoff_sec", 0.0)
        if (
            not all(math.isfinite(x) for x in (left, right, error))
            or error < 0
            or right <= left
            or abs(left - cursor) > previous_error + error
            or left < start - error
            or right > end + error
        ):
            raise EnvelopeError("relative input coverage gap/overlap")
        cursor = right
        previous_error = error
        yield piece
    if not count or abs(cursor - end) > previous_error:
        raise EnvelopeError("relative input coverage incomplete")


class _AlignedPair:
    def __init__(self, left, right, budget):
        self.left, self.right, self.budget = left, right, budget

    def position_polynomial_pieces(self, start, end):
        epoch_left = getattr(self.left, "epoch", None)
        epoch_right = getattr(self.right, "epoch", None)
        if (
            epoch_left is None
            or epoch_right is None
            or not callable(getattr(epoch_left, "seconds_since", None))
        ):
            raise EnvelopeError("relative providers require explicit common epochs")
        try:
            offset = epoch_left.seconds_since(epoch_right)
        except (AttributeError, TypeError, ValueError) as exc:
            raise EnvelopeError("invalid relative provider epoch contract") from exc
        if not math.isfinite(offset) or offset != 0.0:
            raise EnvelopeError("relative providers have different clock origins")
        a = iter(_validated_pieces(self.left, start, end, self.budget))
        b = iter(_validated_pieces(self.right, start, end, self.budget))
        p = next(a, None)
        q = next(b, None)
        covered = False
        while p is not None and q is not None:
            lo = max(start, p["start_sec"], q["start_sec"])
            hi = min(end, p["end_sec"], q["end_sec"])
            if hi > lo:
                yield {
                    "start_sec": lo,
                    "end_sec": hi,
                    "time_roundoff_sec": p.get("time_roundoff_sec", 0.0)
                    + q.get("time_roundoff_sec", 0.0),
                    "left": {**p, "start_sec": lo, "end_sec": hi},
                    "right": {**q, "start_sec": lo, "end_sec": hi},
                }
                if hi == end:
                    covered = True
                    break
            end_p, end_q = p["end_sec"], q["end_sec"]
            if end_p <= end_q:
                p = next(a, None)
            if end_q <= end_p:
                q = next(b, None)
        # Consume the remaining validation only once; no unprocessed tail may
        # create a safe classification on a shorter overlap.
        for _ in a:
            pass
        for _ in b:
            pass
        if not covered:
            raise EnvelopeError("relative coverage has unmatched tail")


def relative_distance_envelope(left, right, start_sec, end_sec, settings=None):
    settings = RelativeEnvelopeSettings.model_validate(
        {} if settings is None else settings
    )
    result = _norm_envelope(
        _AlignedPair(left, right, settings.max_pieces),
        start_sec,
        end_sec,
        settings,
        coefficient_builder=_difference_coefficients,
    )
    renamed = {k.replace("radius", "distance"): v for k, v in result.items()}
    renamed["method"] = "outward-rounded aligned relative Bernstein norm/1"
    renamed["scope"] = (
        "stored same-clock relative cubic-position interpolant only; no ODE, covariance, collision probability or physical error bound"
    )
    return renamed


def classify_minimum_separation(result, min_distance_m):
    if (
        isinstance(min_distance_m, bool)
        or not math.isfinite(min_distance_m)
        or min_distance_m <= 0
    ):
        raise ValueError("positive finite keepout distance required")
    if not result["bounds_available"]:
        return "unresolved"
    if result["min_distance_upper_m"] < min_distance_m:
        return "violation"
    if result["min_distance_lower_m"] >= min_distance_m:
        return "enclosed_safe"
    return "unresolved"
