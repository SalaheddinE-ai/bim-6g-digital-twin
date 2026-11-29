"""M03 on a synthetic building with hand-checkable geometry (real IfcOpenShell, no mocks)."""

import json
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("ifcopenshell")

from backend.config import GeometrySettings  # noqa: E402
from modules.bim.ingest import ingest_ifc  # noqa: E402
from modules.geometry.pipeline import build_geometry  # noqa: E402
from modules.spatial.builder import build_spatial_graph  # noqa: E402
from modules.spatial.engine import MeshStore, SpatialEngine  # noqa: E402
from modules.spatial.errors import (  # noqa: E402
    AmbiguousRoomError,
    ElementNotFoundError,
    GraphError,
    InvalidPositionError,
    InvalidRelationshipError,
    NotARoomError,
    SpatialError,
)
from tests.fixtures.geometry_ifc import Spec, build_ifc  # noqa: E402
from tests.fixtures.spatial_scene import SCENE3  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.ifc]


def make_world(base, specs=SCENE3, name="s", **ifc_kw):
    ifc = build_ifc(base / f"{name}.ifc", specs, **ifc_kw)
    storage = base / f"store_{name}"
    ing = ingest_ifc(ifc, storage)
    geo = build_geometry(
        ing.model, ing.ifc_path, storage_dir=storage, settings=GeometrySettings(num_threads=1)
    )
    ids = {e.name: e.global_id for e in ing.model.elements if e.global_id}

    def engine():
        return build_spatial_graph(ing.model, geo.model, geo.meshes, geometry_dir=geo.geometry_dir)

    return SimpleNamespace(ing=ing, geo=geo, storage=storage, ids=ids, engine=engine)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return make_world(tmp_path_factory.mktemp("spatial"))


@pytest.fixture
def eng(world):
    return world.engine()  # fresh (mutable: access points) engine per test


def names(refs):
    return sorted(r.name for r in refs)


# ======================================================================== graph content =========
def test_nodes_and_edges_are_created_for_every_element(world, eng):
    c = eng.graph.counts()
    assert c["nodes"] == {
        "building": 1, "column": 1, "door": 2, "project": 1, "site": 1,
        "space": 5, "storey": 1, "wall": 4,
    }  # fmt: skip
    assert c["edges"]["nested_in/geometry"] == 3
    assert c["edges"]["door_connects/geometry"] == 2
    assert c["edges"]["inside_space/geometry"] == 1
    # every IFC relation of the Building Data Model is present with provenance 'ifc'
    n_ifc = sum(v for k, v in c["edges"].items() if k.endswith("/ifc"))
    assert n_ifc == len(world.ing.model.relationships)


def test_provenance_separates_ifc_statements_from_geometric_inference(eng):
    by_rel = {}
    for _, _, d in eng.graph.g.edges(data=True):
        by_rel.setdefault(d["relation"], set()).add(d["provenance"])
    for rel in ("aggregates", "contains"):
        assert by_rel[rel] == {"ifc"}
    for rel in ("nested_in", "adjacent_to", "door_connects", "inside_space", "bounds_space"):
        assert by_rel[rel] == {"geometry"}  # this IFC has no IfcRelSpaceBoundary
    assert "no IfcRelSpaceBoundary" in eng.derived_note


def test_inferred_edges_carry_their_evidence(eng):
    for _, _, d in eng.graph.g.edges(data=True):
        if d["relation"] in ("adjacent_to", "door_connects"):
            assert d["probes"] >= 2 and d["method"] and d["via_kind"] in ("wall", "door")


def test_spaces_know_their_geometry(world, eng):
    d = eng.get_room_details("B")
    assert d.volume_m3 == pytest.approx(44.8) and d.floor_area_m2 == pytest.approx(16.0)
    assert (
        d.height_m == pytest.approx(2.8)
        and d.storey_id == world.ing.model.get(world.ids["B"]).spatial.storey_global_id
    )


def test_nesting_and_partial_overlap_are_reported(eng):
    assert names(eng.get_room_details("ZONE").child_spaces) == ["A", "B", "C"]
    assert eng.get_room_details("N").parent_space is None  # only ~20% inside ZONE
    overlap = next(i for i in eng.issues if i.code == "SPACE_PARTIAL_OVERLAP")
    assert overlap.count == 1 and "N~ZONE" in overlap.examples[0] or "ZONE~N" in overlap.examples[0]


def test_build_is_deterministic(world):
    assert world.engine().to_document() == world.engine().to_document()


# ======================================================================== element lookup ========
def test_get_element_by_global_id(world, eng):
    info = eng.get_element_by_global_id(world.ids["W1"])
    assert (info.kind, info.name, info.in_radio_scene) == ("wall", "W1", True)
    assert info.em_material == "concrete" and info.material_status == "assumed_from_category"
    assert (
        info.relationship_counts["bounds_space"] == 2 and info.relationship_counts["contains"] == 1
    )
    assert info.bbox_min_m == pytest.approx((4.0, 0.0, 0.0), abs=1e-5)


@pytest.mark.parametrize("bad", ["NOPE", "", None, 42])
def test_unknown_elements_raise(eng, bad):
    with pytest.raises(ElementNotFoundError):
        eng.get_element_by_global_id(bad)


# ======================================================================== rooms =================
def test_room_resolution_by_id_and_name(world, eng):
    assert eng.resolve_room(world.ids["A"]) == world.ids["A"]
    assert eng.resolve_room("a") == world.ids["A"]  # names are case-insensitive
    with pytest.raises(NotARoomError):
        eng.resolve_room(world.ids["W1"])
    with pytest.raises(ElementNotFoundError):
        eng.resolve_room("Z9")


def test_ambiguous_room_name_is_an_error_not_a_guess(tmp_path):
    twins = (
        Spec("IfcSpace", "R1", (0.0, 0.0, 0.0), (3.0, 3.0, 2.8)),
        Spec("IfcSpace", "R1", (10.0, 0.0, 0.0), (3.0, 3.0, 2.8)),
    )
    eng = make_world(tmp_path, twins, "twins").engine()
    with pytest.raises(AmbiguousRoomError) as err:
        eng.get_room_details("R1")
    assert len(err.value.candidates) == 2 and {c["name"] for c in err.value.candidates} == {"R1"}


def test_room_details_for_b(eng):
    d = eng.get_room_details("B")
    assert d.parent_space.name == "ZONE"
    assert {k: names(v) for k, v in d.bounding_elements.items()} == {
        "wall": ["W1", "W2"],
        "door": ["D1", "D2"],
    }
    assert names(d.inside_elements) == ["COL"]
    assert names(d.adjacent_rooms) == ["A", "C"] and names(d.connected_rooms) == ["A", "C"]
    assert d.doors_to_unspaced_area == [] and "IfcRelSpaceBoundary" in d.derived_from


def test_outer_wall_bounds_only_its_room_and_a_door_to_nowhere_is_flagged(world, tmp_path):
    eng = world.engine()
    assert names(eng.get_room_details("A").bounding_elements["wall"]) == ["W0", "W1", "W3"]
    solo = (
        Spec("IfcSpace", "R", (0.0, 0.0, 0.0), (4.0, 4.0, 2.8)),
        Spec("IfcDoor", "OUT", (4.2, 1.0, 0.0), (0.9, 0.2, 2.1), rot_deg=90.0),
    )  # exterior door: a room on one side, nothing modelled on the other
    d = make_world(tmp_path, solo, "solo").engine().get_room_details("R")
    assert len(d.doors_to_unspaced_area) == 1 and d.connected_rooms == []


# ======================================================================== adjacency/connectivity =
def test_adjacent_rooms_come_from_separating_elements(eng):
    adj = {a.room.name: a for a in eng.get_adjacent_rooms("A")}
    assert sorted(adj) == ["B", "N"]  # C is two rooms away: not adjacent
    assert sorted((v.name, v.kind) for v in adj["B"].via) == [("D1", "door"), ("W1", "wall")]
    assert [(v.name, v.kind) for v in adj["N"].via] == [("W3", "wall")]
    assert all(v.probes >= 2 for a in adj.values() for v in a.via)
    assert [a.room.name for a in eng.get_adjacent_rooms("A", via="door")] == ["B"]
    assert [a.room.name for a in eng.get_adjacent_rooms("A", via="wall")] == ["B", "N"]
    assert eng.get_adjacent_rooms("A", via="window") == []
    with pytest.raises(InvalidRelationshipError):
        eng.get_adjacent_rooms("A", via="telepathy")


def test_adjacency_is_symmetric(eng):
    for room in ("A", "B", "C", "N"):
        for other in eng.get_adjacent_rooms(room):
            assert room in [a.room.name for a in eng.get_adjacent_rooms(other.room.global_id)]


def test_connected_spaces_follow_doors_only(eng):
    conn = {c.room.name: c for c in eng.get_connected_spaces("A")}
    assert sorted(conn) == ["B", "C"]  # N is adjacent through W3 but has no door
    assert (conn["B"].hops, len(conn["B"].doors)) == (1, 1) and (
        conn["C"].hops,
        len(conn["C"].doors),
    ) == (2, 2)
    assert [c.room.name for c in eng.get_connected_spaces("A", max_hops=1)] == ["B"]
    assert eng.get_connected_spaces("N") == [] and eng.get_connected_spaces("ZONE") == []
    assert "not considered" in conn["B"].note
    with pytest.raises(InvalidRelationshipError):
        eng.get_connected_spaces("A", max_hops=0)


# ======================================================================== elements in room ======
def test_elements_in_room_filters(eng):
    assert sorted(r.other.name for r in eng.get_elements_in_room("B", "bounding")) == [
        "D1",
        "D2",
        "W1",
        "W2",
    ]
    assert [r.other.name for r in eng.get_elements_in_room("B", "inside")] == ["COL"]
    assert len(eng.get_elements_in_room("B")) == 5
    assert [r.other.name for r in eng.get_elements_in_room("B", kinds=["door"])] == ["D1", "D2"]
    assert all(r.provenance == "geometry" for r in eng.get_elements_in_room("B"))
    with pytest.raises(InvalidRelationshipError):
        eng.get_elements_in_room("B", "everything")
    with pytest.raises(InvalidRelationshipError):
        eng.get_elements_in_room("B", kinds=["unicorn"])


def test_spatial_relationships_with_filters(world, eng):
    w1 = world.ids["W1"]
    rels = eng.get_spatial_relationships(w1)
    assert {r.relation for r in rels} == {"bounds_space", "contains"}
    assert [r.other.name for r in eng.get_spatial_relationships(w1, "bounds_space")] == ["A", "B"]
    assert [r.relation for r in eng.get_spatial_relationships(w1, provenance="ifc")] == ["contains"]
    a_nested = eng.get_spatial_relationships(world.ids["A"], "nested_in")
    assert [(r.direction, r.other.name) for r in a_nested] == [("out", "ZONE")]
    assert [r.direction for r in eng.get_spatial_relationships(world.ids["ZONE"], "nested_in")] == [
        "in"
    ] * 3
    adj = eng.get_spatial_relationships(world.ids["A"], "adjacent_to")
    assert {r.direction for r in adj} == {"both"} and {r.other.name for r in adj} == {"B", "N"}


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"relation": "teleports_to"}, InvalidRelationshipError),
        ({"provenance": "rumour"}, InvalidRelationshipError),
        ({"direction": "sideways"}, InvalidRelationshipError),
    ],
)
def test_spatial_relationships_reject_invalid_requests(world, eng, kwargs, error):
    with pytest.raises(error):
        eng.get_spatial_relationships(world.ids["W1"], **kwargs)


def test_spatial_relationships_unknown_element(eng):
    with pytest.raises(ElementNotFoundError):
        eng.get_spatial_relationships("NOPE")


# ======================================================================== geometry queries ======
def test_point_location_uses_the_innermost_space(eng):
    assert eng.locate_point((2, 2, 1)).name == "A" and eng.locate_point((6, 2, 1)).name == "B"
    assert eng.locate_point((6, -0.5, 1)).name == "ZONE"  # inside the zone, outside every room
    assert eng.locate_point((2, 6, 1)).name == "N"
    assert eng.locate_point((50, 50, 1)) is None
    assert names(eng.spaces_containing((2, 2, 1))) == ["A", "ZONE"]
    assert [s.name for s in eng.spaces_containing((2, 2, 1))][0] == "A"  # innermost first


@pytest.mark.parametrize(
    "bad", [(1, 2), (1, 2, 3, 4), (np.nan, 0, 0), (np.inf, 0, 0), "abc", None, [["x"] * 3]]
)
def test_invalid_positions_are_rejected(eng, bad):
    with pytest.raises(InvalidPositionError):
        eng.locate_point(bad)


def test_unknown_frame_is_rejected(eng):
    with pytest.raises(InvalidPositionError):
        eng.locate_point((1, 1, 1), frame="galaxy")


def test_obstruction_through_a_wall(world, eng):
    rep = eng.find_elements_between_positions((2, 1.0, 1.0), (6, 1.0, 1.0))
    assert [(h.name, h.kind) for h in rep.hits] == [("W1", "wall")]
    h = rep.hits[0]
    assert (h.n_crossings, h.first_distance_m) == (2, pytest.approx(2.0))
    assert h.inside_length_m == pytest.approx(0.2) and h.last_distance_m == pytest.approx(2.2)
    assert rep.distance_m == pytest.approx(4.0) and rep.by_kind == {"wall": 1}
    assert (rep.start_space.name, rep.end_space.name) == ("A", "B")
    assert h.em_material == "concrete" and h.material_status == "assumed_from_category"
    assert any("assumptions" in c for c in rep.caveats)


def test_obstruction_through_a_wall_and_a_door(eng):
    rep = eng.find_elements_between_positions((2, 1.7, 1.0), (6, 1.7, 1.0))
    assert {(h.name, h.kind) for h in rep.hits} == {("W1", "wall"), ("D1", "door")}
    assert all(h.inside_length_m == pytest.approx(0.2) for h in rep.hits)
    assert rep.by_kind == {"wall": 1, "door": 1} and any(
        "door open/closed" in c for c in rep.caveats
    )
    only_doors = eng.find_elements_between_positions((2, 1.7, 1.0), (6, 1.7, 1.0), kinds=["door"])
    assert [h.name for h in only_doors.hits] == ["D1"]


def test_obstruction_across_two_rooms_is_ordered_along_the_path(eng):
    rep = eng.find_elements_between_positions((2, 3.5, 1.0), (10, 3.5, 1.0))
    assert [h.name for h in rep.hits] == ["W1", "W2"]
    assert rep.hits[0].first_distance_m < rep.hits[1].first_distance_m
    assert rep.end_space.name == "C"


def test_obstruction_by_a_column_outer_wall_and_empty_path(eng):
    col = eng.find_elements_between_positions((5, 2, 1), (7, 2, 1))
    assert [(h.name, h.inside_length_m) for h in col.hits] == [("COL", pytest.approx(0.3))]
    outer = eng.find_elements_between_positions((-2, 2, 1), (2, 2, 1))
    assert (
        [h.name for h in outer.hits] == ["W0"]
        and outer.start_space is None
        and outer.end_space.name == "A"
    )
    free = eng.find_elements_between_positions((1, 1, 1), (3, 3, 2))
    assert free.hits == [] and free.by_kind == {}


def test_obstruction_is_symmetric(eng):
    a = eng.find_elements_between_positions((2, 3.5, 1.0), (10, 3.5, 1.0))
    b = eng.find_elements_between_positions((10, 3.5, 1.0), (2, 3.5, 1.0))
    assert sorted(h.global_id for h in a.hits) == sorted(h.global_id for h in b.hits)


def test_obstruction_rejects_bad_input(eng):
    with pytest.raises(InvalidPositionError):
        eng.find_elements_between_positions((1, 1, 1), (1, 1, 1))
    with pytest.raises(InvalidPositionError):
        eng.find_elements_between_positions((1, 1, 1), (np.nan, 1, 1))
    with pytest.raises(InvalidRelationshipError):
        eng.find_elements_between_positions((0, 0, 0), (1, 1, 1), kinds=["unicorn"])


# ======================================================================== access points =========
def add_aps(eng):
    eng.add_access_point("AP_A", (2, 3.0, 2.5))
    eng.add_access_point("AP_B", (6.8, 1.0, 2.5))
    eng.add_access_point("AP_C", (10, 3.0, 2.5))
    eng.add_access_point("AP_N", (2, 6.0, 2.5), name="north")
    return eng


def test_access_points_are_located_in_their_room(eng):
    add_aps(eng)
    got = {a.ap_id: a.space.name for a in eng.access_points()}
    assert got == {"AP_A": "A", "AP_B": "B", "AP_C": "C", "AP_N": "N"}
    assert [r.relation for r in eng.get_spatial_relationships("AP_A")] == ["located_in"]
    assert eng.get_room_details("A").access_points == ["AP_A"]


def test_access_point_outside_every_space_and_duplicates(eng, world):
    info = eng.add_access_point("AP_X", (30, 30, 2.5))
    assert info.space is None and "outside every space" in info.warning
    with pytest.raises(GraphError):
        eng.add_access_point("AP_X", (1, 1, 1))  # duplicate id
    with pytest.raises(GraphError):
        eng.add_access_point(world.ids["W1"], (1, 1, 1))  # clashes with an element GlobalId
    with pytest.raises(InvalidPositionError):
        eng.add_access_point("AP_BAD", (np.nan, 0, 0))
    assert not eng.graph.has("AP_BAD")  # nothing half-added
    eng.remove_access_point("AP_X")
    with pytest.raises(ElementNotFoundError):
        eng.remove_access_point("AP_X")
    with pytest.raises(ElementNotFoundError):
        eng.remove_access_point(world.ids["W1"])  # not an access point


def test_nearby_access_points_from_a_position_with_obstructions(eng):
    add_aps(eng)
    got = eng.get_nearby_access_points((2, 1.0, 1.0), 6.0)
    assert [g.ap_id for g in got] == ["AP_A", "AP_B", "AP_N"]  # AP_C is 8.4 m away
    assert [g.distance_m for g in got] == pytest.approx([2.5, 5.0299, 5.2202], abs=1e-3)
    assert [g.same_room for g in got] == [True, False, False]
    assert [g.n_obstructing_elements for g in got] == [0, 1, 1]  # none, W1, W3
    assert got[1].obstructions_by_kind == {"wall": 1} and got[0].obstructions_by_kind == {}
    assert (
        eng.get_nearby_access_points((2, 1.0, 1.0), 6.0, check_obstruction=False)[
            1
        ].obstructions_by_kind
        is None
    )


def test_nearby_access_points_from_a_room_an_element_or_an_access_point(world, eng):
    add_aps(eng)
    by_room = eng.get_nearby_access_points("A", 5.0, check_obstruction=False)
    assert [g.ap_id for g in by_room][0] == "AP_A" and by_room[0].same_room
    by_element = eng.get_nearby_access_points(world.ids["COL"], 3.0, check_obstruction=False)
    assert [g.ap_id for g in by_element] == ["AP_B"]
    by_ap = eng.get_nearby_access_points("AP_B", 9.0, check_obstruction=False)
    assert "AP_B" not in [g.ap_id for g in by_ap] and by_ap[0].ap_id == "AP_C"


@pytest.mark.parametrize("radius", [0, -1, np.nan, np.inf])
def test_nearby_access_points_rejects_bad_radius(eng, radius):
    with pytest.raises(InvalidPositionError):
        eng.get_nearby_access_points((1, 1, 1), radius)


def test_nearby_access_points_unknown_reference(eng):
    with pytest.raises(ElementNotFoundError):
        eng.get_nearby_access_points("Nowhere", 5.0)


# ======================================================================== persistence ===========
def test_graph_survives_save_and_reload(world, eng, tmp_path):
    add_aps(eng)
    path = eng.save(tmp_path)
    assert path == tmp_path / "spatial" / eng.building_id / "spatial_graph.json"
    doc = json.loads(path.read_text())
    assert doc["schema_version"] == "1.0" and doc["building_id"] == eng.building_id
    # meshes live in the M02 geometry directory: link it like the real storage layout
    (tmp_path / "geometry").symlink_to(world.storage / "geometry", target_is_directory=True)
    again = SpatialEngine.load(tmp_path, eng.building_id)
    assert again.to_document() == eng.to_document()
    assert [a.model_dump() for a in again.get_adjacent_rooms("A")] == [
        a.model_dump() for a in eng.get_adjacent_rooms("A")
    ]
    q = ((2, 1.7, 1.0), (6, 1.7, 1.0))
    mem, disk = eng.find_elements_between_positions(*q), again.find_elements_between_positions(*q)
    # PLY files store float32: identical structure, distances equal to within 10 micrometres
    assert [(h.global_id, h.n_crossings) for h in mem.hits] == [
        (h.global_id, h.n_crossings) for h in disk.hits
    ]
    for a, b in zip(mem.hits, disk.hits, strict=True):
        assert b.first_distance_m == pytest.approx(a.first_distance_m, abs=1e-5)
        assert b.inside_length_m == pytest.approx(a.inside_length_m, abs=1e-5)
    assert [a.ap_id for a in again.access_points()] == [a.ap_id for a in eng.access_points()]
    assert again.locate_point((2, 2, 1)).name == "A"


def test_tampered_or_foreign_documents_are_rejected(eng):
    doc = json.loads(json.dumps(eng.to_document()))
    doc["edges"][0]["relation"] = "teleports_to"
    with pytest.raises(GraphError):
        SpatialEngine.from_document(doc, MeshStore())
    doc = json.loads(json.dumps(eng.to_document()))
    doc["schema_version"] = "99"
    with pytest.raises(SpatialError):
        SpatialEngine.from_document(doc, MeshStore())


def test_missing_mesh_directory_gives_a_clear_error(eng, tmp_path):
    again = SpatialEngine.from_document(json.loads(json.dumps(eng.to_document())), MeshStore())
    with pytest.raises(SpatialError, match="not available"):
        again.locate_point((2, 2, 1))


# ======================================================================== frames ================
FAR = (500_000.0, 300_000.0, 0.0)


@pytest.fixture(scope="module")
def far_world(tmp_path_factory):
    return make_world(tmp_path_factory.mktemp("far"), name="far", offset=FAR)


def test_world_and_mesh_frames_with_a_recentred_model(far_world):
    eng = far_world.engine()
    off = np.array(eng.offset)
    assert np.abs(off).max() > 1e5  # M02 shifted the model
    world_pt = (2 + FAR[0], 2 + FAR[1], 1.0)
    assert eng.locate_point(world_pt).name == "A"
    assert eng.locate_point(np.array(world_pt) - off, frame="mesh").name == "A"
    assert eng.locate_point((2, 2, 1.0)) is None  # un-shifted numbers are nowhere near the building
    rep = eng.find_elements_between_positions(
        (2 + FAR[0], 1.7 + FAR[1], 1.0), (6 + FAR[0], 1.7 + FAR[1], 1.0)
    )
    assert {h.name for h in rep.hits} == {"W1", "D1"} and rep.frame == "world"
    assert rep.start_m == pytest.approx((2 + FAR[0], 1.7 + FAR[1], 1.0))
    ap = eng.add_access_point("AP", (2 + FAR[0], 3 + FAR[1], 2.5))
    assert ap.space.name == "A" and ap.position_m == pytest.approx((2 + FAR[0], 3 + FAR[1], 2.5))


# ======================================================================== degenerate buildings ==
def test_building_without_spaces_still_answers_geometry_queries(tmp_path):
    walls_only = (Spec("IfcWall", "W", (0.0, 0.0, 0.0), (4.0, 0.2, 3.0)),)
    eng = make_world(tmp_path, walls_only, "nospace").engine()
    assert eng.locate_point((1, 1, 1)) is None and eng.spaces_containing((1, 1, 1)) == []
    with pytest.raises(ElementNotFoundError):
        eng.get_room_details("A")
    rep = eng.find_elements_between_positions((1, -1, 1), (1, 1, 1))
    assert [h.name for h in rep.hits] == ["W"]
