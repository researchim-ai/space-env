import json

import numpy as np
import pytest

from examples.modeling.catalog_drift import drift
from examples.modeling.catalog_study import workload
from space_env.scaling.catalog_fleet import snapshot, state
from space_env.scaling.fleet_eo import Campaign, build_scene
from space_env.scaling.ground_archive import archive_policy
from space_env.scaling.multiday_eo import run_campaign, verify_campaign


@pytest.mark.parametrize(
    ("key", "norad"),
    [("sentinel-2a", 40697), ("sentinel-2b", 42063), ("landsat-9", 49260)],
)
def test_anchor_and_synthetic_formation(key, norad):
    config = Campaign.model_validate(workload(key))
    sat, epoch, source = snapshot(key)
    assert source["norad_id"] == norad
    spec = build_scene(config)["definition"]
    assert spec["eop"]["allow_predictions"]
    r, v = state(sat, epoch, 0)
    for name, orbit in spec["orbits"].items():
        initial = orbit["initial"]
        assert initial["epoch_utc"] == source["epoch_utc"]
        assert initial["frame"] == "GCRS"
        np.testing.assert_allclose(
            np.cross(initial["r_m"], initial["v_m_s"]), np.cross(r, v), rtol=1e-12
        )
        if name == "a":
            np.testing.assert_array_equal(initial["r_m"], r)
            np.testing.assert_array_equal(initial["v_m_s"], v)
        else:
            assert np.linalg.norm(np.array(initial["r_m"]) - r) > 1000
    arc = drift(key, 600)
    assert arc["checkpoints"][0]["distance_m"] == 0 and arc["samples"] == 2


def test_catalog_is_bounded_and_explicit():
    cfg = workload("landsat-9", extended=True)
    assert len(cfg["orders"]) == 12 and cfg["horizon_sec"] == 172800
    cfg["fleet"]["allow_predicted_eop"] = False
    with pytest.raises(ValueError, match="allow_predicted_eop"):
        build_scene(Campaign.model_validate(cfg))
    with pytest.raises(ValueError, match="unknown catalog"):
        snapshot("../other")


def test_catalog_replay(tmp_path):
    cfg = workload("sentinel-2a")
    out = tmp_path / "test"
    result = run_campaign(cfg, out, choose=archive_policy)
    assert result == verify_campaign(out)
    assert result["orbit_source"]["norad_id"] == 40697
    assert result["completed"] == 2
    assert result["archive"]["on_time"] <= result["completed"]
    checkpoint = json.loads((out / "checkpoint.json").read_text())
    assert checkpoint["original_scenario"]["definition"]["operations"]["outages"] == []
