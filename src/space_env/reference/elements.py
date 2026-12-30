"""Instantaneous elliptic osculating elements for Earth-centred SI states.

No angular singularities at circular/equatorial orbits: plane uses a unit normal.
These two-body elements diagnose a perturbed state, not its future extrema.
"""

import math

import numpy as np

from space_env.core.constants import MU_EARTH


def elliptic_elements(state):
    value = np.asarray(state, dtype=float)
    if value.shape != (6,) or not np.all(np.isfinite(value)):
        raise ValueError("finite six-component GCRS SI state required")
    r, v = value[:3], value[3:]
    radius = float(np.linalg.norm(r))
    h = np.cross(r, v)
    momentum = float(np.linalg.norm(h))
    if radius <= 0 or momentum <= 1e-9:
        raise ValueError("nonzero radius and nonradial orbital state required")
    energy = float(np.dot(v, v)) / 2 - MU_EARTH / radius
    if energy >= 0:
        raise ValueError("only bound elliptic states supported")
    eccentricity_vector = np.cross(v, h) / MU_EARTH - r / radius
    eccentricity = float(np.linalg.norm(eccentricity_vector))
    if eccentricity >= 1:
        raise ValueError("only bound elliptic states supported")
    a = -MU_EARTH / (2 * energy)
    normal = h / momentum
    return {
        "semimajor_axis_m": a,
        "eccentricity": eccentricity,
        "eccentricity_vector_gcrs": eccentricity_vector.tolist(),
        "perigee_radius_m": a * (1 - eccentricity),
        "apogee_radius_m": a * (1 + eccentricity),
        "inclination_deg": math.degrees(math.acos(float(np.clip(normal[2], -1, 1)))),
        "normal_gcrs": normal.tolist(),
        "specific_energy_j_kg": energy,
    }
