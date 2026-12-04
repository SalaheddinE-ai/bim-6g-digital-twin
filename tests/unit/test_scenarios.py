"""M07 unit tests - scenario management (no Sionna).

Fixture: the M04 two-room building (door D01 in the partition between room A and room B) written
through the real M01/M02 schemas. Every test works in its own temporary storage.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from modules.geometry.schemas import GeometryModel
from modules.scenarios import guid
from modules.scenarios.geometry_ops import OPEN_TAG, REMOVED_TAG, partition_box
from modules.scenarios.manager import (
    BaselineSourceChanged,
    ScenarioError,
    ScenarioIntegrityError,
    ScenarioManager,
    ScenarioNotFound,
    ScenarioValidationError,
    geometry_sha256,
)
from modules.scene.builder import SceneBuilder
from modules.scene.ply_io import contains_point, is_closed, read_ply
from modules.scene.schemas import SceneConfig
from modules.scene.testing import make_two_room_building, two_room_config_dict

ROOT = Path(__file__).resolve().parents[2]
MAPPING = ROOT / "configs" / "radio_materials.yaml"
BID = "bld_synthetic01"
DOOR = "4DOOR000000000000000D1"
PART1 = "3PART000000000000000p1"  # partition south of the door (hosts the door in _with_psets)
WALL_E = "2WALLE00000000000000a4"
WALL_S = "2WALLS00000000000000a1"
WALL_W = "2WALLW00000000000000a3"  # defines the bbox xmin (-0.2 m): removing it moves the grid


def door(state: str, gid: str = DOOR) -> dict:
    return {"op": "set_door_state", "door_id": gid, "state": state}


def partition(**kw) -> dict:
    d = {
        "op": "add_partition",
        "start_xy": [3.5, 0.0],
        "end_xy": [3.5, 6.0],
        "storey": "00 - Ground",
    }
    d.update(kw)
    return d


@pytest.fixture
def storage(tmp_path):
    make_two_room_building(tmp_path, BID)
    return tmp_path


@pytest.fixture
def mgr(storage):
    m = ScenarioManager(storage, ROOT, MAPPING)
    m.ensure_baseline(BID)
    return m


def _gm(m: ScenarioManager, sid: str) -> GeometryModel:
    return GeometryModel.model_validate_json(
        (m.geometry_dir(BID, sid) / "geometry.json").read_text("utf-8")
    )


def _rec(gm: GeometryModel, gid: str):
    return next(x for x in gm.meshes if x.global_id == gid)


def _tree(p: Path) -> dict[str, bytes]:
    return {
        q.relative_to(p).as_posix(): q.read_bytes() for q in sorted(p.rglob("*")) if q.is_file()
    }


def _with_psets(storage: Path, **psets) -> None:
    """Give walls Pset_WallCommon values and make PART1 host the door (M01 hosted_in)."""
    p = storage / "bim" / BID / "building.json"
    doc = json.loads(p.read_text("utf-8"))
    for e in doc["elements"]:
        if e["global_id"] in psets:
            e["properties"]["Pset_WallCommon"] = psets[e["global_id"]]
    doc["relationships"].append(
        {
            "kind": "hosted_in",
            "source_global_id": DOOR,
            "target_global_id": PART1,
            "attributes": {"host_kind": "opening"},
        }
    )
    p.write_text(json.dumps(doc), "utf-8")


# ----------------------------------------------------------------------------------- GlobalId
def test_guid_roundtrip_and_format():
    for n in (0, 1, 2**64 + 12345, 2**128 - 1):
        g = guid.compress(n)
        assert len(g) == 22 and guid.is_valid(g) and guid.expand(g) == n
    with pytest.raises(ValueError):
        guid.compress(2**128)
    a = guid.deterministic_guid("seed")
    assert a == guid.deterministic_guid("seed") and a != guid.deterministic_guid("seed2")
    assert "$" not in a and guid.is_valid(a)
    assert guid.deterministic_guid("seed", taken={a}) != a


# ----------------------------------------------------------------------------------- baseline
def test_baseline_is_byte_identical_snapshot_and_idempotent(storage, mgr):
    src = storage / "geometry" / BID
    snap = mgr.geometry_dir(BID, "baseline")
    assert _tree(src / "meshes") == _tree(snap / "meshes")
    assert (src / "geometry.json").read_bytes() == (snap / "geometry.json").read_bytes()
    b = mgr.load(BID, "baseline")
    assert b.version == 0 and b.parent_scenario_id is None
    assert b.geometry_sha256 == b.source_geometry_sha256 == geometry_sha256(src)
    assert b.geometry_version == "g" + b.geometry_sha256[:12]
    again = mgr.ensure_baseline(BID)
    assert again.created_utc == b.created_utc  # not re-created


def test_baseline_refuses_silently_changed_m02(storage, mgr):
    (storage / "geometry" / BID / "meshes" / f"{WALL_E}.ply").write_bytes(b"changed")
    with pytest.raises(BaselineSourceChanged):
        mgr.ensure_baseline(BID)


def test_baseline_scene_equals_scene_built_from_m02(storage, mgr):
    cfg = SceneConfig.model_validate(two_room_config_dict(str(MAPPING)))
    direct = SceneBuilder(storage, ROOT).build(BID, cfg)
    via_scenario, pinned = mgr.build_scene(BID, "baseline", cfg)
    assert direct.ok and via_scenario.ok and not pinned
    assert (
        direct.manifest.scene_id == via_scenario.manifest.scene_id
    )  # same geometry version, same scene


# ----------------------------------------------------------------------------------- doors
def test_create_child_open_door(storage, mgr):
    before_m02 = _tree(storage / "geometry" / BID)
    before_base = _tree(mgr.scenario_dir(BID, "baseline"))
    c = mgr.create(BID, "baseline", [door("open")], "door open", "D01 open")
    assert c.version == 1 and c.parent_scenario_id == "baseline"
    assert c.modified_element_ids == [DOOR] == c.removed_element_ids == c.open_doors
    assert c.geometry_version != mgr.load(BID, "baseline").geometry_version
    rec = _rec(_gm(mgr, c.scenario_id), DOOR)
    assert rec.include_in_radio_scene is False and rec.excluded_reason == OPEN_TAG
    assert (
        rec.mesh_file and (mgr.geometry_dir(BID, c.scenario_id) / rec.mesh_file).is_file()
    )  # kept
    assert DOOR not in mgr.radio_elements(BID, c.scenario_id)
    assert DOOR in mgr.radio_elements(BID, "baseline")
    # originals untouched
    assert _tree(storage / "geometry" / BID) == before_m02
    assert _tree(mgr.scenario_dir(BID, "baseline")) == before_base
    assert c.modifications[0].details["previous_state"] == "closed"


def test_child_of_child_close_door_restores_baseline_geometry(mgr):
    c = mgr.create(BID, "baseline", [door("open")], "open")
    d = mgr.create(BID, c.scenario_id, [door("closed")], "closed again")
    assert d.version == 2 and d.restored_element_ids == [DOOR] and d.open_doors == []
    assert d.geometry_sha256 == mgr.load(BID, "baseline").geometry_sha256  # rollback is exact
    assert mgr.lineage(BID, d.scenario_id) == ["baseline", c.scenario_id, d.scenario_id]
    assert mgr.children(BID, c.scenario_id) == [d.scenario_id]
    assert mgr.load(BID, c.scenario_id).open_doors == [DOOR]  # parent unchanged


@pytest.mark.parametrize(
    "parent_mods, ops, code",
    [
        ([], [door("closed")], "DOOR_ALREADY_CLOSED"),
        ([door("open")], [door("open")], "DOOR_ALREADY_OPEN"),
        ([], [door("open", WALL_S)], "NOT_A_DOOR"),
        ([], [door("open", "0NOSUCHELEMENT00000000")], "UNKNOWN_ELEMENT"),
        ([], [door("open"), door("open")], "DOOR_ALREADY_OPEN"),
    ],
)
def test_invalid_door_operations_rejected_and_nothing_written(mgr, parent_mods, ops, code):
    parent = (
        mgr.create(BID, "baseline", parent_mods, "p").scenario_id if parent_mods else "baseline"
    )
    n_before = len(mgr.list(BID))
    with pytest.raises(ScenarioValidationError) as ei:
        mgr.create(BID, parent, ops, "bad")
    assert code in {i.code for i in ei.value.issues}
    assert len(mgr.list(BID)) == n_before
    assert not list(mgr.root(BID).glob(".tmp_*"))  # no half-written scenario left


def test_door_without_radio_geometry_cannot_change(storage, mgr):
    m02 = storage / "geometry" / BID / "geometry.json"
    gm = GeometryModel.model_validate_json(m02.read_text("utf-8"))
    for i, r in enumerate(gm.meshes):
        if r.global_id == DOOR:
            gm.meshes[i] = r.model_copy(
                update={"include_in_radio_scene": False, "status": "failed"}
            )
    other = storage / "other"
    shutil.copytree(storage, other / "s", ignore=shutil.ignore_patterns("scenarios"))
    (other / "s" / "geometry" / BID / "geometry.json").write_text(
        gm.model_dump_json(indent=2), "utf-8"
    )
    m = ScenarioManager(other / "s", ROOT, MAPPING)
    m.ensure_baseline(BID)
    with pytest.raises(ScenarioValidationError) as ei:
        m.create(BID, "baseline", [door("open")], "x")
    assert {i.code for i in ei.value.issues} == {"DOOR_NOT_IN_RADIO_SCENE"}


def test_rejects_empty_and_malformed_modifications(mgr):
    with pytest.raises(ScenarioValidationError):
        mgr.create(BID, "baseline", [], "nothing")
    with pytest.raises(ValidationError):  # pydantic validation: unknown operation
        mgr.create(BID, "baseline", [{"op": "paint_wall", "element_id": WALL_S}], "x")
    with pytest.raises(ValidationError):  # invalid state
        mgr.create(
            BID, "baseline", [{"op": "set_door_state", "door_id": DOOR, "state": "ajar"}], "x"
        )
    with pytest.raises(ScenarioNotFound):
        mgr.create(BID, "no_such_parent", [door("open")], "x")


# ----------------------------------------------------------------------------------- partitions
def test_add_partition_geometry_material_and_height(mgr):
    c = mgr.create(BID, "baseline", [partition(name="study wall")], "partition")
    gid = c.added_element_ids[0]
    assert guid.is_valid(gid) and c.modified_element_ids == [gid] == c.lineage_added_element_ids
    det = c.modifications[0].details
    # top = underside of the ceiling slab (3.0 m), not the next storey elevation (3.25 m)
    assert (
        det["base_z_m"] == 0.0
        and det["top_z_m"] == 3.0
        and det["top_from"].startswith("slab underside")
    )
    assert det["radio_material"]["itu_type"] == "plasterboard"
    rec = _rec(_gm(mgr, c.scenario_id), gid)
    assert rec.ifc_class == "IfcWall" and rec.include_in_radio_scene and rec.watertight
    assert rec.material.em_material == "plasterboard" and rec.material.status == "user_override"
    mesh = read_ply(mgr.geometry_dir(BID, c.scenario_id) / rec.mesh_file)
    assert is_closed(mesh)
    assert contains_point(mesh, (3.5, 3.0, 1.5)) and not contains_point(mesh, (3.7, 3.0, 1.5))
    assert rec.bbox_min_m == pytest.approx((3.45, 0.0, 0.0)) and rec.bbox_max_m == pytest.approx(
        (3.55, 6.0, 3.0)
    )
    assert rec.volume_m3 == pytest.approx(6.0 * 0.1 * 3.0)


def test_partition_box_is_closed_and_outward_for_any_direction():
    for p1 in [(1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-2, 0.5)]:
        v, f = partition_box((0, 0), p1, 0.2, 0.0, 2.0)
        from modules.scene.ply_io import Mesh

        m = Mesh(vertices=v, faces=f)
        assert is_closed(m)
        mid = np.array([p1[0] / 2, p1[1] / 2, 1.0])
        assert contains_point(m, mid)
        # signed volume > 0  <=> faces oriented outwards
        a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
        assert np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6 > 0


def test_add_partition_is_deterministic(storage):
    def run(sub):
        s = storage / sub
        make_two_room_building(s, BID)
        m = ScenarioManager(s, ROOT, MAPPING)
        m.ensure_baseline(BID)
        return m.create(BID, "baseline", [partition()], "p")

    a, b = run("a"), run("b")
    assert a.added_element_ids == b.added_element_ids
    assert a.geometry_sha256 == b.geometry_sha256 and a.operations_sha256 == b.operations_sha256
    assert a.scenario_id != b.scenario_id  # versions are distinct, content identical


@pytest.mark.parametrize(
    "kw, code",
    [
        (dict(start_xy=[3.5, 0.0], end_xy=[3.5, 9.0]), "PARTITION_OUTSIDE_BUILDING"),
        (dict(material_class="unobtainium"), "UNKNOWN_MATERIAL_CLASS"),
        (dict(storey="99 - Nowhere"), "UNKNOWN_STOREY"),
        (dict(storey=None), "PARTITION_Z_UNDEFINED"),
        (dict(storey=None, base_z_m=3.25), "PARTITION_HEIGHT_UNDEFINED"),  # top storey, no height
        (dict(storey=None, base_z_m=0.0, height_m=5.0), "PARTITION_OUTSIDE_BUILDING"),
    ],
)
def test_invalid_partitions_rejected(mgr, kw, code):
    with pytest.raises(ScenarioValidationError) as ei:
        mgr.create(BID, "baseline", [partition(**kw)], "bad")
    assert code in {i.code for i in ei.value.issues}


def test_partition_value_errors_rejected_by_schema(mgr):
    for kw in (
        dict(end_xy=[3.5, 0.05]),
        dict(thickness_m=0.0),
        dict(thickness_m=2.0),
        dict(height_m=-1.0),
        dict(start_xy=[float("nan"), 0.0]),
    ):
        with pytest.raises(ValidationError):
            mgr.create(BID, "baseline", [partition(**kw)], "bad")


def test_partition_warnings_door_overlap_and_thickness(mgr):
    # along the existing partition line x=5.0, across door D01 and inside both partition segments
    c = mgr.create(
        BID,
        "baseline",
        [partition(start_xy=[5.0, 0.5], end_xy=[5.0, 5.5], thickness_m=0.3)],
        "on top of the partition",
    )
    codes = {i.code for i in c.issues}
    assert {
        "PARTITION_BLOCKS_DOOR",
        "PARTITION_OVERLAPS_ELEMENT",
        "PARTITION_RADIO_THICKNESS",
    } <= codes
    clean = mgr.create(BID, "baseline", [partition()], "free")
    assert not [i for i in clean.issues if i.severity != "INFO"]


def test_remove_partition_without_m01_properties_warns(mgr):
    c = mgr.create(
        BID, "baseline", [{"op": "remove_partition", "element_id": WALL_E}], "no east wall"
    )
    assert c.removed_element_ids == [WALL_E] == c.lineage_removed_element_ids
    assert "PARTITION_STATUS_UNKNOWN" in {i.code for i in c.issues}
    rec = _rec(_gm(mgr, c.scenario_id), WALL_E)
    assert rec.include_in_radio_scene is False and rec.excluded_reason == REMOVED_TAG


def test_remove_partition_rules(storage, mgr):
    _with_psets(
        storage,
        **{
            WALL_S: {"IsExternal": True, "LoadBearing": False},
            WALL_E: {"IsExternal": False, "LoadBearing": True},
            PART1: {"IsExternal": False, "LoadBearing": False},
        },
    )

    def codes(op):
        with pytest.raises(ScenarioValidationError) as ei:
            mgr.create(BID, "baseline", [op], "x")
        return {i.code for i in ei.value.issues if i.severity == "ERROR"}

    assert codes({"op": "remove_partition", "element_id": WALL_S}) == {"WALL_IS_EXTERNAL"}
    assert codes({"op": "remove_partition", "element_id": WALL_E}) == {"WALL_LOAD_BEARING"}
    assert codes({"op": "remove_partition", "element_id": PART1}) == {"WALL_HOSTS_ELEMENTS"}
    assert codes({"op": "remove_partition", "element_id": DOOR}) == {"NOT_A_WALL"}
    assert codes({"op": "remove_partition", "element_id": "0NOSUCHELEMENT00000000"}) == {
        "UNKNOWN_ELEMENT"
    }
    lb = mgr.create(
        BID,
        "baseline",
        [{"op": "remove_partition", "element_id": WALL_E, "allow_load_bearing": True}],
        "lb",
    )
    assert "WALL_LOAD_BEARING" in {i.code for i in lb.issues if i.severity == "WARNING"}
    hosted = mgr.create(
        BID,
        "baseline",
        [{"op": "remove_partition", "element_id": PART1, "remove_hosted": True}],
        "with door",
    )
    assert hosted.removed_element_ids == sorted([PART1, DOOR])
    assert not [i for i in hosted.issues if i.severity == "WARNING"]
    # door already open -> hosted check passes without remove_hosted
    opened = mgr.create(BID, "baseline", [door("open")], "o")
    ok = mgr.create(
        BID, opened.scenario_id, [{"op": "remove_partition", "element_id": PART1}], "ok"
    )
    assert ok.removed_element_ids == [PART1]
    # removing twice is invalid
    with pytest.raises(ScenarioValidationError):
        mgr.create(BID, ok.scenario_id, [{"op": "remove_partition", "element_id": PART1}], "again")


def test_remove_partition_created_by_m07(mgr):
    a = mgr.create(BID, "baseline", [partition()], "add")
    gid = a.added_element_ids[0]
    b = mgr.create(BID, a.scenario_id, [{"op": "remove_partition", "element_id": gid}], "remove it")
    assert b.removed_element_ids == [gid] and b.lineage_added_element_ids == []
    assert b.modifications[0].details.get("created_by_m07") is True
    assert not [i for i in b.issues if i.severity == "WARNING"]
    assert gid not in mgr.radio_elements(BID, b.scenario_id)


def test_validate_is_a_dry_run(mgr):
    n = len(mgr.list(BID))
    issues = mgr.validate(BID, "baseline", [partition(material_class="nope")])
    assert "UNKNOWN_MATERIAL_CLASS" in {i.code for i in issues}
    assert mgr.validate(BID, "baseline", [door("open")]) == []
    assert len(mgr.list(BID)) == n


# ----------------------------------------------------------------------------------- integrity
def test_tampering_is_detected(mgr):
    c = mgr.create(BID, "baseline", [door("open")], "open")
    p = mgr.geometry_dir(BID, c.scenario_id) / "meshes" / f"{WALL_E}.ply"
    p.write_bytes(p.read_bytes() + b"\n")
    with pytest.raises(ScenarioIntegrityError):
        mgr.load(BID, c.scenario_id)
    mgr.load(BID, c.scenario_id, verify=False)  # still readable for inspection


def test_scenarios_are_immutable(mgr):
    c = mgr.create(BID, "baseline", [door("open")], "open")
    before = _tree(mgr.scenario_dir(BID, c.scenario_id))
    tmp = mgr._tmp(BID)
    with pytest.raises(ScenarioError, match="immutable"):
        mgr._commit(tmp, mgr.scenario_dir(BID, c.scenario_id), c)
    assert _tree(mgr.scenario_dir(BID, c.scenario_id)) == before


def test_extra_file_in_a_scenario_is_detected(mgr):
    c = mgr.create(BID, "baseline", [door("open")], "open")
    (mgr.geometry_dir(BID, c.scenario_id) / "meshes" / "intruder.ply").write_bytes(b"x")
    with pytest.raises(ScenarioIntegrityError, match="intruder"):
        mgr.load(BID, c.scenario_id)


def test_reproduce_scenario(mgr):
    a = mgr.create(BID, "baseline", [partition(), door("open")], "two ops")
    b = mgr.create(
        BID, a.scenario_id, [{"op": "remove_partition", "element_id": a.added_element_ids[0]}], "rm"
    )
    for sid in ("baseline", a.scenario_id, b.scenario_id):
        r = mgr.reproduce(BID, sid)
        assert r["reproduced"], r


def test_compare_scenario_metadata(mgr):
    a = mgr.create(BID, "baseline", [door("open")], "open")
    b = mgr.create(BID, "baseline", [partition()], "part")
    d = mgr.diff(BID, a.scenario_id, b.scenario_id)
    assert d.same_building and not d.same_geometry and d.common_ancestor == "baseline"
    assert d.elements_only_in_a == []  # A = baseline minus the door
    assert set(d.elements_only_in_b) == {
        DOOR,
        *b.added_element_ids,
    }  # B = baseline plus the partition
    assert d.open_doors_a == [DOOR] and d.open_doors_b == []
    assert "geometry_version" in d.metadata_differences
    same = mgr.diff(BID, "baseline", "baseline")
    assert same.same_geometry and not same.elements_only_in_a and not same.metadata_differences


def test_select_for_rollback(mgr):
    a = mgr.create(BID, "baseline", [door("open")], "open")
    assert mgr.active(BID) == "baseline"
    mgr.select(BID, a.scenario_id)
    assert mgr.active(BID) == a.scenario_id
    doc = mgr.select(BID, "baseline")  # rollback = select an earlier version
    assert mgr.active(BID) == "baseline"
    assert [h["scenario_id"] for h in doc["history"]] == [a.scenario_id, "baseline"]
    with pytest.raises(ScenarioNotFound):
        mgr.select(BID, "nope")


def test_associated_simulations(storage, mgr):
    a = mgr.create(BID, "baseline", [door("open")], "open")
    d = storage / "simulations" / BID / "sim_x"
    d.mkdir(parents=True)
    (d / "simulation.json").write_text(
        json.dumps({"simulation_id": "sim_x", "status": "COMPLETED", "scenario_id": a.scenario_id}),
        "utf-8",
    )
    assert [s["simulation_id"] for s in mgr.simulations(BID, a.scenario_id)] == ["sim_x"]
    assert mgr.simulations(BID, "baseline") == []


# ----------------------------------------------------------------------------------- scenes
def test_scenario_scenes(storage, mgr):
    cfg = SceneConfig.model_validate(two_room_config_dict(str(MAPPING)))
    base, _ = mgr.build_scene(BID, "baseline", cfg)
    a = mgr.create(BID, "baseline", [door("open")], "open")
    b = mgr.create(BID, "baseline", [partition()], "part")
    sa, pa = mgr.build_scene(BID, a.scenario_id, cfg, base.manifest.receiver_grid)
    sb, pb = mgr.build_scene(BID, b.scenario_id, cfg, base.manifest.receiver_grid)
    for s in (sa, sb):
        assert s.ok and s.manifest.receiver_grid == base.manifest.receiver_grid
        assert s.manifest.scene_id != base.manifest.scene_id
    assert sa.manifest.scenario_id == a.scenario_id
    gids = lambda r: {o.global_id for o in r.manifest.objects}  # noqa: E731
    assert gids(base) - gids(sa) == {DOOR} and not gids(sa) - gids(base)
    assert gids(sb) - gids(base) == set(b.added_element_ids)
    new = next(o for o in sb.manifest.objects if o.global_id == b.added_element_ids[0])
    assert new.radio_material_id == "mat-itu_plasterboard_100mm"


def test_grid_is_pinned_when_the_footprint_changes(storage, mgr):
    raw = two_room_config_dict(str(MAPPING))
    raw["receiver_grid"].pop("bounds_xy")  # grid follows the geometry bbox
    cfg = SceneConfig.model_validate(raw)
    base, _ = mgr.build_scene(BID, "baseline", cfg)
    c = mgr.create(
        BID, "baseline", [{"op": "remove_partition", "element_id": WALL_W}], "no west wall"
    )
    own, pinned_own = mgr.build_scene(BID, c.scenario_id, cfg)
    assert own.manifest.receiver_grid != base.manifest.receiver_grid  # bbox shrank by the wall
    s, pinned = mgr.build_scene(BID, c.scenario_id, cfg, base.manifest.receiver_grid)
    assert pinned and not pinned_own and s.ok
    assert s.manifest.receiver_grid.model_dump(
        exclude={"floor_source"}
    ) == base.manifest.receiver_grid.model_dump(exclude={"floor_source"})
