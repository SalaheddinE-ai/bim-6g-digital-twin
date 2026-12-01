"""Graph Laplacian regularisation (reference baseline) and simple comparison baselines.

    minimise_x  || M (x - y) ||^2  +  lambda * x^T L x

x   : estimated received power (dBm) at every graph node
y   : measured value at measured nodes (mean of the measurements mapped to that node)
M   : diagonal, M_ii = sqrt(c_i) where c_i = number of measurements mapped to node i (0 elsewhere),
      so ||M(x-y)||^2 = sum_i c_i (x_i - y_i)^2 - each measurement counts once
L   : weighted graph Laplacian (radio measurement graph)

Normal equations: (C + lambda L) x = C y with C = M^T M = diag(c). For lambda > 0 the matrix is
symmetric positive definite on every connected component that contains at least one measurement;
on a component without any measurement x is NOT determined (L's null space = constants), so those
nodes are returned as NaN ("unobservable") instead of an invented value.
Values are smoothed in dB (log domain), the usual choice for radio maps.
"""

from __future__ import annotations

import numpy as np
import scipy.sparse as sp
from scipy.sparse.linalg import spsolve
from scipy.spatial import cKDTree

from .graph import RadioGraph


class ReconstructionError(ValueError):
    pass


def aggregate(node_idx: np.ndarray, values: np.ndarray, n_nodes: int) -> tuple[np.ndarray, np.ndarray]:
    """Per node: count c and mean y of the measurements mapped to it."""
    c = np.bincount(node_idx, minlength=n_nodes).astype(np.float64)
    s = np.bincount(node_idx, weights=values, minlength=n_nodes)
    y = np.divide(s, c, out=np.zeros(n_nodes), where=c > 0)
    return c, y


def laplacian_reconstruct(g: RadioGraph, node_idx: np.ndarray, values: np.ndarray, lam: float) -> np.ndarray:
    if lam <= 0:
        raise ReconstructionError("lambda must be > 0 (lambda = 0 leaves unmeasured nodes undetermined)")
    if len(node_idx) == 0:
        raise ReconstructionError("no measurement mapped to the graph")
    n = g.n_nodes
    c, y = aggregate(np.asarray(node_idx), np.asarray(values, dtype=np.float64), n)
    observed_comp = np.zeros(g.n_components, bool)
    observed_comp[np.unique(g.component[c > 0])] = True
    obs = observed_comp[g.component]
    x = np.full(n, np.nan)
    keep = np.flatnonzero(obs)
    A = (sp.diags(c) + lam * g.laplacian()).tocsr()[keep][:, keep]
    b = (c * y)[keep]
    x[keep] = spsolve(A.tocsc(), b)
    return x


def nearest_measurement(g: RadioGraph, node_idx: np.ndarray, values: np.ndarray) -> np.ndarray:
    """Baseline: value of the Euclidean-nearest measured node (ignores walls)."""
    c, y = aggregate(np.asarray(node_idx), np.asarray(values, dtype=np.float64), g.n_nodes)
    meas = np.flatnonzero(c > 0)
    _, j = cKDTree(g.xy[meas]).query(g.xy)
    return y[meas][j]


def global_mean(g: RadioGraph, node_idx: np.ndarray, values: np.ndarray) -> np.ndarray:
    """Baseline: one constant = mean of all measurements."""
    return np.full(g.n_nodes, float(np.mean(values)))


def error_metrics(estimate: np.ndarray, reference: np.ndarray, mask: np.ndarray) -> dict:
    """Errors (dB) of estimate vs reference over mask & both finite; NaN estimate = not evaluated."""
    ok = mask & np.isfinite(reference) & np.isfinite(estimate)
    e = estimate[ok] - reference[ok]
    n_mask = int(mask.sum())
    if e.size == 0:
        return {"n": 0, "n_requested": n_mask, "coverage": 0.0}
    a = np.abs(e)
    return {
        "n": int(e.size), "n_requested": n_mask, "coverage": e.size / n_mask if n_mask else 0.0,
        "rmse_db": float(np.sqrt(np.mean(e**2))), "mae_db": float(np.mean(a)), "bias_db": float(np.mean(e)),
        "abs_p50_db": float(np.percentile(a, 50)), "abs_p90_db": float(np.percentile(a, 90)),
        "abs_p95_db": float(np.percentile(a, 95)), "abs_max_db": float(a.max()),
    }
