"""M07 acceptance on the REAL building's M01/M02 outputs (no Sionna needed).

The developer's storage is never modified: M01/M02 outputs are symlinked into a temporary storage and
scenarios are created there. Reported as NOT RUN when the M02 output does not exist.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from modules.scenarios.manager import ScenarioManager, ScenarioValidationError, geometry_sha256
from modules.scene.builder import SceneBuilder, load_config

ROOT = Path(__file__).resolve().parents[2]
STORAGE = ROOT / "storage"
DOOR = (
    "2UMN_OQKrAshZl3dHPulEv"  # M_Double-Flush 1730 x 2134 mm, west side of Lobby 102 (Entry Level)
)


def _real_building_id() -> str | None:
    for bj in sorted((STORAGE / "bim").glob("*/building.json")):
        try:
            src = json.loads(bj.read_text(encoding="utf-8")).get("source", {}).get("file_name")
        except (OSError, json.JSONDecodeError):
            continue
        if (
            src == "BuildingBIMModel.ifc"
            and (STORAGE / "geometry" / bj.parent.name / "geometry.json").is_file()
        ):
            return bj.parent.name
    return None


BID = _real_building_id()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        BID is None, reason="NOT RUN: no M01/M02 output for BuildingBIMModel.ifc in storage/"
    ),
]


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("storage")
    for sub in ("geometry", "bim"):
        (tmp / sub).mkdir()
        (tmp / sub / BID).symlink_to(STORAGE / sub / BID, target_is_directory=True)
    src_sha = geometry_sha256(STORAGE / "geometry" / BID)
    m = ScenarioManager(tmp, ROOT, ROOT / "configs" / "radio_materials.yaml")
    m.ensure_baseline(BID)
    bim = json.loads((STORAGE / "bim" / BID / "building.json").read_text(encoding="utf-8"))
    return m, bim, src_sha, load_config(ROOT / "configs" / "scene.yaml")


def test_real_baseline_snapshot_matches_m02(env):
    m, _, src_sha, _ = env
    b = m.load(BID, "baseline")
    assert b.geometry_sha256 == src_sha == b.source_geometry_sha256


def test_real_baseline_scene_is_the_m04_reference_scene(env):
    """Same geometry version + same config -> same scene id as the scene built directly from M02, so
    the M05 reference simulations stay associated with scenario `baseline`."""
    m, _, _, cfg = env
    via, _ = m.build_scene(BID, "baseline", cfg)
    direct = SceneBuilder(m.storage_root, ROOT).build(BID, cfg)
    assert via.ok and via.manifest.scene_id == direct.manifest.scene_id


def test_real_door_open_scenario(env):
    m, bim, src_sha, cfg = env
    door = next(e for e in bim["elements"] if e["global_id"] == DOOR)
    assert door["ifc_class"] == "IfcDoor"
    c = m.create(
        BID,
        "baseline",
        [{"op": "set_door_state", "door_id": DOOR, "state": "open"}],
        "lobby west door open",
    )
    assert c.open_doors == [DOOR] and not [i for i in c.issues if i.severity != "INFO"]
    base, _ = m.build_scene(BID, "baseline", cfg)
    s, _ = m.build_scene(BID, c.scenario_id, cfg, base.manifest.receiver_grid)
    assert s.ok and s.manifest.receiver_grid == base.manifest.receiver_grid
    assert {o.global_id for o in base.manifest.objects} - {
        o.global_id for o in s.manifest.objects
    } == {DOOR}
    assert geometry_sha256(STORAGE / "geometry" / BID) == src_sha  # developer's M02 untouched
    assert m.reproduce(BID, c.scenario_id)["reproduced"]


def test_real_wall_rules_use_ifc_properties(env):
    m, bim, _, _ = env
    walls = [e for e in bim["elements"] if e["ifc_class"] == "IfcWall"]
    hosts = {r["target_global_id"] for r in bim["relationships"] if r["kind"] == "hosted_in"}
    radio = m.radio_elements(BID, "baseline")
    ext = next(
        e["global_id"]
        for e in walls
        if (e["properties"].get("Pset_WallCommon") or {}).get("IsExternal") is True
        and e["global_id"] in radio
    )
    host = next(
        e["global_id"]
        for e in walls
        if e["global_id"] in hosts
        and e["global_id"] in radio
        and (e["properties"].get("Pset_WallCommon") or {}).get("IsExternal") is False
    )
    free = next(
        e["global_id"]
        for e in walls
        if e["global_id"] not in hosts
        and e["global_id"] in radio
        and (e["properties"].get("Pset_WallCommon") or {}).get("IsExternal") is False
        and (e["properties"].get("Pset_WallCommon") or {}).get("LoadBearing") is False
    )
    for gid, code in ((ext, "WALL_IS_EXTERNAL"), (host, "WALL_HOSTS_ELEMENTS")):
        with pytest.raises(ScenarioValidationError) as ei:
            m.create(BID, "baseline", [{"op": "remove_partition", "element_id": gid}], "x")
        assert code in {i.code for i in ei.value.issues}
    ok = m.create(
        BID, "baseline", [{"op": "remove_partition", "element_id": free}], "remove partition"
    )
    assert ok.removed_element_ids == [free] and not [i for i in ok.issues if i.severity != "INFO"]


def test_real_partition_validation_catches_overlaps(env):
    m, _, _, _ = env
    issues = m.validate(
        BID,
        "baseline",
        [
            {
                "op": "add_partition",
                "start_xy": [7.2, 20.0],
                "end_xy": [16.2, 20.0],
                "storey": "01 - Entry Level",
            }
        ],
    )
    assert "PARTITION_BLOCKS_DOOR" in {i.code for i in issues}  # a lobby door lies on y = 20 m
    issues = m.validate(
        BID,
        "baseline",
        [
            {
                "op": "add_partition",
                "start_xy": [7.2, 21.0],
                "end_xy": [16.2, 21.0],
                "storey": "01 - Entry Level",
            }
        ],
    )
    assert "PARTITION_MAY_OVERLAP_ELEMENT" in {
        i.code for i in issues
    }  # runs through the west lobby wall


def test_real_partition_in_the_lobby(env):
    m, _, _, cfg = env
    op = {
        "op": "add_partition",
        "start_xy": [7.8, 21.0],
        "end_xy": [16.2, 21.0],
        "storey": "01 - Entry Level",
        "material_class": "plasterboard",
        "name": "lobby split",
    }
    c = m.create(BID, "baseline", [op], "lobby split")
    assert not [i for i in c.issues if i.severity != "INFO"], c.issues  # free line, no door crossed
    det = c.modifications[0].details
    assert det["base_z_m"] == pytest.approx(0.0) and 2.0 < det["top_z_m"] <= 3.8 + 1e-6
    base, _ = m.build_scene(BID, "baseline", cfg)
    s, _ = m.build_scene(BID, c.scenario_id, cfg, base.manifest.receiver_grid)
    assert s.ok, [i for i in s.manifest.issues if i.severity == "ERROR"]
    assert len(s.manifest.objects) == len(base.manifest.objects) + 1
