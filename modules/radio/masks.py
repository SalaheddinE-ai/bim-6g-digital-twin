"""Cell masks for a receiver grid (pure numpy, no Sionna).

indoor   : cell centre inside an IfcSpace volume (M02 role="volume") whose z-range contains the
           receiver plane. Overlapping "zone" spaces are fine (union).
obstacle : cell centre inside a CLOSED radio solid of the scene (wall, column, ...). Signal values
           there are not meaningful for coverage statistics. Non-closed meshes cannot be tested
           exactly and are skipped (counted in the result).

Without M02 space volumes every cell is "indoor" (reported as an issue by the engine).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from modules.scene.ply_io import PlyError, is_closed, read_ply
from modules.scene.receiver_grid import cell_centers
from modules.scene.schemas import SceneManifest
from modules.spatial.geom import points_in_mesh


@dataclass
class CellMasks:
    indoor: np.ndarray  # (ny, nx) bool
    obstacle: np.ndarray  # (ny, nx) bool
    n_spaces_used: int
    n_open_solids_skipped: int
    spaces_available: bool


def _inside(points: np.ndarray, verts: np.ndarray, faces: np.ndarray) -> np.ndarray:
    lo, hi = verts.min(axis=0), verts.max(axis=0)
    sel = np.all((points >= lo) & (points <= hi), axis=1)
    out = np.zeros(len(points), dtype=bool)
    if sel.any():
        out[sel] = points_in_mesh(points[sel], verts, faces)
    return out


def compute_masks(manifest: SceneManifest, scene_dir: str | Path) -> CellMasks:
    scene_dir = Path(scene_dir)
    centers = cell_centers(manifest.receiver_grid)  # (ny, nx, 3)
    ny, nx = centers.shape[:2]
    pts = centers.reshape(-1, 3)
    z = manifest.receiver_grid.z_m

    # --- indoor: M02 space volumes
    indoor = np.zeros(len(pts), dtype=bool)
    gdir = (scene_dir / manifest.geometry_dir).resolve()
    n_spaces = 0
    available = False
    try:
        doc = json.loads((gdir / "geometry.json").read_text(encoding="utf-8"))
        records = doc.get("meshes", []) if isinstance(doc, dict) else []
    except (OSError, json.JSONDecodeError):
        records = []
    for r in records:
        if r.get("role") != "volume" or not r.get("mesh_file"):
            continue
        available = True
        lo, hi = r.get("bbox_min_m"), r.get("bbox_max_m")
        if lo and hi and not (lo[2] <= z <= hi[2]):
            continue
        try:
            m = read_ply(gdir / r["mesh_file"])
        except (PlyError, OSError):
            continue
        n_spaces += 1
        indoor |= _inside(pts, m.vertices, m.faces)
    if not available:
        indoor[:] = True

    # --- obstacles: closed radio solids crossing the plane
    obstacle = np.zeros(len(pts), dtype=bool)
    n_open = 0
    for o in manifest.objects:
        if not (o.bbox_min[2] <= z <= o.bbox_max[2]):
            continue
        m = read_ply(scene_dir / o.ply_relpath)
        if not is_closed(m):
            n_open += 1
            continue
        obstacle |= _inside(pts, m.vertices, m.faces)

    return CellMasks(
        indoor=indoor.reshape(ny, nx),
        obstacle=obstacle.reshape(ny, nx),
        n_spaces_used=n_spaces,
        n_open_solids_skipped=n_open,
        spaces_available=available,
    )
