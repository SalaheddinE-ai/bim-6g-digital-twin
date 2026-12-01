"""M04 unit tests - configuration contracts, PLY I/O, materials, receiver grid."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from modules.scene import materials as mat
from modules.scene.geometry_loader import normalize_ifc_type
from modules.scene.ply_io import Mesh, PlyError, read_ply, validate_mesh, write_ply
from modules.scene.receiver_grid import build_grid, cell_centers
from modules.scene.schemas import (
    RadioMaterialEntry,
    ReceiverGridSettings,
    SceneConfig,
    SceneElement,
    TransmitterSettings,
)
from modules.scene.testing import box, two_room_config_dict

ROOT = Path(__file__).resolve().parents[2]
MAPPING = ROOT / "configs" / "radio_materials.yaml"


# ----------------------------- config ------------------------------------- #
def test_example_config_file_is_valid():
    from modules.scene.builder import load_config

    cfg = load_config(ROOT / "configs" / "scene.yaml")
    assert cfg.simulation.frequency_hz == 5.0e9
    assert cfg.transmitters[0].id == "AP_001"


def test_config_defaults_and_roundtrip():
    cfg = SceneConfig.model_validate(two_room_config_dict(str(MAPPING)))
    again = SceneConfig.model_validate(cfg.model_dump(mode="json"))
    assert again == cfg
    assert cfg.receiver_grid.resolution_m == 0.5


@pytest.mark.parametrize("freq", [0.0, -5e9, 5e5, 2e11])
def test_frequency_out_of_range_rejected(freq):
    d = two_room_config_dict(str(MAPPING))
    d["simulation"]["frequency_hz"] = freq
    with pytest.raises(ValidationError):
        SceneConfig.model_validate(d)


def test_duplicate_transmitter_ids_rejected():
    d = two_room_config_dict(str(MAPPING))
    d["transmitters"] = d["transmitters"] * 2
    with pytest.raises(ValidationError, match="duplicate"):
        SceneConfig.model_validate(d)


def test_no_transmitter_rejected():
    d = two_room_config_dict(str(MAPPING))
    d["transmitters"] = []
    with pytest.raises(ValidationError):
        SceneConfig.model_validate(d)


@pytest.mark.parametrize("bad", [
    {"id": "AP 1", "position": [0, 0, 0]},             # space in id
    {"id": "AP1", "position": [0, 0]},                 # 2D position
    {"id": "AP1", "position": [0, float("nan"), 1]},   # NaN
    {"id": "AP1", "position": [0, 0, 1], "power_dbm": 100},
])
def test_invalid_transmitter_rejected(bad):
    with pytest.raises(ValidationError):
        TransmitterSettings.model_validate(bad)


def test_unknown_config_key_rejected():
    d = two_room_config_dict(str(MAPPING))
    d["simulaton"] = {}  # typo must not be silently ignored
    with pytest.raises(ValidationError):
        SceneConfig.model_validate(d)


def test_bad_bounds_rejected():
    with pytest.raises(ValidationError):
        ReceiverGridSettings(bounds_xy=(5, 0, 1, 6))


# ----------------------------- PLY ---------------------------------------- #
def test_ply_binary_roundtrip(tmp_path):
    v, f = box((0, 0, 0), (1, 2, 3))
    write_ply(tmp_path / "b.ply", v, f)
    m = read_ply(tmp_path / "b.ply")
    assert m.n_vertices == 8 and m.n_triangles == 12
    lo, hi = m.bbox()
    np.testing.assert_allclose(lo, [0, 0, 0])
    np.testing.assert_allclose(hi, [1, 2, 3])
    assert validate_mesh(m) == []


def test_ply_ascii_with_quads_and_extra_props(tmp_path):
    p = tmp_path / "q.ply"
    p.write_text(
        "ply\nformat ascii 1.0\ncomment test\nelement vertex 4\n"
        "property float x\nproperty float y\nproperty float z\nproperty uchar red\n"
        "element face 1\nproperty list uchar int vertex_indices\nend_header\n"
        "0 0 0 255\n1 0 0 255\n1 1 0 255\n0 1 0 255\n4 0 1 2 3\n"
    )
    m = read_ply(p)
    assert m.n_triangles == 2  # quad fan-triangulated


def test_ply_bad_magic_and_missing(tmp_path):
    p = tmp_path / "x.ply"
    p.write_text("solid stl\n")
    with pytest.raises(PlyError):
        read_ply(p)
    with pytest.raises(PlyError):
        read_ply(tmp_path / "missing.ply")


def test_validate_mesh_detects_problems():
    assert validate_mesh(Mesh(np.zeros((0, 3)), np.zeros((0, 3), int)))[0][0] == "MESH_EMPTY"
    v = np.array([[0, 0, 0], [1, 0, 0], [2, 0, 0]], float)  # collinear
    assert validate_mesh(Mesh(v, np.array([[0, 1, 2]])))[0][0] == "MESH_ALL_DEGENERATE"
    assert validate_mesh(Mesh(v, np.array([[0, 1, 5]])))[0][0] == "MESH_BAD_INDEX"
    v2 = v.copy(); v2[0, 0] = np.nan
    codes = [c for c, _ in validate_mesh(Mesh(v2, np.array([[0, 1, 2]])))]
    assert "MESH_NON_FINITE" in codes


# ----------------------------- materials ---------------------------------- #
def test_mapping_file_loads_and_uses_known_itu_types():
    m = mat.load_mapping(MAPPING)
    for e in [*m.by_material_class.values(), *m.by_ifc_type.values(), m.default]:
        assert e.itu_type in mat.ITU_BANDS_GHZ
        assert mat.itu_supports(e.itu_type, 5e9), e.itu_type


def test_mapping_rejects_unknown_itu_type(tmp_path):
    p = tmp_path / "rm.yaml"
    p.write_text("default: {itu_type: unobtainium, thickness_m: 0.1}\n")
    with pytest.raises(ValueError, match="unknown ITU"):
        mat.load_mapping(p)


def test_material_resolution_order():
    m = mat.load_mapping(MAPPING)
    el = lambda mc, t: SceneElement(global_id="x", ifc_type=t, material_class=mc, ply_path="/x.ply")
    assert mat.resolve(el("Glass", "IfcWall"), m)[1] == "material_class:glass"      # class wins
    assert mat.resolve(el("Plaster-Board", "IfcWall"), m)[1] == "ifc_type:IfcWall"  # no such class -> IFC fallback
    assert mat.resolve(el("PLASTERBOARD", "IfcWall"), m)[0].itu_type == "plasterboard"  # case-insensitive
    assert mat.resolve(el(None, "IfcDoor"), m) == (m.by_ifc_type["IfcDoor"], "ifc_type:IfcDoor")
    assert mat.resolve(el("unknown-stuff", "IfcFoo"), m)[1] == "default"


def test_material_id_is_stable():
    e = RadioMaterialEntry(itu_type="concrete", thickness_m=0.2)
    assert mat.material_id(e) == "mat-itu_concrete_200mm"


def test_frequency_band_check():
    entries = {"a": RadioMaterialEntry(itu_type="brick", thickness_m=0.1),
               "b": RadioMaterialEntry(itu_type="floorboard", thickness_m=0.02)}
    assert [i.code for i in mat.check_frequency(entries, 30e9)] == ["MATERIAL_FREQUENCY_UNSUPPORTED"]  # floorboard
    assert len(mat.check_frequency(entries, 60e9)) == 1  # brick out (1-40), floorboard ok (50-100)


@pytest.mark.parametrize("raw,expected", [
    ("wall", "IfcWall"), ("curtain_wall", "IfcCurtainWall"), ("IfcDoor", "IfcDoor"),
    ("IFCWINDOW", "IfcWindow"), ("IFCWALLSTANDARDCASE", "IfcWallStandardCase"), (None, "Unknown"),
])
def test_normalize_ifc_type(raw, expected):
    assert normalize_ifc_type(raw) == expected


# ----------------------------- receiver grid ------------------------------ #
def test_grid_snaps_to_whole_cells():
    s = ReceiverGridSettings(resolution_m=0.5, height_m=1.2, floor_z_m=0.0)
    g, issues = build_grid(s, np.array([0.0, 0.0, -0.25]), np.array([10.2, 6.1, 3.25]))
    assert (g.n_cells_x, g.n_cells_y) == (21, 13)
    assert g.size == (10.5, 6.5)
    assert g.z_m == pytest.approx(1.2)
    assert issues == []
    c = cell_centers(g)
    assert c.shape == (13, 21, 3)
    assert c[0, 0, 0] == pytest.approx(0.25) and c[0, 0, 1] == pytest.approx(0.25)


def test_grid_floor_defaults_to_bbox_min():
    g, _ = build_grid(ReceiverGridSettings(height_m=1.0), np.array([0, 0, 2.0]), np.array([4, 4, 5.0]))
    assert g.z_m == pytest.approx(3.0)


def test_grid_too_large_is_error():
    s = ReceiverGridSettings(resolution_m=0.1, max_cells=100)
    _, issues = build_grid(s, np.zeros(3), np.array([10, 10, 3.0]))
    assert [i.code for i in issues if i.severity == "ERROR"] == ["GRID_TOO_LARGE"]


def test_grid_outside_building_warns():
    s = ReceiverGridSettings(floor_z_m=10.0, bounds_xy=(100, 100, 110, 110))
    _, issues = build_grid(s, np.zeros(3), np.array([10, 10, 3.0]))
    assert {"GRID_OUTSIDE_BBOX_Z", "GRID_OUTSIDE_BBOX_XY"} <= {i.code for i in issues}
