"""BIM spatial graph: typed nodes, a registry of allowed relations, validated edges.

Semantic relations carry ``provenance="ifc"`` (stated in the IFC file); relations inferred from
geometry carry ``provenance="geometry"`` (with evidence in the edge attributes); user-supplied
objects (access points) carry ``provenance="user"``. The three are never mixed up.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import networkx as nx

from .errors import GraphError, InvalidRelationshipError

PHYSICAL = frozenset({"wall", "curtain_wall", "door", "window", "slab", "column"})
SPATIAL = frozenset({"project", "site", "building", "storey", "space"})
KINDS = PHYSICAL | SPATIAL | {"access_point"}
PROVENANCE = ("ifc", "geometry", "user")
SCHEMA_VERSION = "1.0"


@dataclass(frozen=True)
class RelationSpec:
    src: frozenset[str]
    dst: frozenset[str]
    provenance: frozenset[str]
    symmetric: bool = False
    required_attrs: tuple[str, ...] = ()
    doc: str = ""


RELATIONS: dict[str, RelationSpec] = {
    "aggregates": RelationSpec(
        SPATIAL | {"wall", "curtain_wall"},
        SPATIAL | PHYSICAL,
        frozenset({"ifc"}),
        doc="decomposition (IfcRelAggregates): spatial tree, curtain wall -> its panels/doors",
    ),
    "contains": RelationSpec(
        SPATIAL, PHYSICAL | {"space"}, frozenset({"ifc"}), doc="spatial container -> element"
    ),
    "hosted_in": RelationSpec(
        frozenset({"door", "window"}),
        frozenset({"wall", "curtain_wall"}),
        frozenset({"ifc"}),
        doc="door/window sits in a host element through an opening",
    ),
    "connects_to": RelationSpec(
        PHYSICAL, PHYSICAL, frozenset({"ifc"}), doc="element joins element"
    ),
    "bounds_space": RelationSpec(
        PHYSICAL,
        frozenset({"space"}),
        frozenset({"ifc", "geometry"}),
        doc="element forms a boundary of a space (IfcRelSpaceBoundary, or derived by probing)",
    ),  # fmt: skip
    "inside_space": RelationSpec(
        frozenset({"column"}),
        frozenset({"space"}),
        frozenset({"geometry"}),
        doc="element stands inside a space",
    ),  # fmt: skip
    "nested_in": RelationSpec(
        frozenset({"space"}),
        frozenset({"space"}),
        frozenset({"geometry"}),
        doc="space lies (mostly) inside a larger space",
    ),  # fmt: skip
    "adjacent_to": RelationSpec(
        frozenset({"space"}),
        frozenset({"space"}),
        frozenset({"geometry"}),
        symmetric=True,
        required_attrs=("via",),
        doc="two spaces on opposite sides of a separating element",
    ),  # fmt: skip
    "door_connects": RelationSpec(
        frozenset({"space"}),
        frozenset({"space"}),
        frozenset({"geometry"}),
        symmetric=True,
        required_attrs=("via",),
        doc="two spaces joined by a door (door state not considered)",
    ),  # fmt: skip
    "located_in": RelationSpec(
        frozenset({"access_point"}),
        frozenset({"space"}),
        frozenset({"geometry"}),
        doc="access point position lies in the (smallest) space",
    ),  # fmt: skip
}


def _json_safe(attrs: dict[str, Any], what: str) -> None:
    try:
        json.dumps(attrs)
    except (TypeError, ValueError) as exc:
        raise GraphError(f"{what}: attributes are not JSON-serialisable: {exc}") from exc


class BimSpatialGraph:
    """Thin validated wrapper around ``networkx.MultiDiGraph``."""

    def __init__(self) -> None:
        self.g: nx.MultiDiGraph = nx.MultiDiGraph()

    # ---- construction ---------------------------------------------------------------------
    def add_node(self, node_id: str, kind: str, **attrs: Any) -> None:
        if not node_id or not isinstance(node_id, str):
            raise GraphError("node id must be a non-empty string")
        if kind not in KINDS:
            raise GraphError(f"unknown node kind '{kind}' (allowed: {sorted(KINDS)})")
        if node_id in self.g:
            raise GraphError(f"duplicate node id '{node_id}'")
        _json_safe(attrs, f"node {node_id}")
        self.g.add_node(node_id, kind=kind, **attrs)

    def add_edge(
        self, src: str, dst: str, relation: str, provenance: str, **attrs: Any
    ) -> tuple[str, str]:
        spec = RELATIONS.get(relation)
        if spec is None:
            raise InvalidRelationshipError(
                f"unknown relation '{relation}' (allowed: {sorted(RELATIONS)})"
            )
        if provenance not in spec.provenance:
            raise InvalidRelationshipError(
                f"relation '{relation}' cannot have provenance '{provenance}' "
                f"(allowed: {sorted(spec.provenance)})"
            )
        for n in (src, dst):
            if n not in self.g:
                raise InvalidRelationshipError(f"edge endpoint '{n}' is not a node of the graph")
        ks, kd = self.g.nodes[src]["kind"], self.g.nodes[dst]["kind"]
        if ks not in spec.src or kd not in spec.dst:
            raise InvalidRelationshipError(
                f"'{relation}' cannot link {ks} -> {kd} "
                f"(allowed {sorted(spec.src)} -> {sorted(spec.dst)})"
            )
        if src == dst:
            raise InvalidRelationshipError(f"'{relation}' cannot link a node to itself ({src})")
        missing = [a for a in spec.required_attrs if a not in attrs]
        if missing:
            raise InvalidRelationshipError(f"'{relation}' requires attributes {missing}")
        _json_safe(attrs, f"edge {src}->{dst}")
        if spec.symmetric and src > dst:  # canonical order: symmetric relations are stored once
            src, dst = dst, src
        self.g.add_edge(src, dst, relation=relation, provenance=provenance, **attrs)
        return src, dst

    # ---- access ---------------------------------------------------------------------------
    def has(self, node_id: str) -> bool:
        return node_id in self.g

    def node(self, node_id: str) -> dict[str, Any]:
        return self.g.nodes[node_id]

    def nodes_of(self, kind: str) -> list[str]:
        return [n for n, d in self.g.nodes(data=True) if d["kind"] == kind]

    def edges_of(
        self, node_id: str, relation: str | None = None, direction: str = "both"
    ) -> list[tuple[str, str, dict[str, Any], str]]:
        """(other_node, relation, attrs, direction) for edges touching ``node_id``.

        ``direction`` is 'out', 'in' or 'both'. Symmetric relations are reported as 'both'.
        """
        if direction not in ("out", "in", "both"):
            raise InvalidRelationshipError(f"direction must be out/in/both, got '{direction}'")
        if relation is not None and relation not in RELATIONS:
            raise InvalidRelationshipError(f"unknown relation '{relation}'")
        out = []
        if direction in ("out", "both"):
            for _, dst, d in self.g.out_edges(node_id, data=True):
                out.append(
                    (dst, d["relation"], d, "both" if RELATIONS[d["relation"]].symmetric else "out")
                )
        if direction in ("in", "both"):
            for src, _, d in self.g.in_edges(node_id, data=True):
                out.append(
                    (src, d["relation"], d, "both" if RELATIONS[d["relation"]].symmetric else "in")
                )
        if relation is not None:
            out = [e for e in out if e[1] == relation]
        return out

    def counts(self) -> dict[str, dict[str, int]]:
        nodes: dict[str, int] = {}
        for _, d in self.g.nodes(data=True):
            nodes[d["kind"]] = nodes.get(d["kind"], 0) + 1
        edges: dict[str, int] = {}
        for _, _, d in self.g.edges(data=True):
            k = f"{d['relation']}/{d['provenance']}"
            edges[k] = edges.get(k, 0) + 1
        return {"nodes": dict(sorted(nodes.items())), "edges": dict(sorted(edges.items()))}

    # ---- serialisation (reload re-validates every node and edge) --------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "nodes": [{"id": n, **d} for n, d in self.g.nodes(data=True)],
            "edges": [{"source": u, "target": v, **d} for u, v, d in self.g.edges(data=True)],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BimSpatialGraph:
        graph = cls()
        for n in data["nodes"]:
            attrs = {k: v for k, v in n.items() if k not in ("id", "kind")}
            graph.add_node(n["id"], n["kind"], **attrs)
        for e in data["edges"]:
            attrs = {
                k: v
                for k, v in e.items()
                if k not in ("source", "target", "relation", "provenance")
            }
            graph.add_edge(e["source"], e["target"], e["relation"], e["provenance"], **attrs)
        return graph
