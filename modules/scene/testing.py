"""Synthetic building fixtures for M04 tests (and quick manual experiments).

Creates an M02-shaped export under <storage>/geometry/<building_id>/ :
a 10 m x 6 m x 3 m two-room box (floor, ceiling, 4 outer walls, 1 partition
with a door, 1 window). Every mesh is a closed axis-aligned box in metres.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .ply_io import write_ply

_BOX_FACES = np.array([
    [0, 2, 1], [0, 3, 2],  # z-
    [4, 5, 6], [4, 6, 7],  # z+
    [0, 1, 5], [0, 5, 4],  # y-
    [2, 3, 7], [2, 7, 6],  # y+
    [1, 2, 6], [1, 6, 5],  # x+
    [3, 0, 4], [3, 4, 7],  # x-
])


def box(lo, hi) -> tuple[np.ndarray, np.ndarray]:
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    v = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], dtype=float)
    return v, _BOX_FACES.copy()


# (GlobalId, ifc_type, name, material_class, lo, hi)
TWO_ROOM_ELEMENTS = [
    ("1FLOOR000000000000000a", "IfcSlab", "Floor", "concrete", (0, 0, -0.25), (10, 6, 0)),
    ("1CEIL$000000000000000b", "IfcSlab", "Ceiling", "concrete", (0, 0, 3.0), (10, 6, 3.25)),
    ("2WALLS00000000000000a1", "IfcWall", "Wall S", "concrete", (0, -0.2, 0), (10, 0, 3)),
    ("2WALLN00000000000000a2", "IfcWall", "Wall N", "concrete", (0, 6, 0), (10, 6.2, 3)),
    ("2WALLW00000000000000a3", "IfcWall", "Wall W", "concrete", (-0.2, 0, 0), (0, 6, 3)),
    ("2WALLE00000000000000a4", "IfcWall", "Wall E", None, (10, 0, 0), (10.2, 6, 3)),
    ("3PART000000000000000p1", "IfcWall", "Partition", "plasterboard", (4.95, 0, 0), (5.05, 2.0, 3)),
    ("3PART000000000000000p2", "IfcWall", "Partition", "plasterboard", (4.95, 3.0, 0), (5.05, 6.0, 3)),
    ("4DOOR000000000000000D1", "IfcDoor", "D01", "wood", (4.98, 2.0, 0), (5.02, 3.0, 2.1)),
    ("5WIN0000000000000000W1", "IfcWindow", "W01", "glass", (2.0, 6.0, 1.0), (4.0, 6.02, 2.2)),
]


def make_two_room_building(storage_root: str | Path, building_id: str = "bld_synthetic01",
                           geometry_json_style: str = "elements") -> Path:
    gdir = Path(storage_root) / "geometry" / building_id
    mdir = gdir / "meshes"
    mdir.mkdir(parents=True, exist_ok=True)
    records = []
    for gid, t, name, matc, lo, hi in TWO_ROOM_ELEMENTS:
        v, f = box(lo, hi)
        write_ply(mdir / f"{gid}.ply", v, f)
        records.append({"global_id": gid, "ifc_type": t, "name": name,
                        "material_class": matc, "mesh_path": f"meshes/{gid}.ply"})
    # A space mesh that must never end up in the radio scene
    v, f = box((0, 0, 0), (4.95, 6, 3))
    write_ply(mdir / "6SPACE00000000000000S1.ply", v, f)
    records.append({"global_id": "6SPACE00000000000000S1", "ifc_type": "IfcSpace", "name": "Room A",
                    "material_class": None, "mesh_path": "meshes/6SPACE00000000000000S1.ply"})
    doc = {"building_id": building_id, "units": "m", geometry_json_style: records}
    (gdir / "geometry.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return gdir


def two_room_config_dict(radio_materials_file: str) -> dict:
    return {
        "scenario_id": "baseline",
        "simulation": {"frequency_hz": 5.0e9},
        "transmitters": [{"id": "AP_001", "position": [2.0, 3.0, 2.5], "power_dbm": 20}],
        "receiver_grid": {"resolution_m": 0.5, "height_m": 1.2, "floor_z_m": 0.0,
                          "bounds_xy": [0.0, 0.0, 10.0, 6.0]},
        "ray_tracing": {"max_depth": 3, "samples_per_tx": 100_000},
        "radio_materials_file": radio_materials_file,
    }
