"""SpatialEngine: the query API over the BIM spatial graph + the validated meshes.

All positions are metres. ``frame="world"`` (default) means IFC world coordinates (the frame of the
BIM placements); ``frame="mesh"`` is the M02 mesh frame (world minus ``origin_offset_m``).
Geometry-dependent answers (room location, obstruction) always come from the actual meshes.
"""

from __future__ import annotations

import json
import logging
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from modules.geometry import meshops

from . import geom
from .errors import (
    AmbiguousRoomError,
    ElementNotFoundError,
    InvalidPositionError,
    InvalidRelationshipError,
    NotARoomError,
    SpatialError,
)
from .graph import PHYSICAL, RELATIONS, SCHEMA_VERSION, BimSpatialGraph
from .schemas import (
    AccessPointInfo,
    AdjacentRoom,
    ConnectedSpace,
    ElementInfo,
    ElementRef,
    NearbyAccessPoint,
    ObstructionHit,
    ObstructionReport,
    RelationshipInfo,
    RoomDetails,
    SpaceRef,
    SpatialIssue,
    ViaElement,
)

logger = logging.getLogger(__name__)
Mesh = tuple[np.ndarray, np.ndarray]


class MeshStore:
    """Meshes by record key: pre-loaded arrays and/or PLY files loaded lazily."""

    def __init__(self, preloaded: dict[str, Mesh] | None = None, directory: Path | None = None):
        self._cache: dict[str, Mesh] = dict(preloaded or {})
        self._dir = Path(directory) if directory else None

    def get(self, key: str, mesh_file: str | None = None) -> Mesh:
        if key not in self._cache:
            if self._dir is None or not mesh_file:
                raise SpatialError(f"mesh '{key}' is not available (no geometry directory)")
            self._cache[key] = meshops.read_ply(self._dir / mesh_file)
        return self._cache[key]


class SpatialEngine:
    def __init__(
        self,
        graph: BimSpatialGraph,
        meshes: MeshStore,
        *,
        building_id: str,
        source_sha256: str,
        origin_offset_m: Sequence[float] = (0.0, 0.0, 0.0),
        settings: dict | None = None,
        issues: list[SpatialIssue] | None = None,
        derived_note: str | None = None,
    ):
        self.graph = graph
        self.meshes = meshes
        self.building_id = building_id
        self.source_sha256 = source_sha256
        self.offset = np.asarray(origin_offset_m, dtype=float)
        self.settings = settings or {}
        self.issues = issues or []
        self.derived_note = derived_note
        self._index()

    # ================================================================= indexing / helpers ====
    def _index(self) -> None:
        g = self.graph
        sp = [n for n in g.nodes_of("space") if g.node(n).get("mesh_key")]
        self._sp_ids = sp
        self._sp_min = np.array([g.node(n)["bbox_min_m"] for n in sp]).reshape(-1, 3)
        self._sp_max = np.array([g.node(n)["bbox_max_m"] for n in sp]).reshape(-1, 3)
        self._sp_vol = np.array([g.node(n).get("volume_m3") or np.inf for n in sp])
        ob = [
            n for n, d in g.g.nodes(data=True)
            if d["kind"] in PHYSICAL and d.get("in_radio_scene") and d.get("mesh_key")
        ]  # fmt: skip
        self._ob_ids = ob
        self._ob_min = np.array([g.node(n)["bbox_min_m"] for n in ob]).reshape(-1, 3)
        self._ob_max = np.array([g.node(n)["bbox_max_m"] for n in ob]).reshape(-1, 3)

    def _mesh(self, node_id: str) -> Mesh:
        d = self.graph.node(node_id)
        return self.meshes.get(d["mesh_key"], d.get("mesh_file"))

    def _point(self, p: Any, frame: str = "world") -> np.ndarray:
        if frame not in ("world", "mesh"):
            raise InvalidPositionError(f"frame must be 'world' or 'mesh', got '{frame}'")
        try:
            a = np.asarray(p, dtype=float)
        except (TypeError, ValueError) as exc:
            raise InvalidPositionError(f"position is not numeric: {p!r}") from exc
        if a.shape != (3,) or not np.all(np.isfinite(a)):
            raise InvalidPositionError(f"position must be 3 finite numbers (metres), got {p!r}")
        return a - self.offset if frame == "world" else a

    def _world(self, p: np.ndarray) -> tuple[float, float, float]:
        q = p + self.offset
        return (float(q[0]), float(q[1]), float(q[2]))

    def _ref(self, node_id: str) -> ElementRef:
        d = self.graph.node(node_id)
        return ElementRef(global_id=node_id, kind=d["kind"], name=d.get("name"))

    def _space_ref(self, node_id: str) -> SpaceRef:
        d = self.graph.node(node_id)
        return SpaceRef(
            global_id=node_id, name=d.get("name"), long_name=d.get("long_name"),
            reference=d.get("reference"), storey_name=d.get("storey_name"),
        )  # fmt: skip

    def _require(self, node_id: str) -> dict:
        if not isinstance(node_id, str) or not self.graph.has(node_id):
            raise ElementNotFoundError(f"no element with identifier {node_id!r}")
        return self.graph.node(node_id)

    def _locate_many(self, pts_mesh: np.ndarray) -> list[str | None]:
        """Smallest-volume space containing each point (None if outside every space)."""
        pts = np.asarray(pts_mesh, float).reshape(-1, 3)
        best: list[str | None] = [None] * len(pts)
        best_vol = np.full(len(pts), np.inf)
        pad = 1e-6
        for i, sid in enumerate(self._sp_ids):
            cand = np.flatnonzero(
                np.all((pts >= self._sp_min[i] - pad) & (pts <= self._sp_max[i] + pad), axis=1)
            )
            if not len(cand):
                continue
            inside = cand[geom.points_in_mesh(pts[cand], *self._mesh(sid))]
            for c in inside:
                if self._sp_vol[i] < best_vol[c]:
                    best[c], best_vol[c] = sid, self._sp_vol[i]
        return best

    # ================================================================= public queries ========
    def get_element_by_global_id(self, global_id: str) -> ElementInfo:
        d = self._require(global_id)
        counts: dict[str, int] = {}
        for _, rel, _, _ in self.graph.edges_of(global_id):
            counts[rel] = counts.get(rel, 0) + 1
        return ElementInfo(
            global_id=global_id, kind=d["kind"], ifc_class=d.get("ifc_class"), name=d.get("name"),
            long_name=d.get("long_name"), reference=d.get("reference"),
            storey_id=d.get("storey_id"), storey_name=d.get("storey_name"),
            in_radio_scene=d.get("in_radio_scene"), em_material=d.get("em_material"),
            material_status=d.get("material_status"), bbox_min_m=d.get("bbox_min_m"),
            bbox_max_m=d.get("bbox_max_m"), relationship_counts=counts,
        )  # fmt: skip

    def resolve_room(self, identifier: str) -> str:
        """GlobalId, or a unique name / reference / long name. Ambiguity is an error."""
        if not isinstance(identifier, str) or not identifier.strip():
            raise ElementNotFoundError("empty room identifier")
        if self.graph.has(identifier):
            if self.graph.node(identifier)["kind"] != "space":
                raise NotARoomError(
                    f"'{identifier}' is a {self.graph.node(identifier)['kind']}, not a space"
                )
            return identifier
        q = identifier.strip().lower()
        spaces = self.graph.nodes_of("space")
        for field in ("name", "reference", "long_name"):
            hits = [s for s in spaces if str(self.graph.node(s).get(field) or "").lower() == q]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                raise AmbiguousRoomError(
                    identifier, [self._space_ref(h).model_dump() for h in hits]
                )
        raise ElementNotFoundError(f"no space matches '{identifier}'")

    def get_room_details(self, room: str) -> RoomDetails:
        rid = self.resolve_room(room)
        d = self.graph.node(rid)
        bounding: dict[str, list[ElementRef]] = {}
        inside: list[ElementRef] = []
        parent, children, aps, unspaced = None, [], [], []
        for other, rel, _, _ in self.graph.edges_of(rid, direction="in"):
            if rel == "bounds_space":
                bounding.setdefault(self.graph.node(other)["kind"], []).append(self._ref(other))
            elif rel == "inside_space":
                inside.append(self._ref(other))
            elif rel == "nested_in":
                children.append(self._space_ref(other))
            elif rel == "located_in":
                aps.append(other)
        for other, rel, _, _ in self.graph.edges_of(rid, direction="out"):
            if rel == "nested_in":
                parent = self._space_ref(other)
        for ref in bounding.get("door", []):
            if self.graph.node(ref.global_id).get("leads_to_unspaced"):
                unspaced.append(ref.global_id)
        adjacent = [a.room for a in self.get_adjacent_rooms(rid)]
        connected = [c.room for c in self.get_connected_spaces(rid, max_hops=1)]
        lo, hi = d.get("bbox_min_m"), d.get("bbox_max_m")
        return RoomDetails(
            room=self._space_ref(rid), storey_id=d.get("storey_id"),
            storey_elevation_m=d.get("storey_elevation_m"), volume_m3=d.get("volume_m3"),
            floor_area_m2=d.get("floor_area_m2"),
            height_m=(hi[2] - lo[2]) if lo and hi else None, bbox_min_m=lo, bbox_max_m=hi,
            parent_space=parent, child_spaces=children, bounding_elements=bounding,
            inside_elements=inside, adjacent_rooms=adjacent, connected_rooms=connected,
            doors_to_unspaced_area=unspaced, access_points=aps,
            derived_from=self.derived_note or RoomDetails.model_fields["derived_from"].default,
        )  # fmt: skip

    def get_adjacent_rooms(self, room: str, via: str = "any") -> list[AdjacentRoom]:
        """Spaces on the other side of a separating element (wall, door, window, curtain wall)."""
        if via not in ("any", "wall", "door", "window", "curtain_wall"):
            raise InvalidRelationshipError(f"unknown 'via' filter '{via}'")
        rid = self.resolve_room(room)
        grouped: dict[str, list[ViaElement]] = {}
        for other, _, attrs, _ in self.graph.edges_of(rid, "adjacent_to"):
            if via != "any" and attrs.get("via_kind") != via:
                continue
            grouped.setdefault(other, []).append(
                ViaElement(
                    global_id=attrs["via"],
                    kind=attrs.get("via_kind", "?"),
                    name=self.graph.node(attrs["via"]).get("name"),
                    probes=attrs.get("probes", 0),
                )  # fmt: skip
            )
        out = [AdjacentRoom(room=self._space_ref(o), via=v) for o, v in grouped.items()]
        return sorted(out, key=lambda a: (a.room.name or "", a.room.global_id))

    def get_connected_spaces(self, room: str, max_hops: int | None = None) -> list[ConnectedSpace]:
        """Spaces reachable through doors (breadth-first, shortest door path)."""
        if max_hops is not None and max_hops < 1:
            raise InvalidRelationshipError("max_hops must be >= 1")
        rid = self.resolve_room(room)
        seen = {rid: (0, [])}
        queue = deque([rid])
        while queue:
            cur = queue.popleft()
            hops, path = seen[cur]
            if max_hops is not None and hops >= max_hops:
                continue
            for other, _, attrs, _ in sorted(
                self.graph.edges_of(cur, "door_connects"), key=lambda e: (e[0], e[2]["via"])
            ):
                if other not in seen:
                    seen[other] = (hops + 1, [*path, attrs["via"]])
                    queue.append(other)
        out = [
            ConnectedSpace(room=self._space_ref(s), hops=h, doors=p)
            for s, (h, p) in seen.items() if s != rid
        ]  # fmt: skip
        return sorted(out, key=lambda c: (c.hops, c.room.name or "", c.room.global_id))

    def get_elements_in_room(
        self, room: str, relation: str = "all", kinds: Sequence[str] | None = None
    ) -> list[RelationshipInfo]:
        """Elements that bound ('bounding'), stand inside ('inside') or are related to a room."""
        if relation not in ("all", "bounding", "inside"):
            raise InvalidRelationshipError(
                f"relation must be all/bounding/inside, got '{relation}'"
            )
        if kinds is not None:
            bad = [k for k in kinds if k not in PHYSICAL]
            if bad:
                raise InvalidRelationshipError(f"unknown element kinds {bad}")
        rid = self.resolve_room(room)
        wanted = {"bounding": {"bounds_space"}, "inside": {"inside_space"}}.get(
            relation, {"bounds_space", "inside_space"}
        )
        out = []
        for other, rel, attrs, direction in self.graph.edges_of(rid, direction="in"):
            if rel in wanted and (kinds is None or self.graph.node(other)["kind"] in kinds):
                out.append(self._rel_info(rel, direction, other, attrs))
        return sorted(out, key=lambda r: (r.other.kind, r.other.name or "", r.other.global_id))

    def get_spatial_relationships(
        self,
        element_id: str,
        relation: str | None = None,
        direction: str = "both",
        provenance: str | None = None,
    ) -> list[RelationshipInfo]:
        self._require(element_id)
        if provenance not in (None, "ifc", "geometry", "user"):
            raise InvalidRelationshipError(f"unknown provenance '{provenance}'")
        out = [
            self._rel_info(rel, dr, other, attrs)
            for other, rel, attrs, dr in self.graph.edges_of(element_id, relation, direction)
            if provenance is None or attrs["provenance"] == provenance
        ]
        return sorted(out, key=lambda r: (r.relation, r.other.name or "", r.other.global_id))

    def _rel_info(self, rel: str, direction: str, other: str, attrs: dict) -> RelationshipInfo:
        extra = {k: v for k, v in attrs.items() if k not in ("relation", "provenance")}
        return RelationshipInfo(
            relation=rel, direction=direction, other=self._ref(other),
            provenance=attrs["provenance"], attrs=extra,
        )  # fmt: skip

    # ---- geometric queries ------------------------------------------------------------------
    def locate_point(self, position: Any, frame: str = "world") -> SpaceRef | None:
        """Smallest space containing the point (nested spaces resolve to the innermost one)."""
        sid = self._locate_many(self._point(position, frame))[0]
        return self._space_ref(sid) if sid else None

    def spaces_containing(self, position: Any, frame: str = "world") -> list[SpaceRef]:
        """All spaces containing the point, innermost first."""
        p = self._point(position, frame).reshape(1, 3)
        hits = []
        for i, sid in enumerate(self._sp_ids):
            if (
                np.all((p >= self._sp_min[i]) & (p <= self._sp_max[i]))
                and geom.points_in_mesh(p, *self._mesh(sid))[0]
            ):
                hits.append((self._sp_vol[i], sid))
        return [self._space_ref(s) for _, s in sorted(hits)]

    def find_elements_between_positions(
        self,
        a: Any,
        b: Any,
        *,
        frame: str = "world",
        kinds: Sequence[str] | None = None,
    ) -> ObstructionReport:
        """Solid elements the straight segment a->b crosses, in order, from the actual meshes."""
        p0, p1 = self._point(a, frame), self._point(b, frame)
        length = float(np.linalg.norm(p1 - p0))
        if length < 1e-9:
            raise InvalidPositionError("the two positions are identical")
        if kinds is not None:
            bad = [k for k in kinds if k not in PHYSICAL]
            if bad:
                raise InvalidRelationshipError(f"unknown element kinds {bad}")
        hits: list[ObstructionHit] = []
        mask = geom.segment_aabb_mask(p0, p1, self._ob_min, self._ob_max)
        for i in np.flatnonzero(mask):
            nid = self._ob_ids[i]
            d = self.graph.node(nid)
            if kinds is not None and d["kind"] not in kinds:
                continue
            ts = geom.segment_hits(p0, p1, *self._mesh(nid))
            if not len(ts):
                continue
            inside = float((ts[1::2] - ts[0::2]).sum() * length) if len(ts) % 2 == 0 else None
            hits.append(
                ObstructionHit(
                    global_id=nid,
                    kind=d["kind"],
                    ifc_class=d.get("ifc_class"),
                    name=d.get("name"),
                    em_material=d.get("em_material"),
                    material_status=d.get("material_status"),
                    n_crossings=len(ts),
                    first_distance_m=float(ts[0] * length),
                    last_distance_m=float(ts[-1] * length),
                    inside_length_m=inside,
                )  # fmt: skip
            )
        hits.sort(key=lambda h: (h.first_distance_m, h.global_id))
        by_kind: dict[str, int] = {}
        for h in hits:
            by_kind[h.kind] = by_kind.get(h.kind, 0) + 1
        caveats = ["radio material classes are assumptions (M02), not measurements"]
        if "door" in by_kind:
            caveats.append("door open/closed state is not modelled: doors are counted as solid")
        if any(h.inside_length_m is None for h in hits):
            caveats.append("odd crossing count for some element (open mesh or grazing hit)")
        s0, s1 = self._locate_many(np.vstack([p0, p1]))
        return ObstructionReport(
            start_m=tuple(float(x) for x in np.asarray(a, float)),
            end_m=tuple(float(x) for x in np.asarray(b, float)),
            frame=frame, distance_m=length,
            start_space=self._space_ref(s0) if s0 else None,
            end_space=self._space_ref(s1) if s1 else None,
            hits=hits, by_kind=by_kind, caveats=caveats,
        )  # fmt: skip

    # ---- access points -----------------------------------------------------------------------
    def add_access_point(
        self, ap_id: str, position: Any, *, frame: str = "world", name: str | None = None
    ) -> AccessPointInfo:
        p = self._point(position, frame)
        self.graph.add_node(
            ap_id, "access_point", name=name or ap_id,
            position_mesh_m=[float(x) for x in p], provenance="user",
        )  # fmt: skip
        sid = self._locate_many(p)[0]
        warning = None
        if sid:
            self.graph.add_edge(ap_id, sid, "located_in", "geometry", method="point-in-mesh")
        else:
            warning = "position is outside every space"
        return AccessPointInfo(
            ap_id=ap_id, name=name or ap_id, position_m=self._world(p),
            space=self._space_ref(sid) if sid else None, warning=warning,
        )  # fmt: skip

    def remove_access_point(self, ap_id: str) -> None:
        if not self.graph.has(ap_id) or self.graph.node(ap_id)["kind"] != "access_point":
            raise ElementNotFoundError(f"no access point '{ap_id}'")
        self.graph.g.remove_node(ap_id)

    def access_points(self) -> list[AccessPointInfo]:
        out = []
        for ap in self.graph.nodes_of("access_point"):
            d = self.graph.node(ap)
            p = np.asarray(d["position_mesh_m"])
            sid = next((o for o, r, _, _ in self.graph.edges_of(ap, "located_in", "out")), None)
            out.append(
                AccessPointInfo(
                    ap_id=ap,
                    name=d.get("name"),
                    position_m=self._world(p),
                    space=self._space_ref(sid) if sid else None,
                )  # fmt: skip
            )
        return out

    def representative_point(self, node_id: str) -> np.ndarray:
        """A point (mesh frame) belonging to the element: interior for spaces, bbox centre else."""
        d = self._require(node_id)
        if d["kind"] == "access_point":
            return np.asarray(d["position_mesh_m"], float)
        if d.get("representative_point_m"):
            return np.asarray(d["representative_point_m"], float)
        if not d.get("bbox_min_m"):
            raise SpatialError(f"element '{node_id}' has no geometry")
        return (np.asarray(d["bbox_min_m"]) + np.asarray(d["bbox_max_m"])) / 2.0

    def get_nearby_access_points(
        self,
        reference: Any,
        radius_m: float,
        *,
        frame: str = "world",
        check_obstruction: bool = True,
    ) -> list[NearbyAccessPoint]:
        """Access points within ``radius_m`` of a position, element, space or access point."""
        if not np.isfinite(radius_m) or radius_m <= 0:
            raise InvalidPositionError(
                f"radius must be a positive number of metres, got {radius_m!r}"
            )
        if isinstance(reference, str):
            rid = reference if self.graph.has(reference) else self.resolve_room(reference)
            ref_mesh = self.representative_point(rid)
            reference = rid
        else:
            ref_mesh = self._point(reference, frame)
        ref_space = self._locate_many(ref_mesh)[0]
        out = []
        for ap in self.graph.nodes_of("access_point"):
            if isinstance(reference, str) and ap == reference:
                continue
            pos = np.asarray(self.graph.node(ap)["position_mesh_m"], float)
            dist = float(np.linalg.norm(pos - ref_mesh))
            if dist > radius_m:
                continue
            ap_space = next((o for o, *_ in self.graph.edges_of(ap, "located_in", "out")), None)
            by_kind, n_obs = None, None
            if check_obstruction and dist > 1e-9:
                rep = self.find_elements_between_positions(ref_mesh, pos, frame="mesh")
                by_kind, n_obs = rep.by_kind, len(rep.hits)
            out.append(
                NearbyAccessPoint(
                    ap_id=ap,
                    name=self.graph.node(ap).get("name"),
                    distance_m=dist,
                    space=self._space_ref(ap_space) if ap_space else None,
                    same_room=bool(ap_space) and ap_space == ref_space,
                    obstructions_by_kind=by_kind,
                    n_obstructing_elements=n_obs,
                )  # fmt: skip
            )
        return sorted(out, key=lambda r: (r.distance_m, r.ap_id))

    # ================================================================= persistence ===========
    def to_document(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "building_id": self.building_id,
            "source_sha256": self.source_sha256,
            "origin_offset_m": [float(x) for x in self.offset],
            "settings": self.settings,
            "derived_note": self.derived_note,
            "counts": self.graph.counts(),
            "issues": [i.model_dump() for i in self.issues],
            **self.graph.to_dict(),
        }

    def save(self, storage_dir: Path | str) -> Path:
        path = Path(storage_dir) / "spatial" / self.building_id / "spatial_graph.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_document(), indent=1), encoding="utf-8")
        return path

    @classmethod
    def from_document(cls, doc: dict[str, Any], meshes: MeshStore) -> SpatialEngine:
        if doc.get("schema_version") != SCHEMA_VERSION:
            raise SpatialError(f"unsupported spatial graph schema {doc.get('schema_version')!r}")
        return cls(
            BimSpatialGraph.from_dict(doc), meshes, building_id=doc["building_id"],
            source_sha256=doc["source_sha256"], origin_offset_m=doc["origin_offset_m"],
            settings=doc.get("settings"), derived_note=doc.get("derived_note"),
            issues=[SpatialIssue.model_validate(i) for i in doc.get("issues", [])],
        )  # fmt: skip

    @classmethod
    def load(cls, storage_dir: Path | str, building_id: str) -> SpatialEngine:
        storage = Path(storage_dir)
        doc = json.loads(
            (storage / "spatial" / building_id / "spatial_graph.json").read_text(encoding="utf-8")
        )
        return cls.from_document(doc, MeshStore(directory=storage / "geometry" / building_id))


__all__ = ["MeshStore", "SpatialEngine", "RELATIONS"]
