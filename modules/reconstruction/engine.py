"""M06 - Reconstruction engine: measurement set -> estimated radio map (+ evaluation if a reference exists).

    ReconstructionEngine(storage).run(set_id, settings, reference_simulation_id=None) -> ReconstructionResult
    ReconstructionEngine(storage).experiment(simulation_id, ExperimentSettings)     -> ExperimentResult

Grid, masks and wall footprints come from the reference simulation's scene (or the latest scene of the
building when no reference exists, e.g. for real measurements). Labels are part of every output:
    measurements : REAL or SIMULATED (from the measurement set)
    reference    : SIMULATED ground truth within the experiment - NOT real-world truth
    estimate     : RECONSTRUCTED ESTIMATE
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from modules.measurements.schemas import Measurement
from modules.measurements.store import load_set
from modules.measurements.synthetic import sample_from_simulation
from modules.radio.masks import compute_masks
from modules.radio.storage import load_simulation
from modules.scene.receiver_grid import cell_centers
from modules.scene.sionna_loader import read_manifest

from .graph import RadioGraph, build_graph, wall_footprints
from .solver import error_metrics, global_mean, laplacian_reconstruct, nearest_measurement

log = logging.getLogger(__name__)

REFERENCE_LABEL = "SIMULATED ground truth within the experiment (M05 Sionna RT run) - not real-world truth"
ESTIMATE_LABEL = "RECONSTRUCTED ESTIMATE (graph Laplacian regularisation of sparse measurements)"


class ReconstructionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    lam: float = Field(0.01, gt=0)  # lambda (M06 experiment: 0.01 robust with and without noise)
    wall_mode: Literal["plain", "weak", "cut"] = "weak"
    wall_alpha: float = Field(0.1, gt=0, le=1)
    connectivity: Literal[4, 8] = 8
    max_plane_offset_m: float = Field(0.5, ge=0)  # |z_measurement - z_plane| above -> WARNING (still used)


class ExperimentSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ratios: tuple[float, ...] = (0.005, 0.01, 0.02, 0.05, 0.1, 0.2)
    lambdas: tuple[float, ...] = (1e-5, 1e-4, 1e-3, 1e-2, 0.1, 1.0)
    wall_modes: tuple[Literal["plain", "weak", "cut"], ...] = ("plain", "weak", "cut")
    wall_alpha: float = Field(0.1, gt=0, le=1)
    seeds: tuple[int, ...] = (0, 1, 2)
    noise_std_db: tuple[float, ...] = (0.0, 4.0)
    tx_id: str | None = None


class Issue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: str
    code: str
    message: str


class ReconstructionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "m06.v1"
    reconstruction_id: str
    building_id: str
    scene_id: str
    set_id: str
    measurements_kind: str
    measurements_source: str
    tx_id: str
    reference_simulation_id: str | None
    reference_label: str | None
    estimate_label: str = ESTIMATE_LABEL
    settings: ReconstructionSettings
    graph: dict
    measurements_used: int
    measured_nodes: int
    measurements_rejected: dict[str, int]
    measurements_off_plane: int
    unobservable_nodes: int
    solver_seconds: float
    created_utc: str
    metrics: dict = {}  # method -> {"held_out": {...}, "all": {...}}
    reference_noise_rms_db: float | None = None  # RMS of the reference's own Monte-Carlo SE on held-out nodes
    issues: list[Issue] = []
    outputs: dict[str, str] = {}


@dataclass
class ReconstructionResult:
    record: ReconstructionRecord
    out_dir: Path
    estimate: np.ndarray  # [ny, nx] dBm, NaN = not a node or unobservable


@dataclass
class _Context:
    building_id: str
    scene_id: str
    scene_dir: Path
    centers: np.ndarray
    region: np.ndarray
    z: float
    footprints: np.ndarray
    reference: np.ndarray | None  # [ny, nx] dBm of the tx
    reference_sem: np.ndarray | None
    reference_id: str | None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class ReconstructionEngine:
    def __init__(self, storage_root: str | Path = "storage"):
        self.storage_root = Path(storage_root)
        self._graphs: dict[tuple, RadioGraph] = {}

    # ------------------------------------------------------------------ context
    def context_from_simulation(self, simulation_id: str, tx_id: str) -> _Context:
        rec, arr = load_simulation(self.storage_root, simulation_id)
        if rec.status != "COMPLETED":
            raise ValueError(f"reference {simulation_id} is {rec.status}")
        tx_ids = [str(t) for t in arr["tx_ids"].tolist()]
        if tx_id not in tx_ids:
            raise ValueError(f"tx {tx_id!r} not in reference simulation {tx_ids}")
        k = tx_ids.index(tx_id)
        scene_dir = self.storage_root / rec.scene_dir
        m = read_manifest(scene_dir)
        sem = arr.get("path_gain_sem_db")
        return _Context(
            building_id=rec.building_id, scene_id=rec.scene_id, scene_dir=scene_dir,
            centers=arr["cell_centers"], region=arr["indoor"] & ~arr["obstacle"], z=rec.receiver_grid.z_m,
            footprints=wall_footprints(scene_dir, m.objects, rec.receiver_grid.z_m),
            reference=arr["received_power_dbm"][k].astype(np.float64),
            reference_sem=None if sem is None else sem[k].astype(np.float64), reference_id=simulation_id)

    def context_from_scene(self, building_id: str, scene_id: str | None) -> _Context:
        base = self.storage_root / "scenes" / building_id
        if scene_id:
            scene_dir = base / scene_id
        else:
            c = sorted(base.glob("*/scene_manifest.json"), key=lambda p: p.stat().st_mtime)
            if not c:
                raise ValueError(f"no scene for {building_id}")
            scene_dir = c[-1].parent
        m = read_manifest(scene_dir)
        masks = compute_masks(m, scene_dir)
        z = m.receiver_grid.z_m
        return _Context(building_id=building_id, scene_id=m.scene_id, scene_dir=scene_dir,
                        centers=cell_centers(m.receiver_grid), region=masks.indoor & ~masks.obstacle, z=z,
                        footprints=wall_footprints(scene_dir, m.objects, z), reference=None,
                        reference_sem=None, reference_id=None)

    def graph(self, ctx: _Context, s: ReconstructionSettings) -> RadioGraph:
        key = (ctx.scene_id, s.wall_mode, s.wall_alpha, s.connectivity)
        if key not in self._graphs:
            self._graphs[key] = build_graph(ctx.region, ctx.centers, ctx.footprints, wall_mode=s.wall_mode,
                                            alpha=s.wall_alpha, connectivity=s.connectivity)
        return self._graphs[key]

    # ------------------------------------------------------------------ mapping
    @staticmethod
    def map_to_nodes(ctx: _Context, g: RadioGraph, ms: list[Measurement], max_dz: float):
        """Measurement -> node of the grid cell containing (x, y). Returns (node_idx, values, rejected, off_plane)."""
        ny, nx = ctx.region.shape
        c = ctx.centers
        cell = float(np.hypot(*(c[0, 1, :2] - c[0, 0, :2]))) if nx > 1 else float(np.hypot(*(c[1, 0, :2] - c[0, 0, :2])))
        x0, y0 = c[0, 0, 0] - cell / 2, c[0, 0, 1] - cell / 2
        lut = g.node_of_cell()
        idx, vals = [], []
        rejected = {"outside_grid": 0, "outdoor_or_obstacle_cell": 0}
        off = 0
        for m in ms:
            ix, iy = int(np.floor((m.x_m - x0) / cell)), int(np.floor((m.y_m - y0) / cell))
            if not (0 <= ix < nx and 0 <= iy < ny):
                rejected["outside_grid"] += 1
                continue
            node = lut[iy * nx + ix]
            if node < 0:
                rejected["outdoor_or_obstacle_cell"] += 1
                continue
            if abs(m.z_m - ctx.z) > max_dz:
                off += 1
            idx.append(int(node))
            vals.append(m.rss_dbm)
        return np.asarray(idx, dtype=np.int64), np.asarray(vals, dtype=np.float64), rejected, off

    # ------------------------------------------------------------------ core
    def reconstruct(self, ctx: _Context, s: ReconstructionSettings, ms: list[Measurement]):
        g = self.graph(ctx, s)
        idx, vals, rejected, off = self.map_to_nodes(ctx, g, ms, s.max_plane_offset_m)
        t0 = time.perf_counter()
        x = laplacian_reconstruct(g, idx, vals, s.lam)
        secs = time.perf_counter() - t0
        return g, idx, vals, rejected, off, x, secs

    def evaluate(self, ctx: _Context, g: RadioGraph, idx: np.ndarray, vals: np.ndarray, x: np.ndarray) -> tuple[dict, float | None]:
        ref = ctx.reference.ravel()[g.node_cells]
        measured = np.zeros(g.n_nodes, bool)
        measured[idx] = True
        held = ~measured
        out = {}
        for name, est in (("graph_laplacian", x), ("nearest_measurement", nearest_measurement(g, idx, vals)),
                          ("global_mean", global_mean(g, idx, vals))):
            out[name] = {"held_out": error_metrics(est, ref, held), "all": error_metrics(est, ref, np.ones_like(held))}
        noise = None
        if ctx.reference_sem is not None:
            se = ctx.reference_sem.ravel()[g.node_cells][held]
            se = se[np.isfinite(se)]
            noise = float(np.sqrt(np.mean(se**2))) if se.size else None
        return out, noise

    # ------------------------------------------------------------------ public: one reconstruction
    def run(self, set_id: str, settings: ReconstructionSettings | None = None,
            reference_simulation_id: str | None = None, scene_id: str | None = None) -> ReconstructionResult:
        s = settings or ReconstructionSettings()
        mset, ms = load_set(self.storage_root, set_id)
        ref_id = reference_simulation_id or (mset.provenance.get("simulation_id") if mset.kind == "simulated" else None)
        ctx = self.context_from_simulation(ref_id, mset.tx_id) if ref_id else self.context_from_scene(mset.building_id, scene_id)
        issues: list[Issue] = []
        sc = read_manifest(ctx.scene_dir)
        if abs(sc.frequency_hz - mset.frequency_hz) > 1e-6 * sc.frequency_hz:
            raise ValueError(f"measurement frequency {mset.frequency_hz} Hz != scene {sc.frequency_hz} Hz")
        if mset.building_id != ctx.building_id:
            raise ValueError(f"measurement set is for {mset.building_id}, scene for {ctx.building_id}")
        g, idx, vals, rejected, off, x, secs = self.reconstruct(ctx, s, ms)
        unobs = int(np.isnan(x).sum())
        if sum(rejected.values()):
            issues.append(Issue(severity="WARNING", code="MEASUREMENTS_NOT_ON_GRAPH",
                                message=f"{sum(rejected.values())} measurements not on an indoor graph node: {rejected}"))
        if off:
            issues.append(Issue(severity="WARNING", code="MEASUREMENTS_OFF_PLANE",
                                message=f"{off} measurements more than {s.max_plane_offset_m} m from the plane z={ctx.z}"))
        if unobs:
            issues.append(Issue(severity="WARNING", code="UNOBSERVABLE_NODES",
                                message=f"{unobs}/{g.n_nodes} nodes are in graph components without any measurement "
                                "(insufficient measurements): left as NaN, no value invented"))
        if mset.kind == "simulated":
            issues.append(Issue(severity="INFO", code="SIMULATED_MEASUREMENTS",
                                message=f"input values are SIMULATED (sampled from {mset.source}), not measurements"))
        metrics, noise = ({}, None)
        if ctx.reference is not None:
            metrics, noise = self.evaluate(ctx, g, idx, vals, x)
        rid = "rec_" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") + "_" + hashlib.sha256(
            f"{set_id}{s.model_dump_json()}{ref_id}".encode()).hexdigest()[:8]
        est = np.full(ctx.region.size, np.nan)
        est[g.node_cells] = x
        est = est.reshape(ctx.region.shape)
        rec = ReconstructionRecord(
            reconstruction_id=rid, building_id=ctx.building_id, scene_id=ctx.scene_id, set_id=set_id,
            measurements_kind=mset.kind, measurements_source=mset.source, tx_id=mset.tx_id,
            reference_simulation_id=ref_id, reference_label=REFERENCE_LABEL if ref_id else None, settings=s,
            graph=g.stats(), measurements_used=int(len(idx)), measured_nodes=int(len(np.unique(idx))),
            measurements_rejected=rejected, measurements_off_plane=off, unobservable_nodes=unobs,
            solver_seconds=round(secs, 4), created_utc=_now(), metrics=metrics, reference_noise_rms_db=noise,
            issues=issues)
        d = self.storage_root / "reconstructions" / ctx.building_id / rid
        d.mkdir(parents=True)
        measured = np.zeros(ctx.region.size, bool)
        measured[g.node_cells[np.unique(idx)]] = True
        np.savez_compressed(d / "estimate.npz", estimate_dbm=est, measured=measured.reshape(ctx.region.shape),
                            region=ctx.region, cell_centers=ctx.centers, graph_edges=g.edges,
                            graph_weights=g.weights, graph_node_cells=g.node_cells)
        outputs = {"estimate": "estimate.npz", "report": "report.md"}
        if _png(d / "reconstruction.png", ctx, est, measured.reshape(ctx.region.shape), rec):
            outputs["png"] = "reconstruction.png"
        rec = rec.model_copy(update={"outputs": outputs})
        (d / "reconstruction.json").write_text(rec.model_dump_json(indent=2), encoding="utf-8")
        (d / "report.md").write_text(render_report(rec), encoding="utf-8")
        return ReconstructionResult(record=rec, out_dir=d, estimate=est)

    # ------------------------------------------------------------------ public: experiment
    def experiment(self, simulation_id: str, es: ExperimentSettings | None = None) -> tuple[list[dict], Path]:
        """Error vs measurement density x lambda x wall mode x noise, averaged over seeds (nothing stored
        per draw; one results table + report + plot per experiment)."""
        es = es or ExperimentSettings()
        rec, arr = load_simulation(self.storage_root, simulation_id)
        tx_id = es.tx_id or str(arr["tx_ids"][0])
        ctx = self.context_from_simulation(simulation_id, tx_id)
        rows = []
        t_start = time.perf_counter()
        for noise in es.noise_std_db:
            for ratio in es.ratios:
                for seed in es.seeds:
                    _, ms = sample_from_simulation(self.storage_root, simulation_id, ratio=ratio, seed=seed,
                                                   noise_std_db=noise, tx_id=tx_id, save=False)
                    draw = []  # all (mode, lambda) estimates of this draw: same nodes, different edges
                    for mode in es.wall_modes:
                        for lam in es.lambdas:
                            s = ReconstructionSettings(lam=lam, wall_mode=mode, wall_alpha=es.wall_alpha)
                            g, idx, vals, _, _, x, secs = self.reconstruct(ctx, s, ms)
                            met, noise_rms = self.evaluate(ctx, g, idx, vals, x)
                            rows.append({"noise_std_db": noise, "ratio": ratio, "seed": seed, "wall_mode": mode,
                                         "lambda": lam, "n_measurements": len(ms), "solver_seconds": secs,
                                         "unobservable_nodes": int(np.isnan(x).sum()), "nodes": g.n_nodes,
                                         "reference_noise_rms_db": noise_rms,
                                         **{f"{m}_{k}": v for m, r in met.items() for k, v in r["held_out"].items()
                                            if k in ("rmse_db", "mae_db", "bias_db", "abs_p90_db", "coverage")}})
                            draw.append((len(rows) - 1, x))
                    # Fair comparison: every (mode, lambda) and the baselines on the SAME held-out nodes,
                    # i.e. those every estimate of this draw covers (cut leaves unmeasured rooms out).
                    ref = ctx.reference.ravel()[g.node_cells]
                    common = np.ones(g.n_nodes, bool)
                    common[idx] = False
                    for _, x in draw:
                        common &= np.isfinite(x)
                    base = {"nearest_measurement": nearest_measurement(g, idx, vals), "global_mean": global_mean(g, idx, vals)}
                    base_m = {k: error_metrics(v, ref, common) for k, v in base.items()}
                    for ri, x in draw:
                        e = error_metrics(x, ref, common)
                        rows[ri]["common_nodes"] = int(common.sum())
                        rows[ri]["graph_laplacian_common_rmse_db"] = e.get("rmse_db")
                        for k, m in base_m.items():
                            rows[ri][f"{k}_common_rmse_db"] = m.get("rmse_db")
        agg = aggregate_rows(rows)
        eid = f"exp_{datetime.now(UTC):%Y%m%dT%H%M%S}"
        d = self.storage_root / "reconstructions" / ctx.building_id / "experiments" / eid
        d.mkdir(parents=True)
        meta = {"experiment_id": eid, "reference_simulation_id": simulation_id, "reference_label": REFERENCE_LABEL,
                "measurements_label": "SIMULATED (sampled from the reference, optionally with Gaussian noise)",
                "settings": es.model_dump(), "graph": {m: self.graph(ctx, ReconstructionSettings(
                    wall_mode=m, wall_alpha=es.wall_alpha)).stats() for m in es.wall_modes},
                "seconds": round(time.perf_counter() - t_start, 2), "created_utc": _now()}
        (d / "experiment.json").write_text(json.dumps({**meta, "summary": agg, "rows": rows}, indent=2,
                                                      default=float), encoding="utf-8")
        _write_csv(d / "summary.csv", agg)
        (d / "report.md").write_text(render_experiment(meta, agg), encoding="utf-8")
        _plot_experiment(d / "rmse_vs_density.png", agg, es)
        return agg, d


# ---------------------------------------------------------------------- aggregation / reports
def aggregate_rows(rows: list[dict]) -> list[dict]:
    keys = sorted({(r["noise_std_db"], r["ratio"], r["wall_mode"], r["lambda"]) for r in rows})
    out = []
    for k in keys:
        grp = [r for r in rows if (r["noise_std_db"], r["ratio"], r["wall_mode"], r["lambda"]) == k]
        row = {"noise_std_db": k[0], "ratio": k[1], "wall_mode": k[2], "lambda": k[3], "seeds": len(grp),
               "n_measurements": grp[0]["n_measurements"], "nodes": grp[0]["nodes"],
               "reference_noise_rms_db": grp[0]["reference_noise_rms_db"]}
        for f in grp[0]:
            if f.endswith(("_rmse_db", "_mae_db", "_bias_db", "_abs_p90_db", "_coverage")) or f in (
                    "solver_seconds", "unobservable_nodes", "common_nodes"):
                v = np.array([g[f] for g in grp if g.get(f) is not None], dtype=float)
                row[f] = float(v.mean()) if v.size else None
                if f.endswith("_rmse_db") and v.size > 1:
                    row[f + "_std"] = float(v.std(ddof=1))
        out.append(row)
    return out


def best_rows(agg: list[dict]) -> list[dict]:
    """Per (noise, ratio): the (wall_mode, lambda) with the lowest graph RMSE."""
    best = {}
    for r in agg:
        k = (r["noise_std_db"], r["ratio"])
        v = r.get("graph_laplacian_rmse_db")
        if v is not None and (k not in best or v < best[k]["graph_laplacian_rmse_db"]):
            best[k] = r
    return [best[k] for k in sorted(best)]


def _f(v, nd=2):
    return "-" if v is None else f"{v:.{nd}f}"


def render_experiment(meta: dict, agg: list[dict]) -> str:
    L = [f"# M06 reconstruction experiment {meta['experiment_id']}", "",
         f"- Reference: `{meta['reference_simulation_id']}` - {meta['reference_label']}",
         f"- Measurements: {meta['measurements_label']}",
         "- Graph: " + "; ".join(f"{m}: {s['nodes']} nodes, {s['edges']} edges, {s['components']} components, "
                                    f"{s['wall_crossing_edges_kept']} wall edges kept, {s['wall_crossing_edges_removed']} removed"
                                    for m, s in meta["graph"].items()),
         f"- Runtime {meta['seconds']} s. Errors on HELD-OUT nodes (not measured), dB, mean over seeds.", "",
         "## Best setting per density (graph Laplacian) vs baselines", "",
         "| noise (dB) | ratio | n meas. | best wall mode | best lambda | RMSE graph | +-std | RMSE nearest | RMSE mean "
         "| MAE graph | bias graph | coverage | ref. noise RMS |",
         "|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in best_rows(agg):
        L.append(f"| {r['noise_std_db']:g} | {r['ratio']:g} | {r['n_measurements']} | {r['wall_mode']} | {r['lambda']:g} | "
                 f"{_f(r.get('graph_laplacian_rmse_db'))} | {_f(r.get('graph_laplacian_rmse_db_std'))} | "
                 f"{_f(r.get('nearest_measurement_rmse_db'))} | {_f(r.get('global_mean_rmse_db'))} | "
                 f"{_f(r.get('graph_laplacian_mae_db'))} | {_f(r.get('graph_laplacian_bias_db'))} | "
                 f"{_f(r.get('graph_laplacian_coverage'), 3)} | {_f(r.get('reference_noise_rms_db'), 3)} |")
    lams = sorted({r["lambda"] for r in agg})
    edge = sorted({r["lambda"] for r in best_rows(agg)} & {lams[0], lams[-1]}) if len(lams) > 1 else []
    if edge:
        # At the LOWER edge the estimator tends to harmonic interpolation of the data; if the two smallest
        # lambdas give the same error, that limit is reached and a smaller lambda cannot change anything.
        def _gap(lo, nxt):
            gaps = []
            for k in {(r["noise_std_db"], r["ratio"], r["wall_mode"]) for r in agg}:
                a = [r["graph_laplacian_rmse_db"] for r in agg if (r["noise_std_db"], r["ratio"], r["wall_mode"]) == k
                     and r["lambda"] == lo and r.get("graph_laplacian_rmse_db") is not None]
                b = [r["graph_laplacian_rmse_db"] for r in agg if (r["noise_std_db"], r["ratio"], r["wall_mode"]) == k
                     and r["lambda"] == nxt and r.get("graph_laplacian_rmse_db") is not None]
                if a and b:
                    gaps.append(abs(a[0] - b[0]))
            return max(gaps) if gaps else None

        gap = _gap(lams[0], lams[1]) if lams[0] in edge else None
        if edge == [lams[0]] and gap is not None and gap < 0.05:
            L += ["", f"Note - best lambda at the lower edge ({lams[0]:g}) but lambda {lams[0]:g} and {lams[1]:g} differ by "
                  f"at most {gap:.3f} dB: the lambda -> 0 limit (interpolation of the measurements) is reached; a smaller "
                  "lambda cannot improve the result."]
        else:
            L += ["", f"**WARNING - best lambda at the edge of the tested range ({', '.join(f'{v:g}' for v in edge)}):** "
                  f"the optimum may lie outside [{lams[0]:g}, {lams[-1]:g}]; widen `lambdas` before concluding."]
    L += ["", "## Fair wall-mode comparison on COMMON held-out nodes (estimated by every mode), best lambda per mode",
          "", "| noise | ratio | common nodes | " + " | ".join(meta["graph"].keys()) + " | nearest | mean |",
          "|---:|---:|---:|" + "---:|" * (len(meta["graph"]) + 2)]
    for k in sorted({(r["noise_std_db"], r["ratio"]) for r in agg}):
        grp = [r for r in agg if (r["noise_std_db"], r["ratio"]) == k]
        cells = []
        for m in meta["graph"]:
            vals = [r["graph_laplacian_common_rmse_db"] for r in grp if r["wall_mode"] == m
                    and r.get("graph_laplacian_common_rmse_db") is not None]
            cells.append(_f(min(vals)) if vals else "-")
        L.append(f"| {k[0]:g} | {k[1]:g} | {int(grp[0].get('common_nodes') or 0)} | " + " | ".join(cells) +
                 f" | {_f(grp[0].get('nearest_measurement_common_rmse_db'))} | {_f(grp[0].get('global_mean_common_rmse_db'))} |")
    L += ["", "## Wall mode comparison on each mode's own covered nodes (lambda = best per mode), RMSE graph (dB)", "",
          "| noise | ratio | " + " | ".join(meta["graph"].keys()) + " |", "|---:|---:|" + "---:|" * len(meta["graph"])]
    for k in sorted({(r["noise_std_db"], r["ratio"]) for r in agg}):
        cells = []
        for m in meta["graph"]:
            vals = [r["graph_laplacian_rmse_db"] for r in agg if (r["noise_std_db"], r["ratio"], r["wall_mode"]) == (*k, m)
                    and r.get("graph_laplacian_rmse_db") is not None]
            cells.append(_f(min(vals)) if vals else "-")
        L.append(f"| {k[0]:g} | {k[1]:g} | " + " | ".join(cells) + " |")
    L += ["", "Coverage = share of held-out nodes with an estimate (cut mode leaves rooms without measurements "
          "unobservable). Errors are vs a SIMULATED reference; they say nothing about real-world accuracy.", ""]
    return "\n".join(L)


def render_report(r: ReconstructionRecord) -> str:
    L = [f"# M06 reconstruction {r.reconstruction_id}", "",
         f"- Building `{r.building_id}`, scene `{r.scene_id}`, TX `{r.tx_id}`",
         f"- Measurements `{r.set_id}`: **{r.measurements_kind.upper()}** ({r.measurements_source}); "
         f"{r.measurements_used} used on {r.measured_nodes} nodes; rejected {r.measurements_rejected}; "
         f"off-plane {r.measurements_off_plane}",
         f"- Estimate: {r.estimate_label}",
         f"- Reference: {r.reference_simulation_id or 'none (no evaluation)'}" +
         (f" - {r.reference_label}" if r.reference_label else ""),
         f"- Settings: lambda={r.settings.lam}, wall_mode={r.settings.wall_mode} (alpha {r.settings.wall_alpha}), "
         f"connectivity={r.settings.connectivity}",
         f"- Graph: {r.graph}", f"- Unobservable nodes: {r.unobservable_nodes} | solver {r.solver_seconds} s", ""]
    if r.metrics:
        L += ["## Errors (dB)", "", "| method | set | n | coverage | RMSE | MAE | bias | p90 |abs| |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
        for m, sets in r.metrics.items():
            for sname, e in sets.items():
                L.append(f"| {m} | {sname} | {e.get('n')} | {_f(e.get('coverage'), 3)} | {_f(e.get('rmse_db'))} | "
                         f"{_f(e.get('mae_db'))} | {_f(e.get('bias_db'))} | {_f(e.get('abs_p90_db'))} |")
        L.append(f"\nReference Monte-Carlo noise (RMS SE, held-out nodes): {_f(r.reference_noise_rms_db, 3)} dB")
    if r.issues:
        L += ["", "## Issues", "", *[f"- **{i.severity}** `{i.code}`: {i.message}" for i in r.issues]]
    return "\n".join(L) + "\n"


def _write_csv(path: Path, rows: list[dict]) -> None:
    import csv

    keys = sorted({k for r in rows for k in r})
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)


def _png(path: Path, ctx: _Context, est: np.ndarray, measured: np.ndarray, rec: ReconstructionRecord) -> bool:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:  # noqa: BLE001
        return False
    c = ctx.centers
    ext = [c[0, 0, 0], c[0, -1, 0], c[0, 0, 1], c[-1, 0, 1]]
    panels = [("RECONSTRUCTED ESTIMATE (dBm)", est)]
    if ctx.reference is not None:
        ref = np.where(ctx.region, ctx.reference, np.nan)
        panels = [("SIMULATED reference (dBm)", ref), *panels, ("|estimate - reference| (dB)", np.abs(est - ref))]
    fig, axes = plt.subplots(1, len(panels), figsize=(6 * len(panels), 5), dpi=100)
    axes = np.atleast_1d(axes)
    fin = est[np.isfinite(est)]
    for ax, (title, img) in zip(axes, panels, strict=True):
        kw = {"cmap": "magma", "vmin": 0, "vmax": 15} if title.startswith("|") else \
             {"cmap": "viridis", "vmin": float(np.percentile(fin, 2)) if fin.size else None,
              "vmax": float(np.percentile(fin, 98)) if fin.size else None}
        im = ax.imshow(img, origin="lower", extent=ext, **kw)
        if not title.startswith("|"):
            yy, xx = np.nonzero(measured)
            ax.plot(c[yy, xx, 0], c[yy, xx, 1], "w.", ms=2)
        ax.set_title(title, fontsize=9)
        fig.colorbar(im, ax=ax, shrink=0.8)
    fig.suptitle(f"{rec.reconstruction_id} - {rec.measurements_kind.upper()} measurements ({rec.measured_nodes} nodes)",
                 fontsize=9)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return True


def _plot_experiment(path: Path, agg: list[dict], es: ExperimentSettings) -> bool:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:  # noqa: BLE001
        return False
    fig, axes = plt.subplots(1, len(es.noise_std_db), figsize=(6 * len(es.noise_std_db), 4.5), dpi=100, squeeze=False)
    for ax, noise in zip(axes[0], es.noise_std_db, strict=True):
        for mode in es.wall_modes:
            pts = []
            for ratio in es.ratios:
                v = [r["graph_laplacian_rmse_db"] for r in agg if r["noise_std_db"] == noise and r["ratio"] == ratio
                     and r["wall_mode"] == mode and r.get("graph_laplacian_rmse_db") is not None]
                if v:
                    pts.append((ratio, min(v)))
            if pts:
                ax.plot(*zip(*pts, strict=True), "o-", label=f"graph, {mode} (best lambda)")
        for base, style in (("nearest_measurement", "k--"), ("global_mean", "k:")):
            pts = [(ratio, next((r[f"{base}_rmse_db"] for r in agg if r["noise_std_db"] == noise and r["ratio"] == ratio), None))
                   for ratio in es.ratios]
            pts = [p for p in pts if p[1] is not None]
            if pts:
                ax.plot(*zip(*pts, strict=True), style, label=base.replace("_", " "))
        ax.set_xscale("log")
        ax.set_xlabel("measured share of indoor cells")
        ax.set_ylabel("RMSE on held-out cells (dB)")
        ax.set_title(f"noise {noise:g} dB - vs SIMULATED reference", fontsize=9)
        ax.grid(True, which="both", alpha=0.3)
        ax.legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return True
