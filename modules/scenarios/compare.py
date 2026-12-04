"""M07 before/after comparison of two M05 simulations (e.g. baseline vs door open).

A comparison is refused (ScenarioComparisonError) unless both runs used the same backend variant,
frequency, transmitters, antenna arrays, effective ray-tracing settings, seeds, receiver grid and radio
material parameters: only the scenario geometry may differ. Everything else would make the
difference map meaningless.

Region: cells indoor and not inside a closed solid in EITHER scene (a new partition's own cells are
excluded on both sides). Uncertainty: per-cell Monte-Carlo standard errors of the two runs combined as
if independent, sqrt(se_a^2 + se_b^2). Both runs use the same seeds, so their errors are positively
correlated and this combination is conservative (overestimates the noise of the difference).

Output: storage/comparisons/<building_id>/<comparison_id>/{comparison.json, delta.npz, report.md,
delta.png}. Results are SIMULATED (assumed materials), never measurements.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from pydantic import BaseModel, ConfigDict

from modules.radio import storage as rst
from modules.radio.metrics import best_sem_db
from modules.scene.ply_io import PlyError, read_ply
from modules.scene.receiver_grid import cell_centers
from modules.scene.sionna_loader import read_manifest
from modules.scene.storeys import load_element_names

from .manager import same_grid

DATA_KIND = "SIMULATED difference (Sionna RT, assumed materials) - not a measurement"
TEST_KIND = "TEST-ONLY difference (stand-in solver) - not a radio simulation"
SIGNIFICANCE_LEVEL = 0.95  # two-sided


def significance_factor(n_a: int, n_b: int) -> tuple[float, int]:
    """Student-t factor for a difference of two means of n_a and n_b repeats (df = n_a + n_b - 2).

    With 5 + 5 repeats this is 2.31 instead of the normal 1.96/2.0: few repeats estimate the SE poorly."""
    df = max(1, int(n_a) + int(n_b) - 2)
    try:
        from scipy.stats import t

        return float(t.ppf(0.5 + SIGNIFICANCE_LEVEL / 2, df)), df
    except ImportError:  # scipy comes with sionna-rt; fallback keeps the module importable
        return {1: 12.71, 2: 4.30, 3: 3.18, 4: 2.78, 5: 2.57, 6: 2.45, 7: 2.36, 8: 2.31}.get(
            df, 2.0
        ), df


class ScenarioComparisonError(ValueError):
    def __init__(self, failed: dict[str, str]):
        self.failed = failed
        super().__init__(
            "incompatible simulations: " + "; ".join(f"{k}: {v}" for k, v in failed.items())
        )


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SideInfo(_M):
    simulation_id: str
    scenario_id: str
    scene_id: str
    variant: str | None
    geometry_sha256: str
    repeats: int


class DeltaStats(_M):
    n: int
    median: float | None
    mean: float | None
    p5: float | None
    p95: float | None
    min: float | None
    max: float | None


class SpaceDelta(_M):
    global_id: str
    name: str | None
    long_name: str | None = None
    cells_improved: int = 0
    cells_degraded: int = 0
    cells: int
    median_db: float | None
    p10_db: float | None
    p90_db: float | None
    significant_fraction: float | None


class ComparisonRecord(_M):
    schema_version: str = "m07c.v1"
    comparison_id: str
    created_utc: str
    data_kind: str = DATA_KIND
    building_id: str
    before: SideInfo
    after: SideInfo
    checks: dict[str, str]  # PASS / INFO messages (failures raise)
    region_cells: int
    cells_both_signal: int
    cells_signal_lost: int
    cells_signal_gained: int
    delta_db: DeltaStats  # after - before, best received power, region cells with signal in both
    min_change_db: float
    cells_improved: int  # delta > max(min_change, k SE)
    cells_degraded: int
    uncertainty_available: bool
    combined_se_db_median: float | None
    cells_significant: int | None  # |delta| > k SE_combined (k = significance_factor)
    significance_factor: float | None = None
    significance_df: int | None = None
    # improved cells whose AFTER value is still below the lowest coverage threshold (coverage unchanged)
    cells_improved_still_uncovered: int = 0
    coverage_before: dict[str, float]
    coverage_after: dict[str, float]
    coverage_change_points: dict[str, float]
    per_space: list[SpaceDelta]
    changed_region_bbox: (
        tuple[float, float, float, float] | None
    )  # xmin, ymin, xmax, ymax (significant)
    scenario_changes: dict = {}
    notes: list[str] = []


def _side(rec, arrays) -> SideInfo:
    return SideInfo(
        simulation_id=rec.simulation_id,
        scenario_id=rec.scenario_id,
        scene_id=rec.scene_id,
        variant=rec.variant,
        geometry_sha256=rec.scene_geometry_sha256,
        repeats=len(rec.seeds),
    )


def check_compatibility(a, b) -> tuple[dict[str, str], dict[str, str]]:
    """Returns (passed, failed) - name -> message."""
    ok, bad = {}, {}

    def chk(name, cond, msg_fail, msg_ok="PASS"):
        (ok if cond else bad)[name] = msg_ok if cond else msg_fail

    chk("same_building", a.building_id == b.building_id, f"{a.building_id} vs {b.building_id}")
    chk("both_completed", a.status == b.status == "COMPLETED", f"{a.status} / {b.status}")
    chk(
        "same_backend_variant",
        a.variant is not None and a.variant == b.variant,
        f"{a.variant} vs {b.variant} - re-run both on the same backend",
    )
    chk("same_frequency", a.frequency_hz == b.frequency_hz, f"{a.frequency_hz} vs {b.frequency_hz}")
    ta = [t.model_dump(mode="json") for t in a.transmitters]
    tb = [t.model_dump(mode="json") for t in b.transmitters]
    chk("same_transmitters", ta == tb, "transmitter ids/positions/powers differ")
    chk(
        "same_antenna_arrays",
        a.tx_array == b.tx_array and a.rx_array == b.rx_array,
        "arrays differ",
    )
    chk(
        "same_ray_tracing",
        a.ray_tracing == b.ray_tracing,
        f"{a.ray_tracing.model_dump()} vs {b.ray_tracing.model_dump()}",
    )
    chk("same_seeds", list(a.seeds) == list(b.seeds), f"{a.seeds} vs {b.seeds}")
    chk(
        "same_receiver_grid",
        same_grid(a.receiver_grid, b.receiver_grid),
        "receiver grids differ - build the modified scene with the reference grid (M07 pins it)",
    )
    ma = {m.material_id: (m.itu_type, m.thickness_m, m.wall_model) for m in a.radio_materials}
    mb = {m.material_id: (m.itu_type, m.thickness_m, m.wall_model) for m in b.radio_materials}
    diff = [k for k in set(ma) & set(mb) if ma[k] != mb[k]]
    models = {m.wall_model for m in [*a.radio_materials, *b.radio_materials]}
    chk(
        "same_radio_material_parameters",
        not diff and len(models) <= 1,
        f"materials {diff} / wall models {sorted(models)} differ",
    )
    chk(
        "same_thresholds",
        list(a.settings.coverage_thresholds_dbm) == list(b.settings.coverage_thresholds_dbm),
        "coverage thresholds differ",
    )
    return ok, bad


def _stats(v: np.ndarray) -> DeltaStats:
    v = v[np.isfinite(v)]
    if not v.size:
        return DeltaStats(n=0, median=None, mean=None, p5=None, p95=None, min=None, max=None)
    r = lambda x: round(float(x), 4)  # noqa: E731
    return DeltaStats(
        n=int(v.size),
        median=r(np.median(v)),
        mean=r(v.mean()),
        p5=r(np.percentile(v, 5)),
        p95=r(np.percentile(v, 95)),
        min=r(v.min()),
        max=r(v.max()),
    )


def _best(arrays) -> tuple[np.ndarray, np.ndarray | None]:
    prx = np.asarray(arrays["received_power_dbm"], dtype=np.float64)
    best = np.max(prx, axis=0)
    sem = arrays.get("path_gain_sem_db")
    bsem = best_sem_db(prx, np.asarray(sem, dtype=np.float64)) if sem is not None else None
    return best, bsem


def _long_names(storage_root: Path, building_id: str) -> dict[str, str]:
    p = storage_root / "bim" / building_id / "building.json"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {
        e["global_id"]: e["long_name"]
        for e in doc.get("elements", [])
        if isinstance(e, dict) and e.get("global_id") and isinstance(e.get("long_name"), str)
    }


def space_label(s: SpaceDelta) -> str:
    return " ".join(x for x in (s.name, s.long_name) if x) or s.global_id


def _spaces(storage_root: Path, rec) -> list[tuple[str, np.ndarray]]:
    """(GlobalId, cell mask) for every M02 space volume crossing the receiver plane."""
    from modules.spatial.geom import points_in_mesh

    scene_dir = storage_root / rec.scene_dir
    manifest = read_manifest(scene_dir)
    gdir = (scene_dir / manifest.geometry_dir).resolve()
    try:
        doc = json.loads((gdir / "geometry.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    pts = cell_centers(rec.receiver_grid).reshape(-1, 3)
    shape = (rec.receiver_grid.n_cells_y, rec.receiver_grid.n_cells_x)
    z = rec.receiver_grid.z_m
    out = []
    for r in doc.get("meshes", []):
        if r.get("role") != "volume" or not r.get("mesh_file") or not r.get("global_id"):
            continue
        lo, hi = r.get("bbox_min_m"), r.get("bbox_max_m")
        if not (lo and hi and lo[2] <= z <= hi[2]):
            continue
        sel = np.all((pts[:, :2] >= lo[:2]) & (pts[:, :2] <= hi[:2]), axis=1)
        if not sel.any():
            continue
        try:
            m = read_ply(gdir / r["mesh_file"])
        except (PlyError, OSError):
            continue
        inside = np.zeros(len(pts), dtype=bool)
        inside[sel] = points_in_mesh(pts[sel], m.vertices, m.faces)
        if inside.any():
            out.append((r["global_id"], inside.reshape(shape)))
    return out


def compare_simulations(
    storage_root: str | Path,
    before_id: str,
    after_id: str,
    min_change_db: float = 1.0,
    scenario_changes: dict | None = None,
    save: bool = True,
) -> tuple[ComparisonRecord, dict[str, np.ndarray], Path | None]:
    storage_root = Path(storage_root)
    ra, aa = rst.load_simulation(storage_root, before_id)
    rb, ab = rst.load_simulation(storage_root, after_id)
    passed, failed = check_compatibility(ra, rb)
    if failed:
        raise ScenarioComparisonError(failed)
    notes = []
    if ra.scene_id == rb.scene_id:
        passed["same_scene"] = (
            "INFO: identical scenes - the difference is Monte-Carlo/implementation noise only"
        )
    test_only = "TEST-ONLY" in str(ra.variant)
    if test_only:
        notes.append("TEST-ONLY solver: not a radio simulation")
    for k in ("indoor", "obstacle", "received_power_dbm"):
        if k not in aa or k not in ab:
            raise ScenarioComparisonError({"arrays": f"{k} missing in a simulation radiomap.npz"})

    best_a, se_a = _best(aa)
    best_b, se_b = _best(ab)
    region = (
        aa["indoor"].astype(bool)
        & ab["indoor"].astype(bool)
        & ~aa["obstacle"].astype(bool)
        & ~ab["obstacle"].astype(bool)
    )
    fa, fb = np.isfinite(best_a), np.isfinite(best_b)
    both = region & fa & fb
    delta = np.full(best_a.shape, np.nan)
    delta[both] = best_b[both] - best_a[both]
    unc = se_a is not None and se_b is not None
    se = np.full(best_a.shape, np.nan)
    if unc:
        se[both] = np.sqrt(se_a[both] ** 2 + se_b[both] ** 2)
    se_ok = both & np.isfinite(se)
    k_sig, df_sig = significance_factor(len(ra.seeds), len(rb.seeds))
    thr = np.where(se_ok, np.maximum(min_change_db, k_sig * np.nan_to_num(se)), min_change_db)
    improved = both & (delta > thr)
    degraded = both & (delta < -thr)
    significant = (
        se_ok & (np.abs(np.nan_to_num(delta)) > k_sig * np.nan_to_num(se)) if unc else None
    )

    th = list(ra.settings.coverage_thresholds_dbm)
    n_reg = int(region.sum())
    cov_a = {
        str(int(t) if float(t).is_integer() else t): float(
            np.sum(region & fa & (best_a >= t)) / n_reg
        )
        if n_reg
        else 0.0
        for t in th
    }
    cov_b = {
        str(int(t) if float(t).is_integer() else t): float(
            np.sum(region & fb & (best_b >= t)) / n_reg
        )
        if n_reg
        else 0.0
        for t in th
    }
    cov_d = {k: round(100 * (cov_b[k] - cov_a[k]), 3) for k in cov_a}

    names = load_element_names(storage_root, ra.building_id)
    long_names = _long_names(storage_root, ra.building_id)
    lowest = min(th) if th else -np.inf
    still_uncovered = improved & (best_b < lowest)
    per_space = []
    for gid, mask in _spaces(storage_root, rb):
        cells = mask & both
        if not cells.any():
            continue
        d = delta[cells]
        per_space.append(
            SpaceDelta(
                global_id=gid,
                name=names.get(gid),
                long_name=long_names.get(gid),
                cells=int(cells.sum()),
                cells_improved=int(np.sum(improved & mask)),
                cells_degraded=int(np.sum(degraded & mask)),
                median_db=round(float(np.median(d)), 4),
                p10_db=round(float(np.percentile(d, 10)), 4),
                p90_db=round(float(np.percentile(d, 90)), 4),
                significant_fraction=(
                    round(float(np.mean(significant[cells])), 4)
                    if significant is not None
                    else None
                ),
            )
        )
    per_space.sort(key=lambda s: -abs(s.median_db or 0.0))

    bbox = None
    mark = significant if significant is not None else (improved | degraded)
    if mark is not None and mark.any():
        c = cell_centers(ra.receiver_grid)[mark]
        h = ra.receiver_grid.cell_size[0] / 2
        bbox = (
            round(float(c[:, 0].min() - h), 3),
            round(float(c[:, 1].min() - h), 3),
            round(float(c[:, 0].max() + h), 3),
            round(float(c[:, 1].max() + h), 3),
        )

    created = datetime.now(UTC)
    cid = "cmp_{:%Y%m%dT%H%M%S%f}_{}".format(
        created, hashlib.sha256(f"{before_id}|{after_id}".encode()).hexdigest()[:8]
    )
    rec = ComparisonRecord(
        comparison_id=cid,
        created_utc=created.isoformat(timespec="seconds"),
        building_id=ra.building_id,
        data_kind=TEST_KIND if test_only else DATA_KIND,
        before=_side(ra, aa),
        after=_side(rb, ab),
        checks=passed,
        region_cells=n_reg,
        cells_both_signal=int(both.sum()),
        cells_signal_lost=int(np.sum(region & fa & ~fb)),
        cells_signal_gained=int(np.sum(region & ~fa & fb)),
        delta_db=_stats(delta[both]),
        min_change_db=min_change_db,
        cells_improved=int(improved.sum()),
        cells_degraded=int(degraded.sum()),
        uncertainty_available=bool(unc),
        combined_se_db_median=(
            round(float(np.median(se[se_ok])), 4) if unc and se_ok.any() else None
        ),
        cells_significant=(int(significant.sum()) if significant is not None else None),
        significance_factor=round(k_sig, 4) if unc else None,
        significance_df=df_sig if unc else None,
        cells_improved_still_uncovered=int(still_uncovered.sum()),
        coverage_before=cov_a,
        coverage_after=cov_b,
        coverage_change_points=cov_d,
        per_space=per_space,
        changed_region_bbox=bbox,
        scenario_changes=scenario_changes or {},
        notes=notes
        + (
            []
            if unc
            else [
                "single-repeat simulation(s): no Monte-Carlo uncertainty; use "
                "repeats >= 3 to separate real changes from noise"
            ]
        ),
    )
    arrays = {
        "delta_db": delta.astype(np.float32),
        "combined_se_db": se.astype(np.float32),
        "region": region,
        "both_signal": both,
        "before_best_dbm": best_a.astype(np.float32),
        "after_best_dbm": best_b.astype(np.float32),
        "cell_centers": cell_centers(ra.receiver_grid),
    }
    if significant is not None:
        arrays["significant"] = significant
    out_dir = None
    if save:
        out_dir = storage_root / "comparisons" / ra.building_id / cid
        out_dir.mkdir(parents=True)
        (out_dir / "comparison.json").write_text(rec.model_dump_json(indent=2), encoding="utf-8")
        np.savez_compressed(out_dir / "delta.npz", **arrays)
        (out_dir / "report.md").write_text(render_report(rec), encoding="utf-8")
        _save_png(out_dir / "delta.png", delta, region, rec)
    return rec, arrays, out_dir


def render_report(r: ComparisonRecord) -> str:
    d = r.delta_db
    f = lambda x: "n/a" if x is None else f"{x:+.2f}"  # noqa: E731
    lines = [
        f"# M07 scenario comparison {r.comparison_id}",
        "",
        f"**{r.data_kind}**",
        "",
        f"- Building `{r.building_id}`",
        f"- Before: scenario `{r.before.scenario_id}`, simulation `{r.before.simulation_id}`, scene "
        f"`{r.before.scene_id}`",
        f"- After : scenario `{r.after.scenario_id}`, simulation `{r.after.simulation_id}`, scene "
        f"`{r.after.scene_id}`",
        f"- Backend `{r.before.variant}`, {r.before.repeats} repeat(s) each, same seeds and ray tracing",
        "",
        "## Compatibility checks",
        *[f"- {k}: {v}" for k, v in r.checks.items()],
        "",
        "## Difference of best received power (after - before)",
        f"- Region: {r.region_cells} indoor non-obstacle cells (both scenes); {r.cells_both_signal} with signal "
        f"in both, {r.cells_signal_lost} lost, {r.cells_signal_gained} gained",
        f"- Delta dB: median {f(d.median)}, mean {f(d.mean)}, p5 {f(d.p5)}, p95 {f(d.p95)}, min {f(d.min)}, "
        f"max {f(d.max)}",
        f"- Cells improved / degraded by more than max({r.min_change_db} dB, k SE): {r.cells_improved} / "
        f"{r.cells_degraded}; improved but still below the lowest coverage threshold: "
        f"{r.cells_improved_still_uncovered}",
    ]
    if r.uncertainty_available:
        lines.append(
            f"- Combined Monte-Carlo SE median {r.combined_se_db_median} dB; cells with |delta| > k SE "
            f"(k = {r.significance_factor}, Student t, df {r.significance_df}, 95 %): {r.cells_significant}. "
            "Weak cells reached by few ray paths have heavy-tailed errors that a few repeats underestimate."
        )
    if r.changed_region_bbox:
        lines.append(f"- Changed region (bbox, mesh frame): {r.changed_region_bbox}")
    lines += [
        "",
        "## Coverage (share of region cells, best Prx >= threshold)",
        "",
        "| threshold (dBm) | before | after | change (points) |",
        "|---:|---:|---:|---:|",
    ]
    for k in r.coverage_before:
        lines.append(
            f"| {k} | {r.coverage_before[k]:.1%} | {r.coverage_after[k]:.1%} | "
            f"{r.coverage_change_points[k]:+.2f} |"
        )
    if r.per_space:
        lines += [
            "",
            "## Spaces with the largest median change",
            "",
            "| space | cells | median dB | p10 | p90 | significant |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for s in r.per_space[:15]:
            sig = "n/a" if s.significant_fraction is None else f"{s.significant_fraction:.0%}"
            lines.append(
                f"| {space_label(s)} | {s.cells} | {f(s.median_db)} | {f(s.p10_db)} | "
                f"{f(s.p90_db)} | {sig} |"
            )
        gains = sorted(
            (s for s in r.per_space if s.cells_improved), key=lambda s: -s.cells_improved
        )
        if gains:
            lines += [
                "",
                "## Spaces with the most improved cells",
                "",
                "| space | cells | improved | degraded | median dB |",
                "|---|---:|---:|---:|---:|",
            ]
            for s in gains[:10]:
                lines.append(
                    f"| {space_label(s)} | {s.cells} | {s.cells_improved} | {s.cells_degraded} | "
                    f"{f(s.median_db)} |"
                )
    if r.scenario_changes:
        lines += [
            "",
            "## Scenario changes",
            "",
            "```json",
            json.dumps(r.scenario_changes, indent=2),
            "```",
        ]
    if r.notes:
        lines += ["", "## Notes", *[f"- {n}" for n in r.notes]]
    return "\n".join(lines) + "\n"


def _save_png(path: Path, delta: np.ndarray, region: np.ndarray, r: ComparisonRecord) -> bool:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return False
    v = np.where(region, delta, np.nan)
    lim = float(np.nanpercentile(np.abs(v), 99)) if np.isfinite(v).any() else 1.0
    lim = max(lim, 1.0)
    fig, ax = plt.subplots(figsize=(8, 6))
    im = ax.imshow(v, origin="lower", cmap="RdBu", vmin=-lim, vmax=lim)
    fig.colorbar(im, ax=ax, label="after - before best Prx (dB)")
    ax.set_title(f"{r.after.scenario_id} vs {r.before.scenario_id} (SIMULATED)", fontsize=9)
    ax.set_xlabel("cell x")
    ax.set_ylabel("cell y")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return True
