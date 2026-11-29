"""M03 acceptance on the REAL building (Revit export: 116 spaces, 100 doors, 146 walls).

Thresholds were calibrated on this specific sample (observed values in comments) and sit just below
them: they are sanity invariants for this file, not quality targets for other buildings.
"""

import time
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("ifcopenshell")

from backend.config import GeometrySettings  # noqa: E402
from modules.bim.ingest import ingest_ifc  # noqa: E402
from modules.geometry.pipeline import build_geometry  # noqa: E402
from modules.spatial import geom  # noqa: E402
from modules.spatial.builder import build_spatial_graph  # noqa: E402
from modules.spatial.engine import SpatialEngine  # noqa: E402

REAL = Path(__file__).resolve().parents[1] / "fixtures" / "real_ifc" / "BuildingBIMModel.ifc"
pytestmark = [
    pytest.mark.integration,
    pytest.mark.ifc,
    pytest.mark.skipif(not REAL.is_file(), reason=f"real IFC fixture missing: {REAL}"),
]


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    d = tmp_path_factory.mktemp("real_spatial")
    ing = ingest_ifc(REAL, d)
    geo = build_geometry(
        ing.model, ing.ifc_path, storage_dir=d, settings=GeometrySettings(num_threads=2)
    )
    t0 = time.perf_counter()
    eng = build_spatial_graph(ing.model, geo.model, geo.meshes, geometry_dir=geo.geometry_dir)
    return ing, geo, eng, d, time.perf_counter() - t0


def door_connections(eng):
    out = {}
    for u, v, d in eng.graph.g.edges(data=True):
        if d["relation"] == "door_connects":
            out.setdefault(d["via"], set()).add(frozenset((u, v)))
    return out


def test_every_element_is_a_node_and_ifc_relations_are_kept(real):
    ing, _, eng, *_ = real
    ids = {e.global_id for e in ing.model.elements if e.global_id}
    kinds = {
        "project",
        "site",
        "building",
        "storey",
        "space",
        "wall",
        "curtain_wall",
        "door",
        "window",
        "slab",
        "column",
    }
    assert {n for n in eng.graph.g.nodes} >= {
        e.global_id for e in ing.model.elements if e.global_id and e.category in kinds
    }
    dangling = next(
        i.count for i in eng.issues if i.code == "DANGLING_RELATIONSHIP"
    )  # 13, source-less aggregates
    n_ifc = sum(v for k, v in eng.graph.counts()["edges"].items() if k.endswith("/ifc"))
    assert n_ifc == len(ing.model.relationships) - dangling
    assert "INVALID_IFC_RELATIONSHIP" not in {i.code for i in eng.issues}
    assert len(ids) >= 600


def test_this_ifc_has_no_space_boundaries_so_room_relations_are_derived(real):
    eng = real[2]
    assert "no IfcRelSpaceBoundary" in eng.derived_note
    edges = eng.graph.counts()["edges"]
    assert not any(k.startswith("bounds_space/ifc") for k in edges)
    assert edges["bounds_space/geometry"] > 0 and edges["adjacent_to/geometry"] > 0


def test_nested_spaces_are_found_and_every_room_locates_itself(real):
    eng = real[2]
    g = eng.graph
    assert g.counts()["edges"]["nested_in/geometry"] >= 80  # observed 90 (rooms inside zones)
    inner = {}
    for u, v, d in g.g.edges(data=True):
        if d["relation"] == "nested_in":
            inner.setdefault(v, set()).add(u)

    def descendants(s):
        out, stack = set(), [s]
        while stack:
            for c in inner.get(stack.pop(), ()):
                if c not in out:
                    out.add(c)
                    stack.append(c)
        return out

    spaces = [s for s in g.nodes_of("space") if "representative_point_m" in g.node(s)]
    ok = sum(
        (loc := eng.locate_point(g.node(s)["representative_point_m"], frame="mesh")) is not None
        and (loc.global_id == s or loc.global_id in descendants(s))
        for s in spaces
    )
    assert len(spaces) >= 100 and ok / len(spaces) >= 0.99  # observed 116/116


def test_doors_connect_rooms_and_the_rest_are_flagged(real):
    eng = real[2]
    g = eng.graph
    doors = [n for n in g.nodes_of("door") if g.node(n).get("mesh_key")]
    conn = door_connections(eng)
    assert len(conn) / len(doors) >= 0.9  # observed 94/100
    unconnected = [d for d in doors if d not in conn]
    flagged = [d for d in unconnected if g.node(d).get("leads_to_unspaced")]
    codes = {i.code: i.count for i in eng.issues}
    assert len(flagged) + codes.get("DOOR_NO_ROOM_EVIDENCE", 0) == len(
        unconnected
    )  # none unexplained


def test_door_connections_agree_with_the_host_wall(real):
    eng = real[2]
    g = eng.graph
    tot = ok = 0
    for door, pairs in door_connections(eng).items():
        hosts = [o for o, *_ in g.edges_of(door, "hosted_in", "out") if g.node(o).get("mesh_key")]
        if not hosts:  # curtain-wall hosts have no geometry of their own
            continue
        rooms = {o for h in hosts for o, *_ in g.edges_of(h, "bounds_space", "out")}
        for pair in pairs:
            tot += 1
            ok += pair <= rooms
    assert tot >= 80 and ok / tot >= 0.95  # observed 90/91 with 200 probes per element


def test_door_sides_locate_into_the_connected_rooms_and_segments_hit_the_door(real):
    eng = real[2]
    g = eng.graph
    hit_own = same_pair = total = 0
    for door, pairs in door_connections(eng).items():
        v, _ = eng._mesh(door)
        u = geom.thin_axis(v)
        c = (v.min(axis=0) + v.max(axis=0)) / 2
        c[2] = v[:, 2].min() + 1.0
        rep = eng.find_elements_between_positions(c - u * 0.5, c + u * 0.5, frame="mesh")
        ends = frozenset(s.global_id if s else None for s in (rep.start_space, rep.end_space))
        total += 1
        hit_own += door in [h.global_id for h in rep.hits]
        same_pair += ends in pairs
    assert total >= 90
    assert same_pair / total >= 0.99  # observed 94/94
    assert hit_own / total >= 0.95  # observed 91/94 (doors whose centre is a gap in the mesh)
    assert g.has(next(iter(door_connections(eng))))


def test_adjacency_and_connectivity_are_symmetric(real):
    eng = real[2]
    t0 = time.perf_counter()
    rooms = [s for s in eng.graph.nodes_of("space") if eng.graph.node(s).get("mesh_key")]
    adjacent = {r: {a.room.global_id for a in eng.get_adjacent_rooms(r)} for r in rooms}
    connected = {r: {c.room.global_id for c in eng.get_connected_spaces(r)} for r in rooms}
    assert time.perf_counter() - t0 < 10
    for r in rooms:
        assert all(r in adjacent[o] for o in adjacent[r])
        assert all(r in connected[o] for o in connected[r])  # reachability is symmetric
        assert connected[r] >= {c.room.global_id for c in eng.get_connected_spaces(r, max_hops=1)}
    assert (
        sum(len(v) > 0 for v in adjacent.values()) >= 100
        and max(len(v) for v in connected.values()) >= 20
    )


def test_room_details_use_real_data(real):
    eng = real[2]
    d = eng.get_room_details("123")  # 'Conference' room of the sample
    assert d.room.long_name == "Conference" and d.storey_id and d.floor_area_m2 > 10
    assert d.parent_space is not None and d.bounding_elements.get("wall")
    assert all(a.provenance == "geometry" for a in eng.get_adjacent_rooms("123"))


def test_graph_round_trips_through_json_on_the_real_building(real):
    ing, geo, eng, d, build_s = real
    eng.save(d)
    again = SpatialEngine.load(d, eng.building_id)
    assert again.to_document() == eng.to_document()
    first = next(
        s for s in eng.graph.nodes_of("space") if "representative_point_m" in eng.graph.node(s)
    )
    p = eng.graph.node(first)["representative_point_m"]
    assert (
        again.locate_point(p, frame="mesh").global_id == eng.locate_point(p, frame="mesh").global_id
    )
    assert build_s < 120  # observed ~7 s on one CPU
    assert np.isfinite(build_s)
