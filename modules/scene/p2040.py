"""ITU-R P.2040 single-layer slab model and wall-thickness calibration (pure numpy).

Why calibration (measured on the user's machine, M05 validation 2026-12-01): Sionna RT applies
the slab model of a radio material (thickness d) at EVERY surface a ray crosses. BIM walls are
closed solids, so a ray crosses two faces and suffers exactly 2x the slab loss in dB
(concrete 0.20 m at 5 GHz: 49.4 dB instead of 24.7 dB). Halving d is not exact either
(+1.6 dB for concrete) because interface reflections are counted at both faces.

`calibrated_thickness` solves  2 * L(d_eff) = L(d)  at normal incidence and the scene frequency,
so that a ray through BOTH faces of a solid loses what ONE slab of thickness d loses.
Exact at normal incidence; the residual error at oblique incidence is reported by
`oblique_errors_db` (docs/limitations.md).
"""

from __future__ import annotations

import numpy as np

# ITU-R P.2040-3 Table 3, 1-100 GHz fits: eta' = a f^b, sigma = c f^d (f in GHz).
# Must equal Sionna RT's ITU_MATERIALS_PROPERTIES (checked in tests/integration/test_radio_simulation.py).
ITU_P2040_ABCD: dict[str, tuple[float, float, float, float]] = {
    "vacuum": (1.0, 0.0, 0.0, 0.0),
    "concrete": (5.24, 0.0, 0.0462, 0.7822),
    "brick": (3.91, 0.0, 0.0238, 0.16),
    "plasterboard": (2.73, 0.0, 0.0085, 0.9395),
    "wood": (1.99, 0.0, 0.0047, 1.0718),
    "glass": (6.31, 0.0, 0.0036, 1.3394),
    "ceiling_board": (1.48, 0.0, 0.0011, 1.0750),
    "chipboard": (2.58, 0.0, 0.0217, 0.7800),
    "plywood": (2.71, 0.0, 0.33, 0.0),
    "marble": (7.074, 0.0, 0.0055, 0.9262),
    "floorboard": (3.66, 0.0, 0.0044, 1.3515),
    "metal": (1.0, 0.0, 1.0e7, 0.0),
    "very_dry_ground": (3.0, 0.0, 0.00015, 2.52),
    "medium_dry_ground": (15.0, -0.1, 0.035, 1.63),
    "wet_ground": (30.0, -0.4, 0.15, 1.30),
}
C0 = 299_792_458.0
OPAQUE_DB = 200.0  # above this a slab is treated as opaque: calibration is meaningless


def permittivity(itu_type: str, frequency_hz: float) -> complex:
    """eta' - j eta'' with eta'' = 17.98 sigma / f[GHz]  (= sigma / (2 pi f eps0))."""
    a, b, c, d = ITU_P2040_ABCD[itu_type]
    f_ghz = frequency_hz / 1e9
    return a * f_ghz**b - 1j * 17.98 * (c * f_ghz**d) / f_ghz


def slab_transmission(itu_type: str, thickness_m: float, frequency_hz: float, theta_rad: float = 0.0,
                      polarization: str = "TE") -> complex:
    """Complex transmission coefficient of one slab, ITU-R P.2040 eqs. (37)-(38)."""
    eta = permittivity(itu_type, frequency_hz)
    cos_t, sin2 = np.cos(theta_rad), np.sin(theta_rad) ** 2
    root = np.sqrt(eta - sin2 + 0j)
    if polarization == "TE":
        r = (cos_t - root) / (cos_t + root)
    else:  # TM
        r = (eta * cos_t - root) / (eta * cos_t + root)
    q = 2 * np.pi * thickness_m * frequency_hz / C0 * root
    return complex((1 - r**2) * np.exp(-1j * q) / (1 - r**2 * np.exp(-2j * q)))


def slab_loss_db(itu_type: str, thickness_m: float, frequency_hz: float, theta_rad: float = 0.0,
                 polarization: str = "TE") -> float:
    t = abs(slab_transmission(itu_type, thickness_m, frequency_hz, theta_rad, polarization))
    return float("inf") if t == 0.0 else float(-20 * np.log10(t))


def calibrated_thickness(itu_type: str, thickness_m: float, frequency_hz: float) -> tuple[float, str]:
    """Return (d_eff, method). d_eff in (0, d] solves 2 L(d_eff) = L(d) at normal incidence.

    method: "calibrated" | "opaque_half" (L(d) > OPAQUE_DB: no transmission either way, d/2 kept)
    | "transparent" (L(d) ~ 0: keep d/2, nothing to calibrate).
    """
    target = slab_loss_db(itu_type, thickness_m, frequency_hz)
    if not np.isfinite(target) or target > OPAQUE_DB:
        return thickness_m / 2, "opaque_half"
    if target < 1e-9:
        return thickness_m / 2, "transparent"
    lo, hi = 0.0, thickness_m  # f(lo) = -target < 0, f(hi) = +target > 0 -> a root exists
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        if 2 * slab_loss_db(itu_type, mid, frequency_hz) < target:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi), "calibrated"


def two_face_loss_db(itu_type: str, d_face: float, frequency_hz: float, theta_rad: float = 0.0) -> float:
    """Loss of a closed solid whose two faces each apply a slab of thickness d_face (as Sionna does)."""
    return 2 * slab_loss_db(itu_type, d_face, frequency_hz, theta_rad)


def oblique_errors_db(itu_type: str, thickness_m: float, d_face: float, frequency_hz: float,
                      angles_deg=(0, 30, 45, 60)) -> dict[str, float]:
    """Two-face loss minus single-slab loss (dB, TE) per incidence angle."""
    out = {}
    for a in angles_deg:
        th = np.radians(a)
        out[f"{a}deg"] = round(two_face_loss_db(itu_type, d_face, frequency_hz, th)
                               - slab_loss_db(itu_type, thickness_m, frequency_hz, th), 3)
    return out
