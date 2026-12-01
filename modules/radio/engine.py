"""M05 - Radio Simulation Engine.

    SimulationEngine(storage_root).run(building_id, scene_id=None, settings) -> SimulationResult
    SimulationEngine(storage_root).reproduce(simulation_id)                   -> (result, comparison)

Input : an M04 scene package (storage/scenes/<building_id>/<scene_id>/), VALID and intact.
Output: storage/simulations/<building_id>/<simulation_id>/ (see storage.py). A failed run is also
        recorded (status FAILED + error), never silently dropped.

The solver is a parameter (default: the real Sionna RT call in solver.py) so that failure handling
can be unit-tested; no test may use a substitute solver to claim that radio simulation works.
"""

from __future__ import annotations

import hashlib
import json
import logging
import platform
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from modules.scene.receiver_grid import cell_centers
from modules.scene.schemas import RayTracingSettings, SceneManifest
from modules.scene.sionna_loader import SionnaUnavailable, read_manifest

from . import storage as st
from .masks import compute_masks
from .metrics import (
    SimulationResultError,
    best_sem_db,
    best_tx,
    combine_repeats,
    compare_maps,
    coverage_by_cumulative_repeats,
    coverage_interval,
    received_power_dbm,
    summarize,
    validate_path_gain,
)
from .schemas import Issue, SimulationRecord, SimulationSettings
from .solver import SolverOutput, run_radio_map

log = logging.getLogger(__name__)

Solver = Callable[[Path, SceneManifest, RayTracingSettings, str | None], SolverOutput]


class SimulationError(RuntimeError):
    """The simulation cannot be started (bad scene, bad settings)."""


@dataclass
class SimulationResult:
    record: SimulationRecord
    sim_dir: Path

    @property
    def ok(self) -> bool:
        return self.record.status == "COMPLETED"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def effective_ray_tracing(
    scene_rt: RayTracingSettings, settings: SimulationSettings
) -> RayTracingSettings:
    over = {k: v for k, v in settings.ray_tracing.model_dump().items() if v is not None}
    return scene_rt.model_copy(update=over)


def settings_hash(
    manifest: SceneManifest,
    rt: RayTracingSettings,
    settings: SimulationSettings,
    variant_hint: str | None,
) -> str:
    payload = {
        "scene_id": manifest.scene_id,
        "ray_tracing": rt.model_dump(),
        "settings": settings.model_dump(mode="json"),
        "backend": variant_hint,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


class SimulationEngine:
    def __init__(self, storage_root: str | Path = "storage", solver: Solver = run_radio_map):
        self.storage_root = Path(storage_root)
        self.solver = solver

    # ------------------------------------------------------------------ scene
    def resolve_scene(self, building_id: str, scene_id: str | None = None) -> Path:
        base = self.storage_root / "scenes" / building_id
        if scene_id:
            d = base / scene_id
            if not (d / "scene_manifest.json").is_file():
                raise SimulationError(
                    f"scene {scene_id} not found in {base} (run scripts/build_scene.py)"
                )
            return d
        cands = sorted(base.glob("*/scene_manifest.json"), key=lambda p: p.stat().st_mtime)
        if not cands:
            raise SimulationError(
                f"no scene for {building_id} in {base} (run scripts/build_scene.py)"
            )
        return cands[-1].parent

    @staticmethod
    def validate_inputs(
        manifest: SceneManifest, scene_dir: Path, settings: SimulationSettings
    ) -> None:
        if manifest.status != "VALID":
            raise SimulationError(
                f"scene {manifest.scene_id} is {manifest.status}; see validation_report.md"
            )
        if not manifest.transmitters:
            raise SimulationError("scene has no transmitter")
        if not (1e6 <= manifest.frequency_hz <= 100e9):
            raise SimulationError(
                f"scene frequency {manifest.frequency_hz} Hz outside [1 MHz, 100 GHz]"
            )
        g = manifest.receiver_grid
        if g.n_cells_x * g.n_cells_y > settings.max_cells:
            raise SimulationError(
                f"{g.n_cells_x * g.n_cells_y} cells > max_cells={settings.max_cells}"
            )
        if not (scene_dir / manifest.scene_xml).is_file():
            raise SimulationError(f"scene.xml missing in {scene_dir}")
        missing = [
            o.ply_relpath for o in manifest.objects if not (scene_dir / o.ply_relpath).is_file()
        ]
        if missing:
            raise SimulationError(f"{len(missing)} scene meshes missing, e.g. {missing[0]}")

    # ------------------------------------------------------------------ run
    def run(
        self,
        building_id: str,
        scene_id: str | None = None,
        settings: SimulationSettings | None = None,
        reproduces: str | None = None,
    ) -> SimulationResult:
        settings = settings or SimulationSettings()
        t_start = time.perf_counter()
        scene_dir = self.resolve_scene(building_id, scene_id)
        manifest = read_manifest(scene_dir)
        self.validate_inputs(manifest, scene_dir, settings)
        rt = effective_ray_tracing(manifest.ray_tracing, settings)
        shash = settings_hash(manifest, rt, settings, settings.backend)
        started = _now()
        sim_id = f"sim_{datetime.now(UTC):%Y%m%dT%H%M%S%f}_{shash[:8]}"
        d = st.sim_dir(self.storage_root, building_id, sim_id)
        seeds = [int(rt.seed) + k for k in range(settings.repeats)]
        record = SimulationRecord(
            simulation_id=sim_id,
            status="FAILED",
            building_id=building_id,
            scenario_id=manifest.scenario_id,
            scene_id=manifest.scene_id,
            scene_dir=scene_dir.relative_to(self.storage_root).as_posix(),
            scene_geometry_sha256=manifest.geometry_input_sha256,
            scene_config_sha256=manifest.config_sha256,
            frequency_hz=manifest.frequency_hz,
            radio_materials=manifest.radio_materials,
            transmitters=manifest.transmitters,
            tx_array=manifest.tx_array,
            rx_array=manifest.rx_array,
            receiver_grid=manifest.receiver_grid,
            ray_tracing=rt,
            settings=settings,
            settings_sha256=shash,
            backend_requested=settings.backend,
            software={"python": platform.python_version()},
            started_utc=started,
            reproduces=reproduces,
            seeds=seeds,
        )
        issues: list[Issue] = []
        try:
            g = manifest.receiver_grid
            centers = cell_centers(g)
            runs: list[np.ndarray] = []
            solver_s = 0.0
            for k, seed in enumerate(seeds):
                out = self.solver(
                    scene_dir, manifest, rt.model_copy(update={"seed": seed}), settings.backend
                )
                runs.append(
                    validate_path_gain(
                        out.path_gain, len(manifest.transmitters), g.n_cells_y, g.n_cells_x
                    )
                )
                solver_s += out.seconds
                if out.cell_centers is not None:
                    dev = float(
                        np.max(np.abs(np.asarray(out.cell_centers)[..., :2] - centers[..., :2]))
                    )
                    if dev > 1e-3:
                        raise SimulationResultError(
                            f"solver cell centres deviate {dev:.4f} m from the M04 grid (repeat {k})"
                        )
                log.info(
                    "simulation %s repeat %d/%d (seed %d) done", sim_id, k + 1, len(seeds), seed
                )
            pg, sem_db = combine_repeats(runs)
            masks = compute_masks(manifest, scene_dir)
            if not masks.spaces_available:
                issues.append(
                    Issue(
                        severity="WARNING",
                        code="NO_SPACE_VOLUMES",
                        message="no M02 space volumes: every cell counted as indoor",
                    )
                )
            if masks.n_open_solids_skipped:
                issues.append(
                    Issue(
                        severity="INFO",
                        code="OPEN_SOLIDS_NOT_MASKED",
                        message=f"{masks.n_open_solids_skipped} non-watertight solids crossing the "
                        "plane could not be tested for obstacle cells",
                    )
                )
            tx_ids = [t.id for t in manifest.transmitters]
            p_tx = [t.power_dbm for t in manifest.transmitters]
            summary = summarize(
                pg,
                tx_ids,
                p_tx,
                masks.indoor,
                masks.obstacle,
                settings.coverage_thresholds_dbm,
                out.rss_w if len(runs) == 1 else None,  # Sionna rss is per run; the mean has none
            )
            prx = received_power_dbm(pg, p_tx)
            region = masks.indoor & ~masks.obstacle
            if len(runs) > 1:
                bsem = best_sem_db(prx, sem_db)
                sig = region & np.isfinite(np.max(prx, axis=0)) & np.isfinite(bsem)
                reached = np.stack(
                    [np.isfinite(np.max(received_power_dbm(r, p_tx), axis=0)) for r in runs]
                )
                summary = summary.model_copy(
                    update=dict(
                        repeats=len(runs),
                        sem_db_median=float(np.median(bsem[sig])) if sig.any() else None,
                        sem_db_p90=float(np.percentile(bsem[sig], 90)) if sig.any() else None,
                        coverage_interval=coverage_interval(
                            np.max(prx, axis=0), bsem, region, settings.coverage_thresholds_dbm
                        ),
                        coverage_by_repeats=coverage_by_cumulative_repeats(
                            runs, p_tx, region, settings.coverage_thresholds_dbm
                        ),
                        indoor_cells_partial_signal=int(
                            np.sum(region & reached.any(0) & ~reached.all(0))
                        ),
                    )
                )
            else:
                issues.append(
                    Issue(
                        severity="INFO",
                        code="SINGLE_REPEAT",
                        message="repeats=1: Monte-Carlo error unknown (use repeats >= 3 for "
                        "reference maps and coverage intervals)",
                    )
                )
            if summary.indoor_signal_fraction < settings.min_indoor_signal_fraction:
                issues.append(
                    Issue(
                        severity="WARNING",
                        code="LOW_INDOOR_SIGNAL_FRACTION",
                        message=f"only {summary.indoor_signal_fraction:.1%} of indoor cells received any ray "
                        f"(max_depth={rt.max_depth}, samples_per_tx={rt.samples_per_tx}); cells without signal "
                        "are NOT measured zeros - increase depth/samples before interpreting coverage",
                    )
                )
            if (
                summary.rss_crosscheck_max_abs_db is not None
                and summary.rss_crosscheck_max_abs_db > 0.1
            ):
                issues.append(
                    Issue(
                        severity="WARNING",
                        code="RSS_CROSSCHECK",
                        message=f"P_tx + path_gain differs from Sionna rss by up to "
                        f"{summary.rss_crosscheck_max_abs_db:.2f} dB",
                    )
                )
            st.save_arrays(
                d,
                path_gain=pg,
                received_power_dbm=prx.astype(np.float32),
                best_tx=best_tx(prx),
                cell_centers=centers,
                indoor=masks.indoor,
                obstacle=masks.obstacle,
                tx_ids=np.array(tx_ids),
                rss_w=out.rss_w
                if len(runs) == 1 and out.rss_w is not None and out.rss_w.shape == pg.shape
                else None,
                path_gain_sem_db=sem_db.astype(np.float32) if len(runs) > 1 else None,
                path_gain_repeats=np.stack(runs).astype(np.float32) if len(runs) > 1 else None,
                seeds=np.array(seeds),
            )
            outputs = {"radiomap": st.ARRAYS, "report": "report.md"}
            if _save_png(d / "radiomap.png", prx, masks.indoor, manifest):
                outputs["png"] = "radiomap.png"
            record = record.model_copy(
                update=dict(
                    status="COMPLETED",
                    variant=out.variant,
                    software={**record.software, **out.software},
                    solver_seconds=round(solver_s, 3),
                    summary=summary,
                    outputs=outputs,
                )
            )
        except SionnaUnavailable:
            # environment problem (no Sionna / no backend): BLOCKED, not a failed simulation -> no record
            raise
        except Exception as exc:  # noqa: BLE001 - every solver/result failure becomes a FAILED record
            record = record.model_copy(update=dict(error=f"{type(exc).__name__}: {exc}"))
            log.error("simulation %s failed: %s", sim_id, record.error)
        record = record.model_copy(
            update=dict(
                finished_utc=_now(),
                total_seconds=round(time.perf_counter() - t_start, 3),
                issues=issues,
            )
        )
        st.save_record(d, record)
        (d / "report.md").write_text(render_report(record), encoding="utf-8")
        return SimulationResult(record=record, sim_dir=d)

    # ------------------------------------------------------------------ reproduce
    def reproduce(self, simulation_id: str) -> tuple[SimulationResult, dict]:
        """Re-run a stored simulation from its record; compare path-gain maps on the same grid."""
        old, arrays = st.load_simulation(self.storage_root, simulation_id)
        if old.status != "COMPLETED":
            raise SimulationError(f"{simulation_id} did not complete; nothing to reproduce")
        new = self.run(old.building_id, old.scene_id, old.settings, reproduces=simulation_id)
        if not new.ok:
            return new, {"error": new.record.error}
        _, new_arrays = st.load_simulation(self.storage_root, new.record.simulation_id)
        region = arrays["indoor"] & ~arrays["obstacle"]
        cmp = compare_maps(arrays["path_gain"], new_arrays["path_gain"], region)
        cmp.update(
            {
                "original": simulation_id,
                "reproduction": new.record.simulation_id,
                "same_settings_sha256": old.settings_sha256 == new.record.settings_sha256,
                "same_variant": old.variant == new.record.variant,
            }
        )
        (new.sim_dir / "reproduction.json").write_text(json.dumps(cmp, indent=2), encoding="utf-8")
        return new, cmp


# ---------------------------------------------------------------------- report
def _save_png(path: Path, prx: np.ndarray, indoor: np.ndarray, m: SceneManifest) -> bool:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:  # noqa: BLE001
        return False
    g = m.receiver_grid
    img = np.max(prx, axis=0).copy()
    img[~indoor] = np.nan
    x0, y0 = g.center[0] - g.size[0] / 2, g.center[1] - g.size[1] / 2
    fin = img[np.isfinite(img)]
    fig, ax = plt.subplots(figsize=(9, 9 * g.size[1] / max(g.size[0], 1e-6) + 0.6), dpi=110)
    im = ax.imshow(
        img,
        origin="lower",
        extent=[x0, x0 + g.size[0], y0, y0 + g.size[1]],
        cmap="viridis",
        vmin=float(np.percentile(fin, 2)) if fin.size else None,
    )
    for t in m.transmitters:
        ax.plot(t.position[0], t.position[1], "r^", ms=9)
        ax.annotate(t.id, t.position[:2], color="red", xytext=(4, 4), textcoords="offset points")
    ax.set_xlabel("x (m)")
    ax.set_ylabel("y (m)")
    ax.set_title(
        f"SIMULATED received power (dBm), indoor cells, {m.frequency_hz / 1e9:g} GHz, z={g.z_m} m"
    )
    fig.colorbar(im, ax=ax, label="best received power (dBm)")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return True


def _fmt(s) -> str:
    if s is None or s.n == 0:
        return "n=0"
    return f"n={s.n}, min {s.min:.1f}, p10 {s.p10:.1f}, median {s.median:.1f}, p90 {s.p90:.1f}, max {s.max:.1f}"


def render_report(r: SimulationRecord) -> str:
    rt = r.ray_tracing
    L = [
        f"# M05 simulation report - {r.simulation_id}",
        "",
        f"- **Status:** {r.status}" + (f" - `{r.error}`" if r.error else ""),
        f"- **Data kind:** {r.data_kind}",
        f"- Building `{r.building_id}` | scenario `{r.scenario_id}` | scene `{r.scene_id}`",
        f"- Frequency {r.frequency_hz / 1e9:g} GHz | backend requested `{r.backend_requested}` -> `{r.variant}`",
        f"- Ray tracing: max_depth={rt.max_depth}, samples_per_tx={rt.samples_per_tx:,}, los={rt.los}, "
        f"specular={rt.specular_reflection}, diffuse={rt.diffuse_reflection}, refraction={rt.refraction}, "
        f"diffraction={rt.diffraction}, seed={rt.seed}",
        f"- Grid {r.receiver_grid.n_cells_x} x {r.receiver_grid.n_cells_y} @ {r.receiver_grid.cell_size[0]} m, "
        f"z = {r.receiver_grid.z_m} m ({r.receiver_grid.floor_source})",
        f"- Solver {r.solver_seconds} s | total {r.total_seconds} s | started {r.started_utc}",
        f"- Settings SHA-256 `{r.settings_sha256[:16]}...`"
        + (f" | reproduces `{r.reproduces}`" if r.reproduces else ""),
        "",
        "## Transmitters",
        "",
    ]
    L += [f"- {t.id}: {t.position}, {t.power_dbm} dBm" for t in r.transmitters]
    if r.summary:
        s = r.summary
        L += [
            "",
            "## Results (indoor, non-obstacle cells)",
            "",
            f"- Cells: {s.n_cells} total, {s.indoor_cells} indoor, {s.obstacle_cells} in obstacles, "
            f"{s.outdoor_cells} outdoor",
            f"- Indoor cells with signal: {s.indoor_cells_with_signal} ({s.indoor_signal_fraction:.1%})",
            f"- Best received power (dBm): {_fmt(s.best_received_power_dbm)}",
            "",
            "| TX | P_tx (dBm) | cells with signal | path gain dB | best server cells |",
            "|---|---:|---:|---|---:|",
            *[
                f"| {t.tx_id} | {t.power_dbm} | {t.indoor_cells_with_signal} | {_fmt(t.path_gain_db)} | "
                f"{t.best_server_cells} |"
                for t in s.per_tx
            ],
            "",
            f"- RSS cross-check (ours vs Sionna rss): max |diff| = {s.rss_crosscheck_max_abs_db} dB",
            f"- Repeats (seeds {r.seeds}): {s.repeats}; Monte-Carlo standard error of best Prx: median "
            f"{s.sem_db_median if s.sem_db_median is None else round(s.sem_db_median, 3)} dB, p90 "
            f"{s.sem_db_p90 if s.sem_db_p90 is None else round(s.sem_db_p90, 3)} dB; indoor cells reached in "
            f"only some repeats: {s.indoor_cells_partial_signal}",
            "",
            "| threshold (dBm) | coverage | surely..possibly covered (+-2 SE) | coverage after 1..k repeats |",
            "|---:|---:|---|---|",
            *[
                f"| {k} | {v:.1%} | "
                + (
                    f"{s.coverage_interval[k][0]:.1%} .. {s.coverage_interval[k][1]:.1%}"
                    if k in s.coverage_interval
                    else "n/a (1 repeat)"
                )
                + " | "
                + (", ".join(f"{c:.1%}" for c in s.coverage_by_repeats.get(k, [])) or "-")
                + " |"
                for k, v in s.coverage_fraction.items()
            ],
        ]
    if r.issues:
        L += [
            "",
            "## Issues",
            "",
            *[f"- **{i.severity}** `{i.code}`: {i.message}" for i in r.issues],
        ]
    L += [
        "",
        "## Metric definitions",
        "",
        *[f"- `{k}`: {v}" for k, v in r.metric_definitions.items()],
        "",
        "## Radio materials (assumptions unless documented)",
        "",
        *[
            f"- {m.material_id}: {m.itu_type}, {m.thickness_m} m, {m.status}, {m.n_objects} objects"
            for m in r.radio_materials
        ],
        "",
        "## Software",
        "",
        *[f"- {k}: {v}" for k, v in r.software.items()],
        "",
    ]
    return "\n".join(L)
