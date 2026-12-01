"""M04 acceptance on the REAL building's M01/M02 outputs (no Sionna needed).

Uses storage/{geometry,bim}/<building_id>/ produced by scripts/build_geometry.py for
tests/fixtures/real_ifc/BuildingBIMModel.ifc. Inputs are symlinked into a temp storage,
so the developer's storage/scenes is never touched. Reported as NOT RUN when the M02
output does not exist yet.

The expected counts are what M02 itself recorded for this file (geometry.json counts),
i.e. a consistency check between modules, not a quality target.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from modules.scene.builder import SceneBuilder, load_config

ROOT = Path(__file__).resolve().parents[2]
STORAGE = ROOT / "storage"


def _real_building_id() -> str | None:
    for bj in sorted((STORAGE / "bim").glob("*/building.json")):
        try:
            src = json.loads(bj.read_text(encoding="utf-8")).get("source", {}).get("file_name")
        except (OSError, json.JSONDecodeError):
            continue
        bid = bj.parent.name
        if (
            src == "BuildingBIMModel.ifc"
            and (STORAGE / "geometry" / bid / "geometry.json").is_file()
        ):
            return bid
    return None


BID = _real_building_id()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        BID is None,
        reason="NOT RUN: no M01/M02 output for BuildingBIMModel.ifc in storage/ "
        "(run scripts/build_geometry.py tests/fixtures/real_ifc/BuildingBIMModel.ifc)",
    ),
]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("storage")
    for sub in ("geometry", "bim"):
        (tmp / sub).mkdir()
        (tmp / sub / BID).symlink_to(STORAGE / sub / BID, target_is_directory=True)
    cfg = load_config(ROOT / "configs" / "scene.yaml")
    res = SceneBuilder(storage_root=tmp, project_root=ROOT).build(BID, cfg)
    geo = json.loads((STORAGE / "geometry" / BID / "geometry.json").read_text(encoding="utf-8"))
    return res, geo, cfg


def test_real_scene_valid(built):
    res, _, _ = built
    assert res.ok, [i for i in res.manifest.issues if i.severity == "ERROR"]


def test_real_scene_matches_m02_radio_selection(built):
    res, geo, _ = built
    radio = {r["global_id"] for r in geo["meshes"] if r["include_in_radio_scene"]}
    assert {o.global_id for o in res.manifest.objects} == radio


def test_real_scene_uses_m02_em_materials(built):
    """Regression: 476/476 objects used to fall back to IFC type."""
    res, geo, _ = built
    em = {
        r["global_id"]: (r["material"] or {}).get("em_material")
        for r in geo["meshes"]
        if r["include_in_radio_scene"]
    }
    mats = {m.material_id: m.itu_type for m in res.manifest.radio_materials}
    for o in res.manifest.objects:
        if em[o.global_id]:
            assert o.material_resolved_from == f"material_class:{em[o.global_id]}", o.global_id
    got = Counter(mats[o.radio_material_id] for o in res.manifest.objects)
    expected = Counter(v for v in em.values() if v)
    assert got == expected  # e.g. plasterboard 122, concrete 212, wood 83, glass 41, metal 18


def test_real_scene_receiver_plane_above_entry_floor(built):
    """Regression: plane was at z=-0.02 m (lowest point = footings at -1.22 m)."""
    res, _, cfg = built
    g = res.manifest.receiver_grid
    assert g.floor_source.startswith("storey")
    tx_z = cfg.transmitters[0].position[2]
    floors = [s.elevation_m for s in res.manifest.storeys if s.elevation_m <= tx_z]
    assert g.floor_z_m == pytest.approx(max(floors))
    assert g.z_m == pytest.approx(g.floor_z_m + cfg.receiver_grid.height_m)
    codes = {i.code for i in res.manifest.issues}
    assert "GRID_INSIDE_SLAB" not in codes and "FLOOR_FROM_GEOMETRY_MIN" not in codes


def test_real_scene_transmitter_not_inside_element(built):
    res, _, _ = built
    assert "TX_INSIDE_ELEMENT" not in {i.code for i in res.manifest.issues}


def test_real_scene_names_from_m01(built):
    res, _, _ = built
    named = sum(o.name is not None for o in res.manifest.objects)
    assert named == len(res.manifest.objects)
