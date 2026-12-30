"""Independent fixed-step RK4 checks of nonlinear public forecast means."""

import numpy as np
import pytest

from space_env.industrial.joint_campaign import JointCampaignSession
from space_env.navigation.joint_feedback import joint_feedback_mission
from space_env.navigation.joint_guidance import forecast_pulse
from space_env.validation.rtn_reference import integrate_rtn


@pytest.mark.parametrize(
    "identity,axis",
    [("R+", (1.0, 0.0, 0.0)), ("T+", (0.0, 1.0, 0.0)), ("N+", (0.0, 0.0, 1.0))],
)
def test_public_forecast_mean_against_independent_rk4(identity, axis):
    view = JointCampaignSession(joint_feedback_mission()["configuration"]).observe()
    action = next(a for a in view["control"]["catalogue"] if a["id"] == identity)
    predicted = forecast_pulse(view, action, sample_sec=3.0)[-1]
    reference = integrate_rtn(
        view["joint_navigation"]["joint"]["state_si"][:6],
        mass_kg=view["joint_navigation"]["nominal_mass_kg"]["a"],
        thrust_n=2.0,
        isp_s=300.0,
        duration_sec=2.0,
        horizon_sec=20.0,
        direction_rtn=axis,
        step_sec=0.125,
    )
    np.testing.assert_allclose(
        predicted.state_si[:6], reference["state_si"], atol=2e-7, rtol=1e-12
    )
