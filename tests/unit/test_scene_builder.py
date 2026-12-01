"""M04 unit tests - geometry loading and full scene build on a synthetic building (no Sionna)."""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest

from modules.scene.builder import SceneBuilder
from modules.scene.geometry_loader import GeometryNotFound, load_geometry
from modules.scene.ply_io import read_ply, write_ply
from modules.scene.schemas import SceneConfig, SceneManifest
from modules.scene.testing import (
    TWO_ROOM_ELEMENTS,
    make_two_room_building,
    two_room_config_dict,
)
from modules.scene.xml_writer import object_name_for

ROOT = Path(__file__).resolve().parents[2]
MAPPING = str(ROOT / "configs" / "radio_materials.yaml")
BID = "bld_synthetic01"


@pytest.fixture
def storage(tmp_path):
    make_two_room_building(tmp_path, BID)
    return tmp_path


def _cfg(**over) -> SceneConfig:
    d = two_room_config_dict(MAPPING)
    for k, v in over.items():
        d[k] = v
    return SceneConfig.model_validate(d)


def _build(storage, cfg=None):
    return SceneBuilder(storage_root=storage, project_root=ROOT).build(BID, cfg or _cfg())


def _tree_hash(d: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(d.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(d)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


# ----------------------------- geometry loader ---------------------------- #
def test_loader_reads_m02_export(storage):
    """Real M02 contract: radio class in material.em_material, include_in_radio_scene honoured."""
    els, issues, gdir = load_geometry(storage, BID)
    assert len(els) == len(TWO_ROOM_ELEMENTS)  # space volume + untessellated curtain wall excluded
    assert not [i for i in issues if i.severity == "ERROR"]
    assert "ELEMENT_EXCLUDED_BY_M02" in {i.code for i in issues}
    door = next(e for e in els if e.global_id == "4DOOR000000000000000D1")
    assert door.ifc_type == "IfcDoor" and door.material_class == "wood"
    assert door.material_status == "assumed_from_name"
    assert door.name is None  # M02 carries no names; the builder joins them from M01
    assert Path(door.ply_path).is_file()
    part = next(e for e in els if e.global_id == "3PART000000000000000p1")
    assert part.material_class == "plasterboard"


def test_loader_reads_legacy_elements_layout(tmp_path):
    make_two_room_building(tmp_path, BID, geometry_json_style="elements")
    els, _, _ = load_geometry(tmp_path, BID)
    assert len(els) == len(TWO_ROOM_ELEMENTS) + 1  # legacy layout has no M02 flags: space kept here...
    assert next(e for e in els if e.name == "D01").material_class == "wood"
    res = _build(tmp_path)
    assert "IfcSpace" not in {o.ifc_type for o in res.manifest.objects}  # ...and dropped by the builder


def test_loader_accepts_dict_keyed_by_global_id(tmp_path):
    gdir = make_two_room_building(tmp_path, BID, geometry_json_style="elements")
    doc = json.loads((gdir / "geometry.json").read_text())
    doc["elements"] = {r.pop("global_id"): r for r in doc["elements"]}
    (gdir / "geometry.json").write_text(json.dumps(doc))
    els, _, _ = load_geometry(tmp_path, BID)
    assert len(els) == len(TWO_ROOM_ELEMENTS) + 1


def test_loader_falls_back_to_ply_files(tmp_path):
    gdir = make_two_room_building(tmp_path, BID)
    (gdir / "geometry.json").unlink()
    els, issues, _ = load_geometry(tmp_path, BID)
    assert len(els) == len(TWO_ROOM_ELEMENTS) + 1
    assert all(e.ifc_type == "Unknown" for e in els)
    assert "GEOMETRY_JSON_MISSING" in {i.code for i in issues}


def test_loader_reports_missing_mesh(tmp_path):
    gdir = make_two_room_building(tmp_path, BID)
    (gdir / "meshes" / "4DOOR000000000000000D1.ply").unlink()
    els, issues, _ = load_geometry(tmp_path, BID)
    assert "4DOOR000000000000000D1" not in {e.global_id for e in els}
    assert any(i.code == "ELEMENT_NO_MESH" and i.global_id == "4DOOR000000000000000D1" for i in issues)


def test_loader_unknown_building(tmp_path):
    with pytest.raises(GeometryNotFound):
        load_geometry(tmp_path, "bld_nope")


# ----------------------------- build -------------------------------------- #
def test_build_synthetic_scene_is_valid(storage):
    res = _build(storage)
    m = res.manifest
    assert res.ok, [i for i in m.issues if i.severity == "ERROR"]
    assert len(m.objects) == len(TWO_ROOM_ELEMENTS)
    for f in ("scene.xml", "scene_manifest.json", "scene_config.yaml",
              "radio_materials.snapshot.yaml", "validation_report.md"):
        assert (res.scene_dir / f).is_file(), f


def test_space_never_in_radio_scene(storage):
    m = _build(storage).manifest
    assert "IfcSpace" not in {o.ifc_type for o in m.objects}
    assert "6SPACE00000000000000S1" not in {o.global_id for o in m.objects}


def test_global_ids_preserved_and_names_safe(storage):
    m = _build(storage).manifest
    assert {o.global_id for o in m.objects} == {e[0] for e in TWO_ROOM_ELEMENTS}
    ceil = next(o for o in m.objects if o.global_id.startswith("1CEIL$"))
    assert "$" not in ceil.object_name and ceil.object_name == object_name_for(ceil.global_id)
    assert all(o.shape_id == "mesh-" + o.object_name for o in m.objects)


def test_scene_xml_is_well_formed_and_consistent(storage):
    res = _build(storage)
    root = ET.parse(res.scene_dir / "scene.xml").getroot()
    assert root.tag == "scene" and root.get("version") == "2.1.0"
    bsdfs = {b.get("id"): b for b in root.findall("bsdf")}
    assert all(b.get("type") == "itu-radio-material" for b in bsdfs.values())
    shapes = root.findall("shape")
    assert len(shapes) == len(res.manifest.objects)
    for s in shapes:
        assert s.get("type") == "ply"
        ref = s.find("ref").get("id")
        assert ref in bsdfs, f"dangling material ref {ref}"
        fname = s.find("string[@name='filename']").get("value")
        ply = (res.scene_dir / fname).resolve()
        assert ply.is_file(), fname  # relative path resolves from the XML directory
        assert read_ply(ply).n_triangles > 0


def test_material_assignment(storage):
    m = _build(storage).manifest
    by_gid = {o.global_id: o for o in m.objects}
    mats = {r.material_id: r for r in m.radio_materials}
    assert mats[by_gid["4DOOR000000000000000D1"].radio_material_id].itu_type == "wood"
    assert mats[by_gid["5WIN0000000000000000W1"].radio_material_id].itu_type == "glass"
    assert mats[by_gid["3PART000000000000000p1"].radio_material_id].itu_type == "plasterboard"
    # Wall E has no material class -> IFC-type fallback, recorded as such
    wall_e = mats[by_gid["2WALLE00000000000000a4"].radio_material_id]
    assert "ifc_type:IfcWall" in wall_e.resolved_from
    assert sum(r.n_objects for r in m.radio_materials) == len(m.objects)
    assert "MATERIAL_ASSUMPTION" in {i.code for i in m.issues}


def test_coordinates_preserved(storage):
    m = _build(storage).manifest
    np.testing.assert_allclose(m.bbox_min, (-0.2, -0.2, -1.0), atol=1e-5)  # footing bottom
    np.testing.assert_allclose(m.bbox_max, (10.2, 6.2, 3.25), atol=1e-5)
    door = next(o for o in m.objects if o.name == "D01")
    np.testing.assert_allclose(door.bbox_min, (4.98, 2.0, 0.0), atol=1e-5)


def test_transmitter_and_receiver_recorded(storage):
    m = _build(storage).manifest
    assert [t.id for t in m.transmitters] == ["AP_001"]
    assert m.transmitters[0].position == (2.0, 3.0, 2.5)
    g = m.receiver_grid
    assert (g.n_cells_x, g.n_cells_y) == (20, 12)
    assert g.center == (5.0, 3.0, 1.2)


def test_manifest_reload(storage):
    res = _build(storage)
    again = SceneManifest.model_validate_json((res.scene_dir / "scene_manifest.json").read_text())
    assert again == res.manifest


def test_scene_id_deterministic_and_input_sensitive(tmp_path):
    make_two_room_building(tmp_path, BID)
    a = _build(tmp_path).manifest.scene_id
    assert _build(tmp_path).manifest.scene_id == a  # same inputs -> same id
    assert _build(tmp_path, _cfg(simulation={"frequency_hz": 3.5e9})).manifest.scene_id != a
    v = np.array([[4.98, 2, 0], [5.02, 2, 0], [5.02, 3, 0], [4.98, 3, 2.1]])
    write_ply(tmp_path / "geometry" / BID / "meshes" / "4DOOR000000000000000D1.ply", v, np.array([[0, 1, 2], [0, 2, 3]]))
    assert _build(tmp_path).manifest.scene_id != a  # geometry change -> new id


def test_rebuild_from_saved_config(storage):
    res = _build(storage)
    from modules.scene.builder import load_config

    cfg2 = load_config(res.scene_dir / "scene_config.yaml")
    assert _build(storage, cfg2).manifest.scene_id == res.manifest.scene_id


def test_m02_geometry_never_modified(storage):
    gdir = storage / "geometry" / BID
    before = _tree_hash(gdir)
    _build(storage)
    assert _tree_hash(gdir) == before


# ----------------------------- rejection ---------------------------------- #
def test_millimetre_geometry_rejected(tmp_path):
    gdir = make_two_room_building(tmp_path, BID)
    for ply in (gdir / "meshes").glob("*.ply"):
        m = read_ply(ply)
        write_ply(ply, m.vertices * 1000.0, m.faces)
    res = _build(tmp_path)
    assert not res.ok
    assert "UNITS_SUSPECT" in {i.code for i in res.manifest.issues if i.severity == "ERROR"}


def test_unsupported_material_frequency_rejected(tmp_path):
    make_two_room_building(tmp_path, BID)
    res = _build(tmp_path, _cfg(simulation={"frequency_hz": 0.5e9}))  # concrete ITU model starts at 1 GHz
    assert not res.ok
    assert "MATERIAL_FREQUENCY_UNSUPPORTED" in {i.code for i in res.manifest.issues}


def test_invalid_mesh_is_skipped_not_fatal(tmp_path):
    gdir = make_two_room_building(tmp_path, BID)
    (gdir / "meshes" / "5WIN0000000000000000W1.ply").write_bytes(b"garbage")
    res = _build(tmp_path)
    assert res.ok
    assert "5WIN0000000000000000W1" not in {o.global_id for o in res.manifest.objects}
    assert any(i.code == "MESH_UNREADABLE" for i in res.manifest.issues)


def test_empty_geometry_rejected(tmp_path):
    gdir = tmp_path / "geometry" / BID
    (gdir / "meshes").mkdir(parents=True)
    (gdir / "geometry.json").write_text('{"elements": []}')
    res = _build(tmp_path)
    assert not res.ok
    assert {"GEOMETRY_EMPTY", "SCENE_EMPTY"} <= {i.code for i in res.manifest.issues}


def test_transmitter_outside_building_warns(storage):
    res = _build(storage, _cfg(transmitters=[{"id": "AP_X", "position": [50, 50, 2.5]}]))
    assert res.ok  # a warning, not an error: outdoor APs are legitimate
    assert "TX_OUTSIDE_BBOX" in {i.code for i in res.manifest.issues}


def test_transmitter_inside_wall_rejected(storage):
    # M04 r2: closed meshes get an exact point-in-solid test -> ERROR (was a bbox WARNING)
    res = _build(storage, _cfg(transmitters=[{"id": "AP_W", "position": [5.0, 1.0, 1.5]}]))
    assert not res.ok
    errs = [i for i in res.manifest.issues if i.code == "TX_INSIDE_ELEMENT"]
    assert errs and errs[0].global_id == "3PART000000000000000p1"


def test_transmitter_next_to_wall_accepted(storage):
    res = _build(storage, _cfg(transmitters=[{"id": "AP_N", "position": [4.9, 1.0, 1.5]}]))
    assert res.ok and "TX_INSIDE_ELEMENT" not in {i.code for i in res.manifest.issues}


def test_z_range_selects_storey(storage):
    res = _build(storage, _cfg(geometry={"z_range_m": [3.1, 4.0]}))
    assert {o.name for o in res.manifest.objects} == {"Ceiling"}


def test_type_filter_and_exclusion(storage):
    res = _build(storage, _cfg(geometry={"include_ifc_types": ["IfcWall"],
                                         "exclude_global_ids": ["2WALLE00000000000000a4"]}))
    assert {o.ifc_type for o in res.manifest.objects} == {"IfcWall"}
    assert len(res.manifest.objects) == 5
