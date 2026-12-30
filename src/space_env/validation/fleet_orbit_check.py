"""Cross-check actual fleet ephemerides against Boinor J2 and LSODA."""

import numpy as np
from scipy.integrate import solve_ivp

from space_env.core.constants import MU_EARTH
from space_env.reference import EOPSeries, Epoch, FrameContext
from space_env.runtime import MissionRuntime
from space_env.scaling.fleet_eo import Campaign, build_scene
from space_env.validation.force_crosscheck import external_j2


def check(config):
    spec = build_scene(Campaign.model_validate(config))
    runtime = MissionRuntime(spec)
    context = FrameContext(
        EOPSeries.packaged(
            allow_predictions=spec["definition"]["eop"]["allow_predictions"]
        )
    )
    duration = runtime.horizon_sec
    times = np.unique(np.r_[np.arange(0, duration, 30.0), duration])
    rows = {}
    for actor, orbit in spec["definition"]["orbits"].items():
        initial = orbit["initial"]
        if initial["frame"] != "GCRS" or orbit["forces"] != {"j2": True}:
            raise ValueError("requires pure J2 fleet profile")
        epoch = Epoch.utc(initial["epoch_utc"])

        def rhs(t, state, epoch=epoch):
            r = state[:3]
            acc = -MU_EARTH * r / np.linalg.norm(r) ** 3 + external_j2(
                state, epoch.shifted(float(t)), context
            )
            return np.concatenate((state[3:], acc))

        ref = solve_ivp(
            rhs,
            (0.0, duration),
            initial["r_m"] + initial["v_m_s"],
            method="LSODA",
            t_eval=times,
            rtol=1e-12,
            atol=[1e-5] * 3 + [1e-8] * 3,
            max_step=30.0,
        )
        if not ref.success:
            raise RuntimeError(ref.message)
        eph = runtime._backend.mission.ephemerides[actor]
        diff = np.array([eph.state(float(t)) for t in times]) - ref.y.T
        rows[actor] = {
            "position_m": float(np.linalg.norm(diff[:, :3], axis=1).max()),
            "velocity_m_s": float(np.linalg.norm(diff[:, 3:], axis=1).max()),
        }
    return {
        "duration_sec": duration,
        "samples_per_actor": len(times),
        "max_errors": rows,
        "passed": all(
            row["position_m"] <= 10 and row["velocity_m_s"] <= 0.01
            for row in rows.values()
        ),
        "scope": "Boinor J2 / LSODA, shared initial states, constants, EOP and frame rotation. No flight telemetry.",
    }


if __name__ == "__main__":
    from examples.modeling.archive_study import example
    from space_env.simulation.snapshot import canonical_json

    print(canonical_json(check({**example(), "horizon_sec": 6000})))
