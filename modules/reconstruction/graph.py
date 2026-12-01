"""Radio measurement graph (M06) - NOT the BIM spatial graph of M03.

Nodes  : receiver-grid cells that are indoor and not inside an obstacle (M05 masks), i.e. where a radio
         value is defined and asked for.
Edges  : 4- or 8-neighbour grid adjacency, weight 1/distance.
Walls  : the scene's solids (walls, doors, windows, columns) are cut by the receiver plane z; the
         resulting 2-D footprint segments decide, per edge, whether it crosses an obstacle:
           plain - keep the edge (ignores walls: the classical grid Laplacian)
           weak  - keep it with weight x alpha (information still flows, smoothing is damped)
           cut   - remove it (no smoothing across walls; rooms may become separate components)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import scipy.sparse as sp
from scipy.sparse.csgraph import connected_components

from modules.scene.ply_io import read_ply

WALL_MODES = ("plain", "weak", "cut")


@dataclass
class RadioGraph:
    shape: tuple[int, int]  # (ny, nx) of the receiver grid
    node_cells: np.ndarray  # [N] flat cell index of each node
    xy: np.ndarray  # [N, 2] cell centres
    edges: np.ndarray  # [E, 2] node indices, i < j
    weights: np.ndarray  # [E]
    crosses_wall: np.ndarray  # [E] bool (for every candidate edge kept in the graph)
    wall_mode: str
    alpha: float
    n_wall_edges_removed: int = 0
    component: np.ndarray = field(default_factory=lambda: np.zeros(0, int))
    n_components: int = 0

    @property
    def n_nodes(self) -> int:
        return len(self.node_cells)

    def laplacian(self) -> sp.csr_matrix:
        """Weighted combinatorial Laplacian L = D - W (symmetric PSD, rows sum to 0)."""
        n = self.n_nodes
        i, j = self.edges[:, 0], self.edges[:, 1]
        w = sp.coo_matrix((np.r_[self.weights, self.weights], (np.r_[i, j], np.r_[j, i])), shape=(n, n)).tocsr()
        return (sp.diags(np.asarray(w.sum(axis=1)).ravel()) - w).tocsr()

    def node_of_cell(self) -> np.ndarray:
        """[ny*nx] -> node index or -1."""
        lut = np.full(self.shape[0] * self.shape[1], -1, dtype=np.int64)
        lut[self.node_cells] = np.arange(self.n_nodes)
        return lut

    def stats(self) -> dict:
        return {"nodes": self.n_nodes, "edges": int(len(self.edges)), "wall_mode": self.wall_mode,
                "alpha": self.alpha, "wall_crossing_edges_kept": int(self.crosses_wall.sum()),
                "wall_crossing_edges_removed": self.n_wall_edges_removed, "components": self.n_components}


# ---------------------------------------------------------------------- wall footprints
def slice_mesh(vertices: np.ndarray, faces: np.ndarray, z: float) -> np.ndarray:
    """Intersect a triangle mesh with the plane z -> [S, 2, 2] 2-D segments.
    Vertices exactly on the plane are treated as lying just above it (consistent, no degenerate segments):
    a solid whose bottom face lies exactly in the plane is not cut."""
    v = vertices[faces]  # [F,3,3]
    d = v[..., 2] - z
    d = np.where(np.abs(d) < 1e-9, 1e-9, d)  # vertices on the plane: nudge (no degenerate cases)
    s = np.sign(d)
    cross = ~((s[:, 0] == s[:, 1]) & (s[:, 1] == s[:, 2]))
    v, d = v[cross], d[cross]
    segs = []
    for a, b in ((0, 1), (1, 2), (2, 0)):
        m = np.sign(d[:, a]) != np.sign(d[:, b])
        with np.errstate(divide="ignore", invalid="ignore"):  # same-side edges are masked out below
            t = d[:, a] / (d[:, a] - d[:, b])
            p = v[:, a, :2] + (v[:, b, :2] - v[:, a, :2]) * t[:, None]
        segs.append(np.where(m[:, None], p, np.nan))
    pts = np.stack(segs, axis=1)  # [F,3,2], exactly two finite per triangle
    out = np.empty((len(pts), 2, 2))
    for k in range(len(pts)):
        fin = pts[k][np.isfinite(pts[k, :, 0])]
        out[k] = fin[:2] if len(fin) >= 2 else np.nan
    return out[np.isfinite(out).all(axis=(1, 2))]


def wall_footprints(scene_dir: str | Path, objects, z: float) -> np.ndarray:
    """All scene solids crossing the receiver plane -> [S, 2, 2] footprint segments."""
    out = []
    for o in objects:
        if o.bbox_min[2] <= z <= o.bbox_max[2]:
            m = read_ply(Path(scene_dir) / o.ply_relpath)
            out.append(slice_mesh(m.vertices, m.faces, z))
    return np.concatenate(out) if out else np.zeros((0, 2, 2))


def _segments_intersect(p, q, a, b) -> np.ndarray:
    """Vectorised closed-segment intersection test for pairs (p,q)-(a,b), arrays [K,2]."""
    def orient(u, v, w):
        return (v[:, 0] - u[:, 0]) * (w[:, 1] - u[:, 1]) - (v[:, 1] - u[:, 1]) * (w[:, 0] - u[:, 0])

    def on_seg(u, v, w):  # w on segment uv, given collinear
        return (np.minimum(u[:, 0], v[:, 0]) - 1e-12 <= w[:, 0]) & (w[:, 0] <= np.maximum(u[:, 0], v[:, 0]) + 1e-12) & \
               (np.minimum(u[:, 1], v[:, 1]) - 1e-12 <= w[:, 1]) & (w[:, 1] <= np.maximum(u[:, 1], v[:, 1]) + 1e-12)

    eps = 1e-12
    o1, o2, o3, o4 = orient(p, q, a), orient(p, q, b), orient(a, b, p), orient(a, b, q)
    proper = (((o1 > eps) & (o2 < -eps)) | ((o1 < -eps) & (o2 > eps))) & \
             (((o3 > eps) & (o4 < -eps)) | ((o3 < -eps) & (o4 > eps)))
    touch = ((np.abs(o1) <= eps) & on_seg(p, q, a)) | ((np.abs(o2) <= eps) & on_seg(p, q, b)) | \
            ((np.abs(o3) <= eps) & on_seg(a, b, p)) | ((np.abs(o4) <= eps) & on_seg(a, b, q))
    return proper | touch


def edges_crossing(p: np.ndarray, q: np.ndarray, segs: np.ndarray, origin: tuple[float, float],
                   cell: float, shape: tuple[int, int]) -> np.ndarray:
    """For edges p->q (between centres of adjacent cells) -> bool [E]: crosses any segment.
    Buckets segments by the grid cells their bounding box covers; an edge between adjacent cell
    centres lies inside the union of its two end cells, so only those buckets are tested."""
    E = len(p)
    if E == 0 or len(segs) == 0:
        return np.zeros(E, bool)
    ny, nx = shape
    lo = np.minimum(segs[:, 0], segs[:, 1])
    hi = np.maximum(segs[:, 0], segs[:, 1])
    ix0 = np.clip(np.floor((lo[:, 0] - origin[0]) / cell).astype(int), 0, nx - 1)
    ix1 = np.clip(np.floor((hi[:, 0] - origin[0]) / cell).astype(int), 0, nx - 1)
    iy0 = np.clip(np.floor((lo[:, 1] - origin[1]) / cell).astype(int), 0, ny - 1)
    iy1 = np.clip(np.floor((hi[:, 1] - origin[1]) / cell).astype(int), 0, ny - 1)
    buckets: dict[int, list[int]] = {}
    for s in range(len(segs)):
        for iy in range(iy0[s], iy1[s] + 1):
            for ix in range(ix0[s], ix1[s] + 1):
                buckets.setdefault(iy * nx + ix, []).append(s)

    def cell_of(pt):
        ix = np.clip(np.floor((pt[:, 0] - origin[0]) / cell).astype(int), 0, nx - 1)
        iy = np.clip(np.floor((pt[:, 1] - origin[1]) / cell).astype(int), 0, ny - 1)
        return iy * nx + ix

    cp, cq = cell_of(p), cell_of(q)
    ei, si = [], []
    for e in range(E):
        cand = set(buckets.get(int(cp[e]), ())) | set(buckets.get(int(cq[e]), ()))
        ei.extend([e] * len(cand))
        si.extend(cand)
    out = np.zeros(E, bool)
    if ei:
        ei_a, si_a = np.asarray(ei), np.asarray(si)
        hit = _segments_intersect(p[ei_a], q[ei_a], segs[si_a, 0], segs[si_a, 1])
        out[np.unique(ei_a[hit])] = True
    return out


# ---------------------------------------------------------------------- graph
def build_graph(region: np.ndarray, centers: np.ndarray, footprints: np.ndarray, *, wall_mode: str = "weak",
                alpha: float = 0.1, connectivity: int = 8) -> RadioGraph:
    if wall_mode not in WALL_MODES:
        raise ValueError(f"wall_mode must be one of {WALL_MODES}")
    if not (0.0 < alpha <= 1.0):
        raise ValueError("alpha must be in (0, 1]")
    if connectivity not in (4, 8):
        raise ValueError("connectivity must be 4 or 8")
    ny, nx = region.shape
    cell = float(np.hypot(*(centers[0, 1, :2] - centers[0, 0, :2]))) if nx > 1 else \
        float(np.hypot(*(centers[1, 0, :2] - centers[0, 0, :2])))
    origin = (float(centers[0, 0, 0] - cell / 2), float(centers[0, 0, 1] - cell / 2))
    node_cells = np.flatnonzero(region.ravel())
    lut = np.full(ny * nx, -1, dtype=np.int64)
    lut[node_cells] = np.arange(len(node_cells))
    iy, ix = np.divmod(node_cells, nx)
    offsets = [(0, 1), (1, 0)] + ([(1, 1), (1, -1)] if connectivity == 8 else [])
    ea, eb = [], []
    for dy, dx in offsets:
        jy, jx = iy + dy, ix + dx
        ok = (jy >= 0) & (jy < ny) & (jx >= 0) & (jx < nx)
        nb = np.full(len(node_cells), -1)
        nb[ok] = lut[jy[ok] * nx + jx[ok]]
        keep = nb >= 0
        ea.append(np.arange(len(node_cells))[keep])
        eb.append(nb[keep])
    edges = np.stack([np.concatenate(ea), np.concatenate(eb)], axis=1) if ea else np.zeros((0, 2), int)
    edges = np.sort(edges, axis=1)
    xy = centers.reshape(-1, 3)[node_cells, :2]
    length = np.linalg.norm(xy[edges[:, 1]] - xy[edges[:, 0]], axis=1)
    w = 1.0 / length
    crosses = edges_crossing(xy[edges[:, 0]], xy[edges[:, 1]], footprints, origin, cell, (ny, nx))
    removed = 0
    if wall_mode == "weak":
        w = np.where(crosses, w * alpha, w)
    elif wall_mode == "cut":
        removed = int(crosses.sum())
        edges, w, crosses = edges[~crosses], w[~crosses], crosses[~crosses]
    g = RadioGraph(shape=(ny, nx), node_cells=node_cells, xy=xy, edges=edges, weights=w,
                   crosses_wall=crosses, wall_mode=wall_mode, alpha=alpha, n_wall_edges_removed=removed)
    n = g.n_nodes
    adj = sp.coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(n, n))
    g.n_components, g.component = connected_components(adj, directed=False)
    return g
