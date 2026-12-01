"""M05 physics validation with known answers (real Sionna RT runs, no mocks).

1. Free space  : RadioMap.path_gain vs Friis (lambda / 4 pi d)^2 for iso antennas.
2. Wall model  : loss of ONE wall, normal incidence, modelled as
                   plane       - a single surface (open quad) with material thickness d
                   solid_full  - a closed box d thick, material thickness d   (what M02/M04 produce)
                   solid_half  - a closed box d thick, material thickness d/2
                 compared with the analytic ITU-R P.2040 single-layer slab transmission loss.
   Hypothesis under test (docs/limitations.md #30): a closed solid applies the slab model at both
   faces, i.e. roughly doubles the wall loss in dB.

Geometry: TX at (-4, 0, 0); wall in the plane x = 0 (60 m x 60 m, so no ray goes around it);
measurement plane 2 m x 2 m centred at (+4, 0, 0) facing the TX (orientation (0, pi/2, 0)).
Only LOS + refraction are enabled: the wall-transmitted ray is the only path to the cells.
"""

from __future__ import annotations

import json
import math
import tempfile
import time
from pathlib import Path

import numpy as np

from modules.scene.ply_io import write_ply
from modules.scene.testing import box
from modules.scene.xml_writer import check_sionna_names

from .metrics import friis_path_gain, to_db

# ITU-R P.2040-3 Table 3 (a, b, c, d): eta' = a f^b, sigma = c f^d (f in GHz) - same values as
# Sionna RT's ITU_MATERIALS_PROPERTIES for the 1-100 GHz fits.
ITU_P2040_ABCD: dict[str, tuple[float, float, float, float]] = {
    "concrete": (5.24, 0.0, 0.0462, 0.7822),
    "brick": (3.91, 0.0, 0.0238, 0.16),
    "plasterboard": (2.73, 0.0, 0.0085, 0.9395),
    "wood": (1.99, 0.0, 0.0047, 1.0718),
    "glass": (6.31, 0.0, 0.0036, 1.3394),
}
DEFAULT_CASES: tuple[tuple[str, float], ...] = (
    ("concrete", 0.20),
    ("plasterboard", 0.10),
    ("wood", 0.04),
    ("glass", 0.02),
)
TX_POS = (-4.0, 0.0, 0.0)
PLANE_CENTER = (4.0, 0.0, 0.0)


def p2040_permittivity(itu_type: str, frequency_hz: float) -> complex:
    """Complex relative permittivity eta' - j eta'' with eta'' = 17.98 sigma / f[GHz] (ITU-R P.2040)."""
    a, b, c, d = ITU_P2040_ABCD[itu_type]
    f_ghz = frequency_hz / 1e9
    return a * f_ghz**b - 1j * 17.98 * (c * f_ghz**d) / f_ghz


def p2040_slab_loss_db(itu_type: str, thickness_m: float, frequency_hz: float) -> float:
    """Single-layer slab transmission loss at normal incidence, ITU-R P.2040 eqs. (37)-(38)."""
    eta = p2040_permittivity(itu_type, frequency_hz)
    lam = 299_792_458.0 / frequency_hz
    n = np.sqrt(eta + 0j)
    r = (1 - n) / (1 + n)  # normal incidence: TE = TM
    q = 2 * np.pi * thickness_m / lam * n
    t = (1 - r**2) * np.exp(-1j * q) / (1 - r**2 * np.exp(-2j * q))
    return float(-20 * np.log10(abs(t)))


def _quad(x: float, half: float = 30.0):
    v = np.array([[x, -half, -half], [x, half, -half], [x, half, half], [x, -half, half]], float)
    return v, np.array([[0, 1, 2], [0, 2, 3]])


def _write_scene(d: Path, variant: str, itu_type: str, thickness: float) -> Path:
    """variant: free | plane | solid_full | solid_half. Returns scene.xml path ('$'-free names)."""
    d.mkdir(parents=True, exist_ok=True)
    shapes, mat_t = [], thickness
    # far plate behind the TX keeps the scene non-empty; no enabled interaction reaches the cells
    write_ply(d / "anchor.ply", *box((-60.0, -1.0, -1.0), (-59.0, 1.0, 1.0)))
    shapes.append("anchor")
    if variant == "plane":
        write_ply(d / "wall.ply", *_quad(0.0))
        shapes.append("wall")
    elif variant in ("solid_full", "solid_half"):
        write_ply(d / "wall.ply", *box((-thickness / 2, -30.0, -30.0), (thickness / 2, 30.0, 30.0)))
        shapes.append("wall")
        if variant == "solid_half":
            mat_t = thickness / 2
    # Distinct names: Sionna objects and materials share one name space ("wall" vs "mat-wall" clashed)
    mid = f"mat-slab_{itu_type}"
    xml = [
        '<scene version="2.1.0">',
        f'  <bsdf type="itu-radio-material" id="{mid}"><string name="type" value="{itu_type}"/>'
        f'<float name="thickness" value="{mat_t:.6g}"/></bsdf>',
    ]
    for s in shapes:
        xml.append(
            f'  <shape type="ply" id="mesh-obj_{s}"><string name="filename" value="{s}.ply"/>'
            f'<boolean name="face_normals" value="true"/><ref id="{mid}" name="bsdf"/></shape>'
        )
    xml.append("</scene>")
    text = "\n".join(xml) + "\n"
    check_sionna_names(text, extra=("tx",))  # "tx" = the transmitter added in _radio_map
    (d / "scene.xml").write_text(text, encoding="utf-8")
    return d / "scene.xml"


def _radio_map(xml: Path, frequency_hz: float, samples: int, seed: int):
    import mitsuba as mi
    from sionna.rt import PlanarArray, RadioMapSolver, Transmitter, load_scene

    scene = load_scene(str(xml), merge_shapes=False)
    scene.frequency = frequency_hz
    scene.tx_array = PlanarArray(num_rows=1, num_cols=1, pattern="iso", polarization="V")
    scene.rx_array = scene.tx_array
    scene.add(Transmitter(name="tx", position=mi.Point3f(*TX_POS), power_dbm=0.0))
    rm = RadioMapSolver()(
        scene,
        center=mi.Point3f(*PLANE_CENTER),
        orientation=mi.Point3f(0.0, math.pi / 2, 0.0),
        size=mi.Point2f(2.0, 2.0),
        cell_size=mi.Point2f(0.5, 0.5),
        samples_per_tx=int(samples),
        max_depth=2,
        los=True,
        specular_reflection=False,
        diffuse_reflection=False,
        refraction=True,
        seed=seed,
    )
    pg = np.asarray(rm.path_gain.numpy() if hasattr(rm.path_gain, "numpy") else rm.path_gain)[0]
    cc = rm.cell_centers
    centers = np.asarray(cc.numpy() if hasattr(cc, "numpy") else cc)
    return pg.astype(np.float64), centers.astype(np.float64)


def run_validation(
    frequency_hz: float = 5.0e9,
    cases=DEFAULT_CASES,
    samples: int = 10_000_000,
    backend: str | None = None,
    seed: int = 7,
    workdir: str | Path | None = None,
) -> dict:
    from modules.scene.sionna_loader import ensure_variant

    variant = ensure_variant(backend)
    t0 = time.perf_counter()
    tmp = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="m05_validation_"))
    free_pg, centers = _radio_map(
        _write_scene(tmp / "free", "free", "concrete", 0.2), frequency_hz, samples, seed
    )
    if np.max(np.abs(centers[..., 0] - PLANE_CENTER[0])) > 1e-3:
        raise RuntimeError(
            "measurement plane is not the expected vertical plane x=4 (orientation convention)"
        )
    dist = np.linalg.norm(centers - np.asarray(TX_POS), axis=-1)
    friis_db = to_db(friis_path_gain(dist, frequency_hz))
    free_db = to_db(free_pg)
    dev = (free_db - friis_db)[np.isfinite(free_db)]
    out: dict = {
        "data_kind": "SIMULATED validation against analytic references",
        "frequency_hz": frequency_hz,
        "samples_per_tx": samples,
        "seed": seed,
        "variant": variant,
        "free_space": {
            "cells": int(free_db.size),
            "cells_with_signal": int(np.isfinite(free_db).sum()),
            "friis_deviation_db_median": float(np.median(dev)) if dev.size else None,
            "friis_deviation_db_max_abs": float(np.max(np.abs(dev))) if dev.size else None,
            "mean_distance_m": float(dist.mean()),
        },
        "walls": [],
    }
    for itu_type, thickness in cases:
        row = {
            "itu_type": itu_type,
            "thickness_m": thickness,
            "p2040_slab_loss_db": round(p2040_slab_loss_db(itu_type, thickness, frequency_hz), 3),
        }
        for v in ("plane", "solid_full", "solid_half"):
            pg, _ = _radio_map(
                _write_scene(tmp / f"{itu_type}_{v}", v, itu_type, thickness),
                frequency_hz,
                samples,
                seed,
            )
            wall_db = to_db(pg)
            ok = np.isfinite(wall_db) & np.isfinite(free_db)
            row[f"{v}_loss_db"] = (
                round(float(np.mean(free_db[ok] - wall_db[ok])), 3) if ok.any() else None
            )
            row[f"{v}_cells_with_signal"] = int(np.isfinite(wall_db).sum())
        if row["plane_loss_db"]:
            row["solid_full_over_plane"] = (
                round(row["solid_full_loss_db"] / row["plane_loss_db"], 3)
                if row["solid_full_loss_db"] is not None
                else None
            )
        out["walls"].append(row)
    out["seconds"] = round(time.perf_counter() - t0, 2)
    return out


def render_validation_md(r: dict) -> str:
    fs = r["free_space"]
    L = [
        "# M05 radio model validation",
        "",
        f"- {r['data_kind']} | {r['frequency_hz'] / 1e9:g} GHz | backend `{r['variant']}` | "
        f"samples_per_tx {r['samples_per_tx']:,} | seed {r['seed']} | {r['seconds']} s",
        "",
        "## Free space vs Friis",
        "",
        f"- cells with signal {fs['cells_with_signal']}/{fs['cells']} at ~{fs['mean_distance_m']:.2f} m",
        f"- deviation median {fs['friis_deviation_db_median']} dB, max |dev| {fs['friis_deviation_db_max_abs']} dB",
        "",
        "## One wall, normal incidence: loss (dB)",
        "",
        "| material | d (m) | ITU-R P.2040 slab | plane | solid, full thickness | solid, half thickness "
        "| solid_full / plane |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for w in r["walls"]:
        L.append(
            f"| {w['itu_type']} | {w['thickness_m']} | {w['p2040_slab_loss_db']} | {w['plane_loss_db']} | "
            f"{w['solid_full_loss_db']} | {w['solid_half_loss_db']} | {w.get('solid_full_over_plane')} |"
        )
    L += [
        "",
        "Reading: `plane` should match ITU-R P.2040; `solid_full` is what M02/M04 meshes give today.",
        "",
    ]
    return "\n".join(L)


def save_validation(r: dict, out_dir: str | Path) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "radio_model_validation.json").write_text(json.dumps(r, indent=2), encoding="utf-8")
    (out / "radio_model_validation.md").write_text(render_validation_md(r), encoding="utf-8")
    return out
