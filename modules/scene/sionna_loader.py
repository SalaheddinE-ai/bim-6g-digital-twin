"""Load an M04 scene into Sionna RT and verify it (M04 acceptance criterion).

This is the only file in modules/scene that imports Sionna. It targets the
Sionna RT >= 1.0 API (rewritten on Mitsuba 3 / Dr.Jit):
    sionna.rt.load_scene(filename, merge_shapes=...), Scene.frequency,
    Scene.tx_array / rx_array = PlanarArray(...), Scene.add(Transmitter(...)),
    RadioMapSolver()(scene, center=, orientation=, size=, cell_size=, ...)

`preview_radio_map` runs a deliberately small RadioMapSolver call so the
whole IFC -> geometry -> scene -> ray tracer chain is exercised early. Its
output is labelled as an M04 smoke test; real simulations belong to M05.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .schemas import SceneManifest


class SionnaUnavailable(RuntimeError):
    pass


def sionna_available() -> tuple[bool, str]:
    """Cheap check that does NOT import sionna.rt.

    Importing sionna.rt fixes the Mitsuba variant (Sionna picks CUDA when it sees a GPU);
    the variant must be chosen first through modules.radio.probe (ADR-002: CUDA initialises
    on the WSL2 machine but OptiX is missing, so only LLVM works there).
    """
    import importlib.util

    for mod in ("mitsuba", "drjit", "sionna"):
        if importlib.util.find_spec(mod) is None:
            return False, f"{mod} not installed"
    return True, "ok"


_BACKEND_CACHE: dict[str, str] = {}


def ensure_variant(preference: str | None = None) -> str:
    """Select the Mitsuba variant BEFORE sionna.rt is imported; return the variant name.

    preference: auto | cuda | llvm; None = `radio.backend` from the app settings
    (configs/default.yaml, env BIM6G_RADIO__...). `auto` runs the subprocess probe once
    per process (CUDA, then LLVM fallback) - same rule as the rest of the project.
    """
    import sys

    import mitsuba as mi

    from modules.radio.probe import VARIANTS, resolve_backend

    if "sionna.rt" in sys.modules:  # too late to switch: report what is active
        return mi.variant() or ""
    timeout = 120.0
    if preference is None:
        try:
            from backend.config import load_settings

            radio = load_settings().radio
            preference, timeout = radio.backend, float(getattr(radio, "probe_timeout_s", 120))
        except Exception:  # noqa: BLE001 - settings unavailable: safe default
            preference = "auto"
    if preference not in _BACKEND_CACHE:
        _BACKEND_CACHE[preference] = resolve_backend(preference, timeout_s=timeout)
    variant = VARIANTS[_BACKEND_CACHE[preference]]
    if mi.variant() != variant:
        mi.set_variant(variant)
    return variant


@dataclass
class LoadReport:
    scene_id: str
    loaded: bool = False
    variant: str = ""
    sionna_version: str = ""  # installed distribution (importlib.metadata)
    sionna_module_version: str = ""  # sionna.rt.__version__ as reported by the module
    load_seconds: float = 0.0
    expected_objects: int = 0
    loaded_objects: int = 0
    missing_objects: list[str] = field(default_factory=list)
    unexpected_objects: list[str] = field(default_factory=list)
    material_mismatches: list[str] = field(default_factory=list)
    frequency_hz: float = 0.0
    transmitters: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    unverified_checks: list[str] = field(default_factory=list)  # attrs Sionna does not expose
    unverified: set[str] = field(default_factory=set, repr=False)

    @property
    def ok(self) -> bool:
        return (self.loaded and not self.missing_objects and not self.material_mismatches
                and not self.errors)

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d.pop("unverified", None)
        d["ok"] = self.ok
        return d


def read_manifest(scene_dir: str | Path) -> SceneManifest:
    return SceneManifest.model_validate_json((Path(scene_dir) / "scene_manifest.json").read_text(encoding="utf-8"))


def _strip(name: str) -> str:
    return name.removeprefix("mesh-")


def load_in_sionna(scene_dir: str | Path, backend: str | None = None):
    """Return (scene, manifest, LoadReport). Raises SionnaUnavailable if Sionna is unusable.

    backend: auto | cuda | llvm, None = app settings (see ensure_variant).
    """
    ok, why = sionna_available()
    if not ok:
        raise SionnaUnavailable(why)
    try:
        variant = ensure_variant(backend)
        import mitsuba as mi
        from sionna import rt
        from sionna.rt import PlanarArray, Transmitter, load_scene
    except Exception as exc:  # noqa: BLE001 - no usable backend, broken install, ...
        raise SionnaUnavailable(f"{type(exc).__name__}: {exc}") from exc

    scene_dir = Path(scene_dir)
    manifest = read_manifest(scene_dir)
    rep = LoadReport(scene_id=manifest.scene_id, expected_objects=len(manifest.objects))
    rep.variant = variant
    rep.sionna_version = _pkg_version("sionna-rt")
    rep.sionna_module_version = str(getattr(rt, "__version__", ""))

    t0 = time.perf_counter()
    try:
        scene = load_scene(str(scene_dir / manifest.scene_xml), merge_shapes=False)
    except Exception as exc:  # noqa: BLE001
        rep.errors.append(f"load_scene failed: {type(exc).__name__}: {exc}")
        return None, manifest, rep
    rep.load_seconds = round(time.perf_counter() - t0, 3)
    rep.loaded = True
    rep.variant = mi.variant() or variant

    scene.frequency = manifest.frequency_hz
    rep.frequency_hz = float(np.asarray(scene.frequency).ravel()[0])
    scene.tx_array = PlanarArray(**manifest.tx_array.model_dump())
    scene.rx_array = PlanarArray(**manifest.rx_array.model_dump())
    for tx in manifest.transmitters:
        scene.add(Transmitter(name=tx.id, position=list(tx.position),
                              orientation=list(tx.orientation), power_dbm=tx.power_dbm))
        rep.transmitters.append(tx.id)

    loaded = {_strip(n): o for n, o in scene.objects.items()}
    rep.loaded_objects = len(loaded)
    expected = {o.object_name: o for o in manifest.objects}
    rep.missing_objects = sorted(set(expected) - set(loaded))
    rep.unexpected_objects = sorted(set(loaded) - set(expected))
    by_mat = {m.material_id: m for m in manifest.radio_materials}
    for name, rec in expected.items():
        obj = loaded.get(name)
        if obj is None:
            continue
        rm = obj.radio_material
        want = by_mat[rec.radio_material_id]
        got_name = getattr(rm, "name", None)
        # Sionna may strip the "mat-" prefix of the XML id (as it strips "mesh-" from shapes)
        if got_name is not None and got_name.removeprefix("mat-") != want.material_id.removeprefix("mat-"):
            rep.material_mismatches.append(f"{name}: material {got_name} != {want.material_id}")
            continue
        got_type = getattr(rm, "itu_type", None)
        if got_type is None:
            rep.unverified.add("itu_type")
        elif got_type != want.itu_type:
            rep.material_mismatches.append(f"{name}: {got_type} != {want.itu_type}")
        try:
            got_t = float(np.asarray(rm.thickness).ravel()[0])
        except Exception:  # noqa: BLE001 - attribute layout differs between versions
            rep.unverified.add("thickness")
        else:
            if abs(got_t - want.thickness_m) > 1e-6 + 1e-5 * want.thickness_m:
                rep.material_mismatches.append(f"{name}: thickness {got_t} != {want.thickness_m}")
    rep.unverified_checks = sorted(rep.unverified)
    if rep.unexpected_objects:
        rep.errors.append(f"{len(rep.unexpected_objects)} objects in Sionna scene not in manifest")
    return scene, manifest, rep


def _pkg_version(pkg: str) -> str:
    from importlib import metadata

    try:
        return metadata.version(pkg)
    except metadata.PackageNotFoundError:
        return ""


def preview_radio_map(scene, manifest: SceneManifest, out_dir: str | Path,
                      samples_per_tx: int = 200_000, max_depth: int = 3) -> dict:
    """Small RadioMapSolver run (smoke test). Saves preview_radiomap.{npz,png,json}."""
    import mitsuba as mi
    from sionna.rt import RadioMapSolver

    g = manifest.receiver_grid
    rt_cfg = manifest.ray_tracing
    t0 = time.perf_counter()
    rm = RadioMapSolver()(
        scene,
        center=mi.Point3f(*g.center),
        orientation=mi.Point3f(*g.orientation),
        size=mi.Point2f(*g.size),
        cell_size=mi.Point2f(*g.cell_size),
        samples_per_tx=int(samples_per_tx),
        max_depth=int(max_depth),
        los=rt_cfg.los,
        specular_reflection=rt_cfg.specular_reflection,
        diffuse_reflection=rt_cfg.diffuse_reflection,
        refraction=rt_cfg.refraction,
        seed=rt_cfg.seed,
    )
    seconds = round(time.perf_counter() - t0, 3)
    pg = np.asarray(rm.path_gain)  # [num_tx, cells_y, cells_x], linear
    with np.errstate(divide="ignore"):
        pg_db = 10.0 * np.log10(pg)
    out_dir = Path(out_dir)
    np.savez_compressed(out_dir / "preview_radiomap.npz", path_gain=pg, path_gain_db=pg_db)
    finite = np.isfinite(pg_db)
    meta = {
        "kind": "M04 smoke-test preview (NOT an M05 simulation result)",
        "scene_id": manifest.scene_id,
        "samples_per_tx": samples_per_tx,
        "max_depth": max_depth,
        "seconds": seconds,
        "shape": list(pg.shape),
        "expected_shape": [len(manifest.transmitters), g.n_cells_y, g.n_cells_x],
        "cells_with_signal": int(finite.sum()),
        "path_gain_db_min": float(pg_db[finite].min()) if finite.any() else None,
        "path_gain_db_max": float(pg_db[finite].max()) if finite.any() else None,
    }
    (out_dir / "preview_radiomap.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    _save_png(pg_db, manifest, out_dir / "preview_radiomap.png")
    return meta


def _save_png(pg_db: np.ndarray, manifest: SceneManifest, path: Path) -> None:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:  # noqa: BLE001 - matplotlib optional
        return
    g = manifest.receiver_grid
    x0, y0 = g.center[0] - g.size[0] / 2, g.center[1] - g.size[1] / 2
    img = np.max(pg_db, axis=0)  # best TX per cell
    finite = img[np.isfinite(img)]
    vmin = float(np.percentile(finite, 2)) if finite.size else -150
    fig, ax = plt.subplots(figsize=(8, 8 * g.size[1] / max(g.size[0], 1e-6) + 0.5), dpi=120)
    im = ax.imshow(img, origin="lower", extent=[x0, x0 + g.size[0], y0, y0 + g.size[1]],
                   cmap="viridis", vmin=vmin)
    for tx in manifest.transmitters:
        ax.plot(tx.position[0], tx.position[1], "r^", ms=9)
        ax.annotate(tx.id, tx.position[:2], color="red", xytext=(4, 4), textcoords="offset points")
    ax.set_xlabel("x (m)")
    ax.set_ylabel("y (m)")
    ax.set_title(f"Path gain (dB) - SMOKE TEST - {manifest.frequency_hz/1e9:g} GHz, z={g.z_m} m")
    fig.colorbar(im, ax=ax, label="path gain (dB)")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
