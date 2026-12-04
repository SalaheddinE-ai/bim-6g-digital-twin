"""Pure-numpy radio metrics (no Sionna). Definitions: modules/radio/schemas.py, docs/simulation_methodology.md."""

from __future__ import annotations

import numpy as np

from .schemas import SimulationSummary, Stats, TxSummary


class SimulationResultError(ValueError):
    """Solver output violates the result contract (shape, NaN, physically impossible values)."""


def to_db(linear: np.ndarray) -> np.ndarray:
    """10*log10 with -inf for 0 (no signal). Negative input is a contract violation."""
    x = np.asarray(linear, dtype=np.float64)
    if np.any(x < 0):
        raise SimulationResultError("negative linear power value")
    with np.errstate(divide="ignore"):
        return 10.0 * np.log10(x)


def validate_path_gain(pg: np.ndarray, n_tx: int, ny: int, nx: int) -> np.ndarray:
    """Check the solver output against the M04 grid and physics; return float64 copy."""
    a = np.asarray(pg, dtype=np.float64)
    if a.shape != (n_tx, ny, nx):
        raise SimulationResultError(
            f"path_gain shape {a.shape} != expected (n_tx, ny, nx) = {(n_tx, ny, nx)}"
        )
    if not np.all(np.isfinite(a)):
        raise SimulationResultError(
            f"path_gain has {int(np.sum(~np.isfinite(a)))} non-finite values"
        )
    if np.any(a < 0):
        raise SimulationResultError("path_gain has negative values")
    # Passive propagation cannot amplify: a linear path gain > 1 (0 dB) means a broken run
    if np.any(a > 1.0):
        raise SimulationResultError(f"path_gain > 1 (max {a.max():.3g}): physically impossible")
    return a


def received_power_dbm(pg_linear: np.ndarray, tx_power_dbm) -> np.ndarray:
    p = np.asarray(tx_power_dbm, dtype=np.float64).reshape(-1, 1, 1)
    return p + to_db(pg_linear)


def best_tx(prx_dbm: np.ndarray) -> np.ndarray:
    """(ny, nx) int: index of strongest TX, -1 where no TX reaches the cell."""
    idx = np.argmax(prx_dbm, axis=0).astype(np.int16)
    idx[~np.isfinite(np.max(prx_dbm, axis=0))] = -1
    return idx


def stats(values: np.ndarray) -> Stats:
    v = np.asarray(values, dtype=np.float64).ravel()
    v = v[np.isfinite(v)]
    if v.size == 0:
        return Stats(n=0)
    q = np.percentile(v, [10, 50, 90])
    return Stats(
        n=int(v.size),
        min=float(v.min()),
        p10=float(q[0]),
        median=float(q[1]),
        p90=float(q[2]),
        max=float(v.max()),
    )


def summarize(
    pg: np.ndarray,
    tx_ids: list[str],
    tx_power_dbm: list[float],
    indoor: np.ndarray,
    obstacle: np.ndarray,
    thresholds_dbm: tuple[float, ...],
    rss_w: np.ndarray | None = None,
) -> SimulationSummary:
    """Statistics over INDOOR, non-obstacle cells. Cells without signal count as not covered."""
    prx = received_power_dbm(pg, tx_power_dbm)
    best = np.max(prx, axis=0)
    region = indoor & ~obstacle
    has_sig = np.isfinite(best)
    n_region = int(region.sum())
    per_tx = []
    owner = best_tx(prx)
    for i, tid in enumerate(tx_ids):
        sig_i = region & np.isfinite(prx[i])
        per_tx.append(
            TxSummary(
                tx_id=tid,
                power_dbm=float(tx_power_dbm[i]),
                indoor_cells=n_region,
                indoor_cells_with_signal=int(sig_i.sum()),
                path_gain_db=stats(to_db(pg[i])[sig_i]),
                received_power_dbm=stats(prx[i][sig_i]),
                best_server_cells=int(np.sum(region & (owner == i))),
            )
        )
    coverage = {
        f"{t:g}": (float(np.sum(region & has_sig & (best >= t)) / n_region) if n_region else 0.0)
        for t in thresholds_dbm
    }
    cross = None
    if rss_w is not None:
        rss = np.asarray(rss_w, dtype=np.float64)
        if rss.shape == prx.shape:
            ours = prx[np.isfinite(prx)]
            theirs = to_db(rss)[np.isfinite(prx)] + 30.0  # W -> dBm
            cross = float(np.max(np.abs(ours - theirs))) if ours.size else 0.0
    n_ind_sig = int(np.sum(region & has_sig))
    return SimulationSummary(
        n_cells=int(best.size),
        indoor_cells=n_region,
        obstacle_cells=int(obstacle.sum()),
        outdoor_cells=int(np.sum(~indoor & ~obstacle)),
        indoor_cells_with_signal=n_ind_sig,
        indoor_signal_fraction=(n_ind_sig / n_region) if n_region else 0.0,
        best_received_power_dbm=stats(best[region & has_sig]),
        coverage_fraction=coverage,
        per_tx=per_tx,
        rss_crosscheck_max_abs_db=cross,
    )


def compare_maps(pg_a: np.ndarray, pg_b: np.ndarray, region: np.ndarray | None = None) -> dict:
    """Compare two path-gain maps on IDENTICAL grids (reproducibility, M07 before/after)."""
    a, b = to_db(pg_a), to_db(pg_b)
    if a.shape != b.shape:
        raise SimulationResultError(f"grids differ: {a.shape} vs {b.shape}")
    reg = np.ones(a.shape[-2:], dtype=bool) if region is None else region
    reg = np.broadcast_to(reg, a.shape)
    sa, sb = np.isfinite(a) & reg, np.isfinite(b) & reg
    both = sa & sb
    d = np.abs(a[both] - b[both])  # mask BEFORE subtracting: no NaN/inf arithmetic, no RuntimeWarning
    n_reg = int(reg.sum())
    return {
        "cells_compared": n_reg,
        "signal_mask_agreement": float(np.sum((sa == sb) & reg) / n_reg) if n_reg else 1.0,
        "cells_both_with_signal": int(both.sum()),
        "abs_diff_db_median": float(np.median(d)) if d.size else 0.0,
        "abs_diff_db_p95": float(np.percentile(d, 95)) if d.size else 0.0,
        "abs_diff_db_max": float(d.max()) if d.size else 0.0,
    }


def friis_path_gain(distance_m: np.ndarray, frequency_hz: float) -> np.ndarray:
    """Free-space path gain (lambda / (4 pi d))^2 for 0 dBi antennas (validation reference)."""
    lam = 299_792_458.0 / frequency_hz
    return (lam / (4.0 * np.pi * np.asarray(distance_m, dtype=np.float64))) ** 2


# ---------------------------------------------------------------------------- repeats (M05 r4)
DB_PER_LN = 10.0 / np.log(10.0)  # 4.343 dB per unit relative change


def combine_repeats(pgs: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """Average k independent Monte-Carlo path-gain maps (different seeds, same everything else).

    Returns (mean [linear], sem_db). The mean of k independent unbiased estimates is the estimate
    for k x samples_per_tx rays. sem_db = standard error of that mean, converted to dB with the
    delta method (4.343 * sem / mean); NaN where k < 2 or the mean is 0 (no ray in any repeat).
    """
    if not pgs:
        raise SimulationResultError("no repeat to combine")
    stack = np.stack([np.asarray(p, dtype=np.float64) for p in pgs])
    if len({p.shape for p in stack}) != 1:
        raise SimulationResultError("repeats have different shapes")
    mean = stack.mean(axis=0)
    sem_db = np.full(mean.shape, np.nan)
    k = stack.shape[0]
    if k >= 2:
        sem = stack.std(axis=0, ddof=1) / np.sqrt(k)
        ok = mean > 0
        sem_db[ok] = DB_PER_LN * sem[ok] / mean[ok]
    return mean, sem_db


def best_sem_db(prx_dbm: np.ndarray, sem_db: np.ndarray) -> np.ndarray:
    """Standard error (dB) of the strongest TX per cell."""
    idx = np.clip(best_tx(prx_dbm), 0, None)
    return np.take_along_axis(sem_db, idx[None], axis=0)[0]


def coverage_interval(
    best_prx_dbm: np.ndarray,
    best_sem: np.ndarray,
    region: np.ndarray,
    thresholds_dbm,
    z: float = 2.0,
) -> dict[str, tuple[float, float]]:
    """Per threshold: (share of region cells covered beyond doubt, share possibly covered).

    A cell counts as surely covered if P - z*sem >= T, possibly covered if P + z*sem >= T
    (z = 2: ~95% under a normal approximation of the Monte-Carlo error). Cells without signal are
    never covered. With one repeat (sem NaN) both bounds equal the point estimate: the Monte-Carlo
    error is then UNKNOWN, not zero.
    """
    n = int(region.sum())
    sig = region & np.isfinite(best_prx_dbm)
    s = np.where(np.isfinite(best_sem), best_sem, 0.0)
    out = {}
    for t in thresholds_dbm:
        if n == 0:
            out[f"{t:g}"] = (0.0, 0.0)
            continue
        lo = np.sum(sig & (best_prx_dbm - z * s >= t)) / n
        hi = np.sum(sig & (best_prx_dbm + z * s >= t)) / n
        out[f"{t:g}"] = (float(lo), float(hi))
    return out


def coverage_by_cumulative_repeats(
    pgs: list[np.ndarray], tx_power_dbm, region: np.ndarray, thresholds_dbm
) -> dict[str, list[float]]:
    """Coverage of the running mean after 1, 2, ..., k repeats: a convergence curve in one run."""
    out: dict[str, list[float]] = {f"{t:g}": [] for t in thresholds_dbm}
    n = int(region.sum())
    acc = np.zeros_like(np.asarray(pgs[0], dtype=np.float64))
    for j, p in enumerate(pgs, start=1):
        acc += p
        best = np.max(received_power_dbm(acc / j, tx_power_dbm), axis=0)
        for t in thresholds_dbm:
            out[f"{t:g}"].append(
                float(np.sum(region & np.isfinite(best) & (best >= t)) / n) if n else 0.0
            )
    return out
