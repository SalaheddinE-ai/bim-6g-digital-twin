import json

import pytest

from modules.spatial.errors import GraphError, InvalidRelationshipError
from modules.spatial.graph import KINDS, RELATIONS, BimSpatialGraph


def small():
    g = BimSpatialGraph()
    g.add_node("S1", "storey", name="Level 0")
    g.add_node("A", "space", name="A")
    g.add_node("B", "space", name="B")
    g.add_node("W", "wall", name="W1")
    g.add_node("D", "door", name="D1")
    return g


# ---- nodes -------------------------------------------------------------------------------------
def test_node_creation_and_attributes():
    g = small()
    assert g.has("A") and g.node("A")["kind"] == "space" and g.node("A")["name"] == "A"
    assert g.counts()["nodes"] == {"door": 1, "space": 2, "storey": 1, "wall": 1}
    assert g.nodes_of("space") == ["A", "B"]


@pytest.mark.parametrize(
    ("node_id", "kind", "attrs"),
    [
        ("", "wall", {}),
        (None, "wall", {}),
        ("X", "teapot", {}),
        ("A", "wall", {}),
        ("Y", "wall", {"x": object()}),
    ],
)
def test_invalid_nodes_are_rejected(node_id, kind, attrs):
    g = small()
    with pytest.raises(GraphError):
        g.add_node(node_id, kind, **attrs)


# ---- edges -------------------------------------------------------------------------------------
def test_valid_edges_and_provenance_are_recorded():
    g = small()
    g.add_edge("S1", "A", "contains", "ifc")
    g.add_edge("W", "A", "bounds_space", "geometry", probes=4)
    g.add_edge("W", "B", "bounds_space", "ifc")  # both provenances allowed for this relation
    assert g.counts()["edges"] == {
        "bounds_space/geometry": 1,
        "bounds_space/ifc": 1,
        "contains/ifc": 1,
    }


@pytest.mark.parametrize(
    ("src", "dst", "relation", "prov", "attrs"),
    [
        ("A", "B", "teleports_to", "geometry", {}),  # unknown relation
        ("D", "A", "contains", "ifc", {}),  # a door cannot contain
        ("W", "D", "hosted_in", "ifc", {}),  # wall cannot be hosted in a door
        ("D", "W", "hosted_in", "geometry", {}),  # hosted_in is IFC-only
        ("W", "A", "bounds_space", "user", {}),  # unknown provenance for this relation
        ("A", "NOPE", "nested_in", "geometry", {}),  # missing endpoint
        ("A", "A", "nested_in", "geometry", {}),  # self loop
        ("A", "B", "adjacent_to", "geometry", {}),  # required attribute 'via' missing
        ("W", "A", "bounds_space", "geometry", {"bad": {1, 2}}),  # not JSON-serialisable
    ],
)
def test_invalid_relationships_are_rejected(src, dst, relation, prov, attrs):
    g = small()
    with pytest.raises(InvalidRelationshipError if "bad" not in attrs else GraphError):
        g.add_edge(src, dst, relation, prov, **attrs)
    assert g.counts()["edges"] == {}  # nothing was half-added


def test_symmetric_relations_are_stored_once_in_canonical_order():
    g = small()
    g.add_edge("B", "A", "adjacent_to", "geometry", via="W", via_kind="wall")
    assert [(u, v) for u, v, _ in g.g.edges(data=True)] == [("A", "B")]
    for node in ("A", "B"):  # visible from both ends, reported as 'both'
        ((other, rel, _, direction),) = g.edges_of(node, "adjacent_to")
        assert (
            rel == "adjacent_to" and direction == "both" and other in ("A", "B") and other != node
        )


def test_edges_of_direction_and_filters():
    g = small()
    g.add_edge("S1", "A", "contains", "ifc")
    g.add_edge("W", "A", "bounds_space", "geometry")
    assert [(o, r, d) for o, r, _, d in g.edges_of("A", direction="in")] == [
        ("S1", "contains", "in"),
        ("W", "bounds_space", "in"),
    ]
    assert g.edges_of("A", direction="out") == []
    assert [o for o, *_ in g.edges_of("A", "bounds_space")] == ["W"]
    with pytest.raises(InvalidRelationshipError):
        g.edges_of("A", "teleports_to")
    with pytest.raises(InvalidRelationshipError):
        g.edges_of("A", direction="sideways")


def test_registry_is_consistent():
    for name, spec in RELATIONS.items():
        assert spec.src <= KINDS and spec.dst <= KINDS, name
        assert spec.provenance <= {"ifc", "geometry", "user"}, name
        assert spec.doc, f"relation {name} is undocumented"


# ---- serialisation -----------------------------------------------------------------------------
def build_full():
    g = small()
    g.add_edge("S1", "A", "contains", "ifc")
    g.add_edge("W", "A", "bounds_space", "geometry", probes=3)
    g.add_edge("A", "B", "door_connects", "geometry", via="D", via_kind="door", probes=2)
    return g


def test_round_trip_through_json_preserves_everything():
    g = build_full()
    doc = json.loads(json.dumps(g.to_dict()))
    again = BimSpatialGraph.from_dict(doc)
    assert again.to_dict() == g.to_dict() and again.counts() == g.counts()


@pytest.mark.parametrize(
    "tamper",
    [
        lambda d: d["edges"][0].update(relation="teleports_to"),
        lambda d: d["edges"][0].update(target="GHOST"),
        lambda d: d["nodes"][0].update(kind="teapot"),
        lambda d: d["nodes"].append(dict(d["nodes"][0])),  # duplicate id
    ],
)
def test_tampered_documents_are_rejected_on_reload(tamper):
    doc = json.loads(json.dumps(build_full().to_dict()))
    tamper(doc)
    with pytest.raises(GraphError):  # InvalidRelationshipError is a GraphError
        BimSpatialGraph.from_dict(doc)
