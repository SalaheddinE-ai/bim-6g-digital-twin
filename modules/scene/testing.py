"""Synthetic building fixtures for M04 tests (and quick manual experiments).

Creates M01/M02-shaped exports under <storage>/:
  geometry/<building_id>/{geometry.json, meshes/*.ply}  (M02, real GeometryModel schema)
  bim/<building_id>/building.json  (M01, real BuildingModel schema: storeys + names)

A 10 m x 6 m x 3 m two-room box (floor, ceiling, 4 outer walls, 1 partition with
a door, 1 window) plus a footing below the floor, so that "lowest geometry point"
and "finished floor" differ like in real buildings. Every mesh is a closed
axis-aligned box in metres.

geometry_json_style:
  "m02"      (default) exactly what modules.geometry produces: {"meshes": [MeshRecord...]},
             radio class in material.em_material, include_in_radio_scene flags.
  "elements" / "meshes_legacy" - simplified layouts kept to exercise the tolerant loader.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .ply_io import write_ply

_BOX_FACES = np.array(
    [
        [0, 2, 1],
        [0, 3, 2],  # z-
        [4, 5, 6],
        [4, 6, 7],  # z+
        [0, 1, 5],
        [0, 5, 4],  # y-
        [2, 3, 7],
        [2, 7, 6],  # y+
        [1, 2, 6],
        [1, 6, 5],  # x+
        [3, 0, 4],
        [3, 4, 7],  # x-
    ]
)


def box(lo, hi) -> tuple[np.ndarray, np.ndarray]:
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    v = np.array(
        [
            [x0, y0, z0],
            [x1, y0, z0],
            [x1, y1, z0],
            [x0, y1, z0],
            [x0, y0, z1],
            [x1, y0, z1],
            [x1, y1, z1],
            [x0, y1, z1],
        ],
        dtype=float,
    )
    return v, _BOX_FACES.copy()


# (GlobalId, ifc_type, name, material_class (= M02 em_material), lo, hi)
TWO_ROOM_ELEMENTS = [
    ("1FLOOR000000000000000a", "IfcSlab", "Floor", "concrete", (0, 0, -0.25), (10, 6, 0)),
    ("1CEIL$000000000000000b", "IfcSlab", "Ceiling", "concrete", (0, 0, 3.0), (10, 6, 3.25)),
    ("2WALLS00000000000000a1", "IfcWall", "Wall S", "concrete", (0, -0.2, 0), (10, 0, 3)),
    ("2WALLN00000000000000a2", "IfcWall", "Wall N", "concrete", (0, 6, 0), (10, 6.2, 3)),
    ("2WALLW00000000000000a3", "IfcWall", "Wall W", "concrete", (-0.2, 0, 0), (0, 6, 3)),
    ("2WALLE00000000000000a4", "IfcWall", "Wall E", None, (10, 0, 0), (10.2, 6, 3)),
    (
        "3PART000000000000000p1",
        "IfcWall",
        "Partition",
        "plasterboard",
        (4.95, 0, 0),
        (5.05, 2.0, 3),
    ),
    (
        "3PART000000000000000p2",
        "IfcWall",
        "Partition",
        "plasterboard",
        (4.95, 3.0, 0),
        (5.05, 6.0, 3),
    ),
    ("4DOOR000000000000000D1", "IfcDoor", "D01", "wood", (4.98, 2.0, 0), (5.02, 3.0, 2.1)),
    ("5WIN0000000000000000W1", "IfcWindow", "W01", "glass", (2.0, 6.0, 1.0), (4.0, 6.02, 2.2)),
    # footing: lowest geometry point (-1.0 m) is NOT the floor (0.0 m)
    (
        "7FOOT000000000000000F1",
        "IfcColumn",
        "Footing",
        "concrete",
        (0.0, 0.0, -1.0),
        (0.4, 0.4, -0.25),
    ),
]
SPACE = ("6SPACE00000000000000S1", "IfcSpace", "Room A", None, (0, 0, 0), (4.95, 6, 3))
STOREYS = [
    ("0STOREY0000000000000L0", "00 - Ground", 0.0),
    ("0STOREY0000000000000L1", "01 - Roof", 3.25),
]

_CATEGORY = {
    "IfcSlab": "slab",
    "IfcWall": "wall",
    "IfcDoor": "door",
    "IfcWindow": "window",
    "IfcColumn": "column",
    "IfcSpace": "space",
}


def _m02_document(building_id: str, records: list[tuple]) -> dict:
    """Build geometry.json through M02's own schema so the fixture cannot drift from M02."""
    from modules.geometry.materials import MaterialAssignment
    from modules.geometry.schemas import CoordinateSystem, GeometryModel, MeshRecord

    meshes = []
    for gid, t, _name, matc, lo, hi in records:
        is_space = t == "IfcSpace"
        material = None
        if matc is not None:
            material = MaterialAssignment(
                ifc_material_names=[f"{matc} (synthetic)"],
                em_material=matc,
                status="assumed_from_name",
                rule=matc,
                basis="ASSUMPTION: synthetic test fixture",
            )
        meshes.append(
            MeshRecord(
                key=gid,
                global_id=gid,
                ifc_class=t,
                category=_CATEGORY[t],
                role="volume" if is_space else "solid",
                status="ok",
                mesh_file=f"meshes/{gid}.ply",
                n_vertices=8,
                n_faces=12,
                bbox_min_m=tuple(map(float, lo)),
                bbox_max_m=tuple(map(float, hi)),
                watertight=True,
                material=material,
                include_in_radio_scene=not is_space,
                excluded_reason="volume (space), not an obstacle" if is_space else None,
            )
        )
    # an element M02 could not tessellate (like the real curtain walls)
    meshes.append(
        MeshRecord(
            key="8CW00000000000000000C1",
            global_id="8CW00000000000000000C1",
            ifc_class="IfcCurtainWall",
            category="curtain_wall",
            role="solid",
            status="missing",
            include_in_radio_scene=False,
        )
    )
    gm = GeometryModel(
        building_id=building_id,
        source_sha256="0" * 64,
        coordinate_system=CoordinateSystem(),
        meshes=meshes,
    )
    return json.loads(gm.model_dump_json())


def _m01_document(building_id: str) -> dict:
    from modules.bim.schemas import (
        BimElement,
        BuildingModel,
        GeometryRef,
        Placement,
        SourceInfo,
        SpatialContext,
    )

    els = []
    for gid, name, z in STOREYS:
        els.append(
            BimElement(
                global_id=gid,
                ifc_class="IfcBuildingStorey",
                category="storey",
                name=name,
                attributes={"Name": name, "Elevation": z},
                spatial=SpatialContext(
                    storey_global_id=gid, storey_name=name, storey_elevation_m=z
                ),
                placement=Placement(
                    origin_m=(0.0, 0.0, z),
                    rotation_z_deg=0.0,
                    matrix_m=[[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, z], [0, 0, 0, 1]],
                ),
                geometry=GeometryRef(ref_id=gid, has_representation=False),
                source_ifc_schema="IFC4",
            )
        )
    for gid, t, name, _m, _lo, _hi in [*TWO_ROOM_ELEMENTS, SPACE]:
        els.append(
            BimElement(
                global_id=gid,
                ifc_class=t,
                category=_CATEGORY[t],
                name=name,
                spatial=SpatialContext(
                    storey_global_id=STOREYS[0][0],
                    storey_name=STOREYS[0][1],
                    storey_elevation_m=STOREYS[0][2],
                ),
                geometry=GeometryRef(ref_id=gid, has_representation=True),
                source_ifc_schema="IFC4",
            )
        )
    bm = BuildingModel(
        building_id=building_id,
        length_unit_scale_m=1.0,
        elements=els,
        source=SourceInfo(
            file_name="synthetic.ifc", sha256="0" * 64, size_bytes=0, ifc_schema="IFC4"
        ),
    )
    return json.loads(bm.model_dump_json())


def make_two_room_building(
    storage_root: str | Path,
    building_id: str = "bld_synthetic01",
    geometry_json_style: str = "m02",
    with_storeys: bool = True,
) -> Path:
    gdir = Path(storage_root) / "geometry" / building_id
    mdir = gdir / "meshes"
    mdir.mkdir(parents=True, exist_ok=True)
    all_recs = [*TWO_ROOM_ELEMENTS, SPACE]
    for gid, _t, _n, _m, lo, hi in all_recs:
        write_ply(mdir / f"{gid}.ply", *box(lo, hi))
    if geometry_json_style == "m02":
        doc = _m02_document(building_id, all_recs)
    else:
        key = "meshes" if geometry_json_style == "meshes_legacy" else geometry_json_style
        doc = {
            "building_id": building_id,
            "units": "m",
            key: [
                {
                    "global_id": gid,
                    "ifc_type": t,
                    "name": name,
                    "material_class": matc,
                    "mesh_path": f"meshes/{gid}.ply",
                }
                for gid, t, name, matc, _lo, _hi in all_recs
            ],
        }
    (gdir / "geometry.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
    if with_storeys:
        bdir = Path(storage_root) / "bim" / building_id
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "building.json").write_text(
            json.dumps(_m01_document(building_id), indent=2), encoding="utf-8"
        )
    return gdir


def two_room_config_dict(radio_materials_file: str) -> dict:
    return {
        "scenario_id": "baseline",
        "simulation": {"frequency_hz": 5.0e9},
        "transmitters": [{"id": "AP_001", "position": [2.0, 3.0, 2.5], "power_dbm": 20}],
        "receiver_grid": {
            "resolution_m": 0.5,
            "height_m": 1.2,
            "floor_z_m": 0.0,
            "bounds_xy": [0.0, 0.0, 10.0, 6.0],
        },
        "ray_tracing": {"max_depth": 3, "samples_per_tx": 100_000},
        "radio_materials_file": radio_materials_file,
    }
