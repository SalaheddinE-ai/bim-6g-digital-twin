"""Pure-numpy geometric primitives for spatial queries (no IFC, no graph).

* ``points_in_mesh``     ray-parity containment test for closed meshes, majority vote over 3 rays
* ``segment_hits``       parameters t in [0, 1] where a segment crosses a mesh surface
* ``segment_aabb_mask``  fast rejection of meshes whose bounding box the segment misses
* ``vertical_face_samples`` / ``thin_axis``  helpers to probe both sides of thin elements
"""

from __future__ import annotations

import numpy as np

# Three slightly skewed ray directions: grazing an edge/vertex exactly is then (almost) impossible,
# and a majority vote absorbs the rare unlucky ray.
_RAY_DIRS = np.array([[0.9996, 0.0237, 0.0113], [0.0191, 0.9996, 0.0207], [0.0143, 0.0089, 0.9999]])
_RAY_DIRS /= np.linalg.norm(_RAY_DIRS, axis=1, keepdims=True)
_EPS = 1e-12
_MAX_CELLS = 4_000_000  # P x M cells processed at once


def _mt(origins: np.ndarray, d: np.ndarray, v0, e1, e2):
    """Moller-Trumbore: many origins, one direction, many triangles -> (t, hit), shape (P, M)."""
    pvec = np.cross(d, e2)  # (M, 3)
    det = np.einsum("mj,mj->m", e1, pvec)
    ok = np.abs(det) > _EPS
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    tvec = origins[:, None, :] - v0[None, :, :]  # (P, M, 3)
    u = np.einsum("pmj,mj->pm", tvec, pvec) * inv
    qvec = np.cross(tvec, e1[None, :, :])
    w = np.einsum("j,pmj->pm", d, qvec) * inv
    t = np.einsum("mj,pmj->pm", e2, qvec) * inv
    hit = ok[None, :] & (u >= 0.0) & (w >= 0.0) & (u + w <= 1.0)
    return t, hit


def _tri_arrays(v: np.ndarray, f: np.ndarray):
    v0 = v[f[:, 0]]
    return v0, v[f[:, 1]] - v0, v[f[:, 2]] - v0


def points_in_mesh(points, v: np.ndarray, f: np.ndarray, min_votes: int = 2) -> np.ndarray:
    """Boolean mask: which points are inside the CLOSED mesh (odd ray crossings, majority of 3)."""
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    if len(pts) == 0 or len(f) == 0:
        return np.zeros(len(pts), dtype=bool)
    v0, e1, e2 = _tri_arrays(v, f)
    votes = np.zeros(len(pts), dtype=int)
    chunk = max(1, _MAX_CELLS // max(len(f), 1))
    for d in _RAY_DIRS:
        for s in range(0, len(pts), chunk):
            t, hit = _mt(pts[s : s + chunk], d, v0, e1, e2)
            votes[s : s + chunk] += ((hit & (t > _EPS)).sum(axis=1) % 2 == 1).astype(int)
    return votes >= min_votes


def segment_aabb_mask(p0, p1, mins: np.ndarray, maxs: np.ndarray, pad: float = 1e-9) -> np.ndarray:
    """Which boxes (M,3 mins/maxs) can the segment p0->p1 touch (slab test)? Returns bool (M,)."""
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    d = p1 - p0
    with np.errstate(divide="ignore", invalid="ignore"):
        inv = np.where(np.abs(d) > 1e-15, 1.0 / d, np.inf)
        t1 = (mins - pad - p0) * inv
        t2 = (maxs + pad - p0) * inv
    parallel = np.abs(d) <= 1e-15
    outside = parallel & ((p0 < mins - pad) | (p0 > maxs + pad))
    tmin = np.where(parallel, -np.inf, np.minimum(t1, t2)).max(axis=1)
    tmax = np.where(parallel, np.inf, np.maximum(t1, t2)).min(axis=1)
    return (tmax >= np.maximum(tmin, 0.0)) & (tmin <= 1.0) & ~outside.any(axis=1)


def segment_hits(p0, p1, v: np.ndarray, f: np.ndarray, merge_tol: float = 1e-7) -> np.ndarray:
    """Sorted parameters t in [0, 1] where p0 + t (p1 - p0) crosses the mesh surface.

    Crossings that hit the same spot (shared triangle edges) are merged.
    """
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    d = p1 - p0
    if len(f) == 0 or np.linalg.norm(d) < 1e-12:
        return np.zeros(0)
    v0, e1, e2 = _tri_arrays(v, f)
    t, hit = _mt(p0[None, :], d, v0, e1, e2)
    ts = np.sort(t[0][hit[0] & (t[0] >= 0.0) & (t[0] <= 1.0)])
    if len(ts) < 2:
        return ts
    keep = np.concatenate([[True], np.diff(ts) > merge_tol])
    return ts[keep]


def thin_axis(vertices: np.ndarray) -> np.ndarray:
    """Horizontal unit vector along the smallest plan extent of a vertical, slab-like element."""
    pts = np.asarray(vertices, float)[:, :2]
    c = pts - pts.mean(axis=0)
    w, vec = np.linalg.eigh(c.T @ c)
    n2 = vec[:, 0]  # smallest-variance direction in plan
    n = np.array([n2[0], n2[1], 0.0])
    return n / np.linalg.norm(n)


def vertical_face_samples(
    v: np.ndarray,
    f: np.ndarray,
    *,
    max_nz: float,
    min_area: float,
    max_samples: int,
    z_margin: float,
):
    """Centroids and unit normals of large, near-vertical triangles (candidate probe origins).

    Triangles are ranked by area; centroids closer than ``z_margin`` to the element's top or
    bottom are skipped so probes stay inside a room's height range.
    """
    if len(f) == 0:
        return np.zeros((0, 3)), np.zeros((0, 3))
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    cross = np.cross(b - a, c - a)
    area = 0.5 * np.linalg.norm(cross, axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        normals = cross / (2.0 * area[:, None])
    cen = (a + b + c) / 3.0
    zlo, zhi = v[:, 2].min() + z_margin, v[:, 2].max() - z_margin
    ok = (
        (area >= min_area)
        & (np.abs(normals[:, 2]) <= max_nz)
        & (cen[:, 2] >= zlo)
        & (cen[:, 2] <= zhi)
    )
    idx = np.flatnonzero(ok)
    idx = idx[np.argsort(-area[idx])][:max_samples]
    return cen[idx], normals[idx]


def mirrored_probes(
    v: np.ndarray,
    f: np.ndarray,
    *,
    offset: float,
    max_samples: int,
    min_area: float,
    z_margin: float,
    align_min: float = 0.9,
    spacing_area: float = 0.75,
):
    """Pairs of points just outside the two opposite faces of a thin, vertical element.

    Lateral positions come from the centroids of large faces parallel to the element's plane (so
    glazed panels in the centre plane count too); at each position one point is placed ``offset``
    beyond the element's extent on each side along its thin axis. Reveal/jamb faces are ignored,
    positions closer than 5 cm are merged, and the height margin shrinks for low elements.
    Returns ``(plus, minus, thickness)``; the arrays are ``(P, 3)`` and may be empty.
    """
    empty = np.zeros((0, 3))
    if len(f) == 0:
        return empty, empty, 0.0
    u = thin_axis(v)
    proj = v @ u
    u_min, u_max = float(proj.min()), float(proj.max())
    thickness = u_max - u_min
    if thickness < 1e-6:
        return empty, empty, thickness
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    cross = np.cross(b - a, c - a)
    area = 0.5 * np.linalg.norm(cross, axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        normals = cross / (2.0 * area[:, None])
    cen = (a + b + c) / 3.0
    height = float(v[:, 2].max() - v[:, 2].min())
    margin = min(z_margin, 0.25 * height)
    ok = (
        (area >= min_area)
        & (np.abs(normals @ u) >= align_min)
        & (cen[:, 2] >= v[:, 2].min() + margin)
        & (cen[:, 2] <= v[:, 2].max() - margin)
    )
    idx = np.flatnonzero(ok)
    if len(idx) == 0:
        return empty, empty, thickness
    idx = idx[np.argsort(-area[idx])]
    # Several sample points per large face (area-weighted) so long walls are covered evenly
    # (barycentric coordinates are fixed, hence deterministic).
    bary = np.array(
        [
            [1 / 3, 1 / 3],
            [0.15, 0.15],
            [0.7, 0.15],
            [0.15, 0.7],
            [0.4, 0.4],
            [0.1, 0.45],
            [0.45, 0.1],
        ]
    )
    pts = []
    for i in idx:
        k = int(min(len(bary), max(1, np.ceil(area[i] / spacing_area))))
        for w1, w2 in bary[:k]:
            pts.append(a[i] + w1 * (b[i] - a[i]) + w2 * (c[i] - a[i]))
    pts = np.asarray(pts)
    pts = pts[(pts[:, 2] >= v[:, 2].min() + margin) & (pts[:, 2] <= v[:, 2].max() - margin)]
    if len(pts) == 0:
        return empty, empty, thickness
    lateral = pts - (pts @ u)[:, None] * u  # thin-axis component removed
    _, first = np.unique(np.round(lateral / 0.05).astype(np.int64), axis=0, return_index=True)
    lateral = lateral[np.sort(first)][:max_samples]
    plus = lateral + u * (u_max + offset)
    minus = lateral + u * (u_min - offset)
    return plus, minus, thickness
