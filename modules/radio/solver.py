"""The only M05 file that calls Sionna RT: load an M04 scene and run RadioMapSolver.

Arguments follow the installed RadioMapSolver.__call__ (Sionna RT 2.1/2.2): scene, center,
orientation, size, cell_size, samples_per_tx, max_depth, los, specular_reflection,
diffuse_reflection, refraction, diffraction, seed. The backend (Mitsuba variant) is chosen by
modules.scene.sionna_loader.ensure_variant (ADR-002) BEFORE sionna.rt is imported.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

import numpy as np

from modules.scene.schemas import RayTracingSettings, SceneManifest
from modules.scene.sionna_loader import load_in_sionna


class SolverError(RuntimeError):
    """Sionna could not load the scene or run the solver."""


@dataclass
class SolverOutput:
    path_gain: np.ndarray  # [n_tx, ny, nx] linear
    rss_w: np.ndarray | None  # [n_tx, ny, nx] as returned by Sionna (expected W)
    cell_centers: np.ndarray | None  # [ny, nx, 3] from Sionna
    variant: str
    seconds: float
    software: dict[str, str]


def software_versions() -> dict[str, str]:
    out = {}
    for pkg in ("sionna-rt", "mitsuba", "drjit", "numpy"):
        try:
            out[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            out[pkg] = "not installed"
    try:
        import sionna.rt as rt  # only reached after ensure_variant

        out["sionna.rt.__version__"] = str(getattr(rt, "__version__", ""))
    except Exception:  # noqa: BLE001
        pass
    return out


def _np(x) -> np.ndarray | None:
    if x is None:
        return None
    try:
        return np.asarray(x.numpy() if hasattr(x, "numpy") else x)
    except Exception:  # noqa: BLE001 - attribute absent / not convertible in this version
        return None


def run_radio_map(
    scene_dir: str | Path, manifest: SceneManifest, rt_cfg: RayTracingSettings, backend: str | None
) -> SolverOutput:
    scene, _, rep = load_in_sionna(scene_dir, backend=backend)
    if not rep.ok or scene is None:
        raise SolverError(
            f"scene load failed: {rep.errors or rep.missing_objects or rep.material_mismatches}"
        )
    import mitsuba as mi
    from sionna.rt import RadioMapSolver

    g = manifest.receiver_grid
    t0 = time.perf_counter()
    try:
        rm = RadioMapSolver()(
            scene,
            center=mi.Point3f(*g.center),
            orientation=mi.Point3f(*g.orientation),
            size=mi.Point2f(*g.size),
            cell_size=mi.Point2f(*g.cell_size),
            samples_per_tx=int(rt_cfg.samples_per_tx),
            max_depth=int(rt_cfg.max_depth),
            los=rt_cfg.los,
            specular_reflection=rt_cfg.specular_reflection,
            diffuse_reflection=rt_cfg.diffuse_reflection,
            refraction=rt_cfg.refraction,
            diffraction=rt_cfg.diffraction,
            seed=int(rt_cfg.seed),
        )
        pg = _np(rm.path_gain)  # forces evaluation
    except Exception as exc:  # noqa: BLE001
        raise SolverError(f"RadioMapSolver failed: {type(exc).__name__}: {exc}") from exc
    seconds = time.perf_counter() - t0
    if pg is None:
        raise SolverError("RadioMap.path_gain could not be read")
    return SolverOutput(
        path_gain=pg.astype(np.float64),
        rss_w=_np(getattr(rm, "rss", None)),
        cell_centers=_np(getattr(rm, "cell_centers", None)),
        variant=rep.variant,
        seconds=round(seconds, 3),
        software=software_versions(),
    )
