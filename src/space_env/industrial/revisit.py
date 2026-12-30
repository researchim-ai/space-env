"""Public bounded monitoring windows; freshness is enforced at native release."""

from pydantic import Field, model_validator

from space_env.runtime.schema import FiniteScalar, StrictModel


class VisitWindow(StrictModel):
    id: str = Field(min_length=1, max_length=128)
    release_sec: FiniteScalar = Field(ge=0)
    deadline_sec: FiniteScalar = Field(gt=0, le=259200)
    max_age_sec: FiniteScalar | None = Field(default=None, gt=0, le=259200)

    @model_validator(mode="after")
    def ordered(self):
        if not self.id.strip() or self.release_sec >= self.deadline_sec:
            raise ValueError("nonblank visit ID and ordered interval required")
        return self

    @property
    def capture_not_before_sec(self):
        return (
            max(self.release_sec, self.deadline_sec - self.max_age_sec)
            if self.max_age_sec is not None
            else self.release_sec
        )


class RevisitPlan(StrictModel):
    windows: tuple[VisitWindow, ...] = Field(min_length=2, max_length=8)
    max_uses_per_candidate: int = Field(default=2, ge=1, le=8, strict=True)
    min_capture_gap_sec: FiniteScalar = Field(default=0.0, ge=0, le=259200)
    idle_step_sec: FiniteScalar = Field(default=60.0, ge=0.1, le=3600)

    @model_validator(mode="after")
    def schedule(self):
        if len({w.id for w in self.windows}) != len(self.windows) or any(
            a.deadline_sec > b.release_sec
            for a, b in zip(self.windows, self.windows[1:])
        ):
            raise ValueError(
                "unique ordered nonoverlapping monitoring windows required"
            )
        return self


def candidate_ready(candidate_id, patches, coverage, requests, plan, now):
    """Conservative end-of-capture to next-release spacing, using public evidence."""
    previous = [p for p in patches if p["candidate_id"] == candidate_id]
    if len(previous) >= plan.max_uses_per_candidate:
        return False, None
    ready = now
    for patch in previous:
        sources = (
            coverage["requests"]
            .get(patch["request_id"], {})
            .get("acquired", {})
            .get("sources", {})
        )
        source = sources.get(patch["raw_id"])
        if source is not None:
            ready = max(ready, source["end_sec"] + plan.min_capture_gap_sec)
        elif requests.get(patch["request_id"], {}).get("status") not in {
            "completed",
            "failed",
            "cancelled",
            "expired",
        }:
            return False, None
    return now >= ready, ready
