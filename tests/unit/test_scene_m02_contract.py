"""M04 r2 - contract with the REAL M02/M01 outputs, receiver floor, exact TX checks.

Regression tests for defects found on BuildingBIMModel (scene scn_d2483bdcaee5):
  * M02 radio class lives in material.em_material -> was ignored, 476/476 objects fell back
    to IFC type (plasterboard partitions became 20 cm concrete);
  * receiver floor = lowest geometry point (footings, -1.22 m) -> grid at z=-0.02 m, in the slab;
  * element names missing (M02 geometry.json has none).
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import yaml

from modules.scene.builder import SceneBuilder
from modules.scene.ply_io import Mesh, contains_point, is_closed
from modules.scene.schemas import SceneConfig
from modules.scene.testing import box, make_two_room_building, two_room_config_dict

ROOT = Path(__file__).resolve().parents[2]
MAPPING = str(ROOT / "configs" / "radio_materials.yaml")
BID = "bld_synthetic01"


def _cfg(**over) -> SceneConfig:
    d = two_room_config_dict(MAPPING)
    d["receiver_grid"] = {"resolution_m": 0.5, "height_m": 1.2, "bounds_xy": [0.0, 0.0, 10.0, 6.0]}
    for k, v in over.items():
        d[k] = v
    return SceneConfig.model_validate(d)


def _build(storage, cfg=None):
    return SceneBuilder(storage_root=storage, project_root=ROOT).build(BID, cfg or _cfg())


def _codes(res, sev=None):
    return {i.code for i in res.manifest.issues if sev is None or i.severity == sev}


@pytest.fixture
def storage(tmp_path):
    make_two_room_building(tmp_path, BID)
    return tmp_path


# ----------------------------------------------------------------- materials
def test_m02_em_material_drives_radio_material(storage):
    m = _build(storage).manifest
    by_gid = {o.global_id: o for o in m.objects}
    mats = {r.material_id: r for r in m.radio_materials}
    part = mats[by_gid["3PART000000000000000p1"].radio_material_id]
    assert part.itu_type == "plasterboard" and "material_class:plasterboard" in part.resolved_from
    assert mats[by_gid["5WIN0000000000000000W1"].radio_material_id].itu_type == "glass"
    assert mats[by_gid["4DOOR000000000000000D1"].radio_material_id].itu_type == "wood"
    # Wall E has no M02 material -> IFC-type fallback, and that is the only fallback
    wall_e = mats[by_gid["2WALLE00000000000000a4"].radio_material_id]
    assert "ifc_type:IfcWall" in wall_e.resolved_from
    assert by_gid["2WALLE00000000000000a4"].material_resolved_from == "ifc_type:IfcWall"
    assert by_gid["3PART000000000000000p1"].material_resolved_from == "material_class:plasterboard"
    assert by_gid["3PART000000000000000p1"].material_status == "assumed_from_name"
    fallback = [
        o.global_id
        for o in m.objects
        if o.material_class is not None
        and not o.material_resolved_from.startswith("material_class:")
    ]
    assert fallback == []


def test_unmapped_m02_class_is_reported(storage):
    gj = storage / "geometry" / BID / "geometry.json"
    doc = json.loads(gj.read_text())
    rec = next(r for r in doc["meshes"] if r["global_id"] == "3PART000000000000000p1")
    rec["material"]["em_material"] = "unobtainium"
    gj.write_text(json.dumps(doc))
    res = _build(storage)
    assert "MATERIAL_CLASS_UNMAPPED" in _codes(res, "WARNING")


def test_every_m02_em_material_has_a_radio_mapping():
    """configs/materials.yaml (M02) and configs/radio_materials.yaml (M04) must stay in sync."""
    m02 = yaml.safe_load((ROOT / "configs" / "materials.yaml").read_text())["em_materials"]
    m04 = yaml.safe_load((ROOT / "configs" / "radio_materials.yaml").read_text())[
        "by_material_class"
    ]
    missing = sorted(set(m02) - set(m04))
    assert not missing, f"M02 em_materials without M04 radio mapping: {missing}"
    for k, v in m02.items():
        assert m04[k]["itu_type"] == v["itu_type"], k


def test_names_joined_from_m01(storage):
    m = _build(storage).manifest
    assert {o.name for o in m.objects} >= {"D01", "Partition", "Floor", "W01"}
    assert None not in {o.name for o in m.objects}


def test_m02_excluded_elements_never_in_scene(storage):
    m = _build(storage).manifest
    gids = {o.global_id for o in m.objects}
    assert "6SPACE00000000000000S1" not in gids and "8CW00000000000000000C1" not in gids


# ----------------------------------------------------------------- receiver floor
def test_floor_from_storey_of_transmitter(storage):
    res = _build(storage)
    g = res.manifest.receiver_grid
    assert g.floor_source == "storey_of_tx:00 - Ground"
    assert g.floor_z_m == pytest.approx(0.0) and g.z_m == pytest.approx(1.2)
    assert res.manifest.bbox_min[2] == pytest.approx(-1.0)  # footing: NOT the floor
    assert "GRID_INSIDE_SLAB" not in _codes(res)
    assert [s.name for s in res.manifest.storeys] == ["00 - Ground", "01 - Roof"]


def test_floor_follows_transmitter_storey(storage):
    res = _build(storage, _cfg(transmitters=[{"id": "AP_UP", "position": [2.0, 3.0, 4.5]}]))
    assert res.manifest.receiver_grid.floor_source == "storey_of_tx:01 - Roof"
    assert res.manifest.receiver_grid.z_m == pytest.approx(3.25 + 1.2)


def test_floor_by_storey_name_and_unknown_storey(storage):
    cfg = _cfg(receiver_grid={"resolution_m": 0.5, "height_m": 1.0, "storey": "01 - Roof"})
    g = _build(storage, cfg).manifest.receiver_grid
    assert g.floor_source == "storey:01 - Roof" and g.z_m == pytest.approx(4.25)
    res = _build(storage, _cfg(receiver_grid={"storey": "99 - Nope"}))
    assert not res.ok and "STOREY_NOT_FOUND" in _codes(res, "ERROR")


def test_tx_not_on_grid_storey_warns(storage):
    cfg = _cfg(
        receiver_grid={"storey": "00 - Ground"},
        transmitters=[{"id": "AP_UP", "position": [2.0, 3.0, 4.5]}],
    )
    assert "TX_NOT_ON_GRID_STOREY" in _codes(_build(storage, cfg), "WARNING")


def test_explicit_floor_wins(storage):
    g = _build(
        storage, _cfg(receiver_grid={"floor_z_m": 0.5, "height_m": 1.0})
    ).manifest.receiver_grid
    assert g.floor_source == "config" and g.z_m == pytest.approx(1.5)


def test_no_storey_data_falls_back_with_warning_and_slab_check(tmp_path):
    """Original defect: without storeys the floor is the footing bottom -> plane in the slab."""
    make_two_room_building(tmp_path, BID, with_storeys=False)
    res = _build(
        tmp_path, _cfg(receiver_grid={"height_m": 0.9})
    )  # -1.0 + 0.9 = -0.1 (in floor slab)
    assert res.manifest.receiver_grid.floor_source == "geometry_min"
    assert {"FLOOR_FROM_GEOMETRY_MIN", "GRID_INSIDE_SLAB"} <= _codes(res, "WARNING")


def test_origin_offset_applied_to_storeys(storage):
    gj = storage / "geometry" / BID / "geometry.json"
    doc = json.loads(gj.read_text())
    doc["coordinate_system"]["origin_offset_m"] = [100.0, 0.0, 5.0]  # world = mesh + offset
    gj.write_text(json.dumps(doc))
    bj = storage / "bim" / BID / "building.json"
    b = json.loads(bj.read_text())
    for e in b["elements"]:
        if e["ifc_class"] == "IfcBuildingStorey":
            e["placement"]["origin_m"][2] += 5.0  # storeys are in world coordinates
    bj.write_text(json.dumps(b))
    m = _build(storage).manifest
    assert m.origin_offset_m == (100.0, 0.0, 5.0)
    assert m.receiver_grid.floor_z_m == pytest.approx(0.0)  # back in the mesh frame
    assert "ORIGIN_OFFSET" in {i.code for i in m.issues}


# ----------------------------------------------------------------- exact TX containment
def test_point_in_closed_mesh():
    mesh = Mesh(*box((0, 0, 0), (1, 1, 1)))
    assert is_closed(mesh)
    assert contains_point(mesh, (0.5, 0.5, 0.5))
    assert not contains_point(mesh, (1.5, 0.5, 0.5))
    assert not contains_point(mesh, (0.5, 0.5, -0.01))
    open_mesh = Mesh(mesh.vertices, mesh.faces[2:])
    assert not is_closed(open_mesh)


def test_point_in_rotated_mesh():
    v, f = box(
        (-1, -0.1, 0), (1, 0.1, 3)
    )  # thin wall rotated by 30 deg: bbox much larger than wall
    c, s = np.cos(np.pi / 6), np.sin(np.pi / 6)
    v = v @ np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]]).T
    mesh = Mesh(v, f)
    assert contains_point(mesh, (0.0, 0.0, 1.5))
    assert not contains_point(mesh, (0.5, -0.5, 1.5))  # inside the bbox, outside the wall


# ----------------------------------------------------------------- Mitsuba XML safety (r3)
def test_scene_xml_has_no_dollar_and_meshes_are_self_contained(storage):
    """Regression (Sionna on the user's PC): Mitsuba reads `$name` in XML values as a parameter,
    and IFC GlobalIds contain '$' ('1CEIL$...', real building '...$A36mXP3nyOYI8ni2vb')."""
    res = _build(storage)
    xml = (res.scene_dir / "scene.xml").read_text()
    assert "$" not in xml
    gids = {o.global_id for o in res.manifest.objects}
    assert any("$" in g for g in gids)  # the fixture really exercises the case
    for o in res.manifest.objects:
        assert o.ply_relpath == f"meshes/{o.object_name}.ply"
        src = storage / "geometry" / BID / "meshes" / f"{o.global_id}.ply"
        assert (res.scene_dir / o.ply_relpath).read_bytes() == src.read_bytes()


def test_xml_writer_refuses_dollar():
    from modules.scene.schemas import RadioMaterialRecord, SceneObjectRecord
    from modules.scene.xml_writer import render_scene_xml

    mat = RadioMaterialRecord(material_id="mat-itu_concrete_200mm", itu_type="concrete",
                              thickness_m=0.2, status="assumption", source="t",
                              resolved_from=["default"], n_objects=1)
    obj = SceneObjectRecord(object_name="A-Sb", shape_id="mesh-A-Sb", global_id="A$b",
                            ifc_type="IfcWall", name="x$y", material_class=None,
                            radio_material_id=mat.material_id, ply_relpath="meshes/A$b.ply",
                            n_vertices=8, n_triangles=12, bbox_min=(0, 0, 0), bbox_max=(1, 1, 1))
    with pytest.raises(ValueError, match="Mitsuba"):
        render_scene_xml([obj], [mat])
    ok = obj.model_copy(update={"ply_relpath": "meshes/A-Sb.ply"})
    assert "$" not in render_scene_xml([ok], [mat])  # comments with '$' are sanitised


def test_sionna_available_does_not_import_sionna_rt():
    """Importing sionna.rt fixes the Mitsuba variant; it must happen only after ensure_variant."""
    import subprocess
    import sys

    code = ("import sys; from modules.scene.sionna_loader import sionna_available; "
            "sionna_available(); print('sionna.rt' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False"


# ----------------------------------------------------------------- Sionna name space (r4)
def test_transmitter_id_must_not_clash_with_scene_names(storage):
    """Sionna keeps objects, materials and transmitters in one name space."""
    from modules.scene.xml_writer import object_name_for

    gid = "2WALLS00000000000000a1"
    for bad in (object_name_for(gid), "itu_concrete_200mm"):
        res = _build(storage, _cfg(transmitters=[{"id": bad, "position": [2.0, 3.0, 2.5]}]))
        assert not res.ok and "TX_NAME_COLLISION" in _codes(res, "ERROR"), bad
    assert _build(storage).ok


def test_xml_writer_refuses_name_clash():
    from modules.scene.schemas import RadioMaterialRecord, SceneObjectRecord
    from modules.scene.xml_writer import render_scene_xml

    mat = RadioMaterialRecord(material_id="mat-itu_concrete_200mm", itu_type="concrete", thickness_m=0.2,
                              status="assumption", source="t", resolved_from=["default"], n_objects=1)
    obj = SceneObjectRecord(object_name="itu_concrete_200mm", shape_id="mesh-itu_concrete_200mm",
                            global_id="x", ifc_type="IfcWall", name=None, material_class=None,
                            radio_material_id=mat.material_id, ply_relpath="meshes/x.ply",
                            n_vertices=8, n_triangles=12, bbox_min=(0, 0, 0), bbox_max=(1, 1, 1))
    with pytest.raises(ValueError, match="name clash"):
        render_scene_xml([obj], [mat])
