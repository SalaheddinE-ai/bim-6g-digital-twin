"""TEST-ONLY solver for M07 orchestration tests: Friis + a fixed loss per closed solid crossed.

It walks the straight line TX -> cell centre and counts entries into the scene's closed meshes. It is
NOT a radio simulation (no reflections, no refraction, no materials): results carry the variant
"TEST-ONLY wall counting" and must never be reported as radio results. Its only purpose is to give a
geometry-dependent map so that before/after plumbing can be tested without Sionna.
"""

from __future__ import annotations

import numpy as np

from modules.radio.metrics import friis_path_gain
from modules.radio.solver import SolverOutput
from modules.scene.ply_io import is_closed, read_ply
from modules.scene.receiver_grid import cell_centers
from modules.spatial.geom import points_in_mesh

TEST_VARIANT = "TEST-ONLY wall counting"
LOSS_PER_SOLID_DB = 10.0
_SAMPLES = 120


def wall_counting_solver(scene_dir, manifest, rt, backend) -> SolverOutput:
    c = cell_centers(manifest.receiver_grid)
    ny, nx = c.shape[:2]
    cells = c.reshape(-1, 3)
    meshes = []
    for o in manifest.objects:
        m = read_ply(scene_dir / o.ply_relpath)
        if is_closed(m):
            meshes.append((np.asarray(o.bbox_min), np.asarray(o.bbox_max), m))
    pg = []
    ts = np.linspace(0.0, 1.0, _SAMPLES)
    for t in manifest.transmitters:
        p0 = np.asarray(t.position, float)
        pts = p0[None, None, :] + ts[None, :, None] * (cells[:, None, :] - p0[None, None, :])
        flat = pts.reshape(-1, 3)
        crossings = np.zeros(len(cells), dtype=int)
        for lo, hi, m in meshes:
            sel = np.all((flat >= lo - 1e-9) & (flat <= hi + 1e-9), axis=1)
            if not sel.any():
                continue
            inside = np.zeros(len(flat), dtype=bool)
            inside[sel] = points_in_mesh(flat[sel], m.vertices, m.faces)
            ins = inside.reshape(len(cells), _SAMPLES)
            entries = np.sum(ins[:, 1:] & ~ins[:, :-1], axis=1)
            crossings += entries
        d = np.linalg.norm(cells - p0, axis=1)
        g = friis_path_gain(np.maximum(d, 0.1), manifest.frequency_hz) * 10 ** (
            -LOSS_PER_SOLID_DB * crossings / 10
        )
        # seed-dependent +-0.05 dB scatter so repeats have a (tiny) standard error
        g = g * 10 ** (np.random.default_rng(rt.seed).normal(0.0, 0.05, g.shape) / 10)
        pg.append(g.reshape(ny, nx))
    return SolverOutput(
        path_gain=np.stack(pg),
        rss_w=None,
        cell_centers=c,
        variant=TEST_VARIANT,
        seconds=0.0,
        software={"solver": "M07 wall-counting test stand-in"},
    )


ROOM_B = ("6SPACE00000000000000S2", "Room B", (5.05, 0.0, 0.0), (10.0, 6.0, 3.0))


def add_room_b(storage_root, building_id: str) -> None:
    """Add a second IfcSpace (Room B, east of the partition) to the M04 two-room fixture, through the
    real M01/M02 schemas, so that cells behind door D01 count as indoor."""
    import json
    from pathlib import Path

    from modules.bim.schemas import BuildingModel
    from modules.geometry.schemas import GeometryModel, MeshRecord
    from modules.scene.ply_io import write_ply
    from modules.scene.testing import box

    gid, name, lo, hi = ROOM_B
    gdir = Path(storage_root) / "geometry" / building_id
    write_ply(gdir / "meshes" / f"{gid}.ply", *box(lo, hi))
    gm = GeometryModel.model_validate_json((gdir / "geometry.json").read_text(encoding="utf-8"))
    gm.meshes.append(
        MeshRecord(
            key=gid,
            global_id=gid,
            ifc_class="IfcSpace",
            category="space",
            role="volume",
            status="ok",
            mesh_file=f"meshes/{gid}.ply",
            n_vertices=8,
            n_faces=12,
            bbox_min_m=lo,
            bbox_max_m=hi,
            watertight=True,
            include_in_radio_scene=False,
            excluded_reason="volume (space), not an obstacle",
        )
    )
    (gdir / "geometry.json").write_text(gm.model_dump_json(indent=2), encoding="utf-8")
    bpath = Path(storage_root) / "bim" / building_id / "building.json"
    bm = BuildingModel.model_validate_json(bpath.read_text(encoding="utf-8"))
    room_a = next(e for e in bm.elements if e.ifc_class == "IfcSpace")
    bm.elements.append(
        room_a.model_copy(
            update={
                "global_id": gid,
                "name": name,
                "geometry": room_a.geometry.model_copy(update={"ref_id": gid}),
            }
        )
    )
    bpath.write_text(json.dumps(json.loads(bm.model_dump_json()), indent=2), encoding="utf-8")
