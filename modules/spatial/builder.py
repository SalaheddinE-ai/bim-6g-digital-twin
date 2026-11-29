"""Build the BIM spatial graph from the M01 Building Data Model and the M02 meshes.

Relations stated by the IFC file (provenance ``ifc``) are copied as they are. Everything else is
INFERRED from the validated meshes (provenance ``geometry``) and carries its evidence:

* ``nested_in``     space lies (mostly) inside a larger space (sampled point-in-mesh)
* ``bounds_space``  element has a room on a side (probes just outside its faces)
* ``adjacent_to`` / ``door_connects``  mirrored probes: one point outside each face of a thin
  element at the same lateral position; a pair of different rooms is one observation
* ``inside_space``  column whose centre lies in a space
"""

from __future__ import annotations

import logging
from collections import Counter
from pathlib import Path

import numpy as np

from backend.config import SpatialSettings
from modules.bim.schemas import BimElement, BuildingModel
from modules.geometry.schemas import GeometryModel

from . import geom
from .engine import MeshStore, SpatialEngine
from .errors import GraphError, InvalidRelationshipError
from .graph import KINDS, BimSpatialGraph
from .schemas import SpatialIssue

logger = logging.getLogger(__name__)
PROBED = ("wall", "door", "window")  # thin elements that separate spaces
_NO_RELATION = "geometry (this IFC has no IfcRelSpaceBoundary)"


class _Issues:
    def __init__(self) -> None:
        self._d: dict[str, SpatialIssue] = {}

    def add(self, severity: str, code: str, message: str, example: str | None = None) -> None:
        issue = self._d.setdefault(
            code, SpatialIssue(severity=severity, code=code, message=message, count=0)
        )
        issue.count += 1
        if example and len(issue.examples) < 5:
            issue.examples.append(example)

    def result(self) -> list[SpatialIssue]:
        return list(self._d.values())


def _floor_area(v: np.ndarray, f: np.ndarray) -> float | None:
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    cross = np.cross(b - a, c - a)
    area = 0.5 * np.linalg.norm(cross, axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        nz = cross[:, 2] / (2.0 * area)
    total = float(area[nz <= -0.9].sum())
    return total if total > 0 else None


def _node_attrs(e: BimElement) -> dict:
    ref = (
        (e.properties.get("Pset_SpaceCommon") or {}).get("Reference")
        if e.category == "space"
        else None
    )
    attrs = {
        "ifc_class": e.ifc_class, "name": e.name, "long_name": e.long_name, "reference": ref,
        "storey_id": e.spatial.storey_global_id, "storey_name": e.spatial.storey_name,
        "storey_elevation_m": e.spatial.storey_elevation_m,
    }  # fmt: skip
    return {k: v for k, v in attrs.items() if v is not None}


def build_spatial_graph(
    model: BuildingModel,
    geometry: GeometryModel,
    meshes: dict[str, tuple[np.ndarray, np.ndarray]],
    *,
    settings: SpatialSettings | None = None,
    geometry_dir: Path | str | None = None,
) -> SpatialEngine:
    cfg = settings or SpatialSettings()
    issues = _Issues()
    graph = BimSpatialGraph()
    records = {}
    for r in geometry.meshes:
        records.setdefault(r.global_id, r)

    # ---- nodes ---------------------------------------------------------------------------------
    el_by_id: dict[str, BimElement] = {}
    for e in model.elements:
        if e.category not in KINDS:
            continue
        if not e.global_id:
            issues.add(
                "warning", "ELEMENT_WITHOUT_GLOBAL_ID", "element has no GlobalId, skipped", e.name
            )
            continue
        if e.global_id in el_by_id:
            issues.add(
                "warning",
                "DUPLICATE_GLOBAL_ID",
                "duplicate GlobalId, later one skipped",
                e.global_id,
            )
            continue
        attrs = _node_attrs(e)
        rec = records.get(e.global_id)
        if rec is not None and rec.key in meshes:
            attrs.update(
                mesh_key=rec.key, mesh_file=rec.mesh_file, bbox_min_m=list(rec.bbox_min_m),
                bbox_max_m=list(rec.bbox_max_m), in_radio_scene=rec.include_in_radio_scene,
            )  # fmt: skip
            if rec.material is not None:
                attrs.update(
                    em_material=rec.material.em_material, material_status=rec.material.status
                )
            if e.category == "space":
                v, f = meshes[rec.key]
                attrs["volume_m3"] = rec.volume_m3
                area = _floor_area(v, f)
                if area is not None:
                    attrs["floor_area_m2"] = round(area, 3)
                if not rec.watertight:
                    issues.add(
                        "warning",
                        "SPACE_NOT_CLOSED",
                        "room mesh is not closed: containment unreliable",
                        e.global_id,
                    )
        elif rec is not None and e.category == "space":
            issues.add("warning", "SPACE_NO_MESH", "space without usable mesh", e.global_id)
        el_by_id[e.global_id] = e
        graph.add_node(e.global_id, e.category, **attrs)

    store = MeshStore(preloaded=meshes, directory=Path(geometry_dir) if geometry_dir else None)
    engine = SpatialEngine(
        graph, store, building_id=model.building_id, source_sha256=model.source.sha256,
        origin_offset_m=geometry.coordinate_system.origin_offset_m,
        settings=cfg.model_dump(mode="json"),
    )  # fmt: skip

    # ---- relations stated by the IFC file --------------------------------------------------------
    for r in model.relationships:
        if r.source_global_id not in el_by_id or r.target_global_id not in el_by_id:
            issues.add(
                "info",
                "DANGLING_RELATIONSHIP",
                "IFC relation points to an element not in the model",
                r.kind,
            )
            continue
        try:
            attrs = {
                k: v for k, v in r.attributes.items() if isinstance(v, (str, int, float, bool))
            }
            graph.add_edge(r.source_global_id, r.target_global_id, r.kind, "ifc", **attrs)
        except (InvalidRelationshipError, GraphError) as exc:
            issues.add("warning", "INVALID_IFC_RELATIONSHIP", f"rejected: {exc}", r.kind)
    has_ifc_bounds = any(d["relation"] == "bounds_space" for *_, d in graph.g.edges(data=True))

    # ---- spaces: interior points, nesting, overlaps ----------------------------------------------
    _spaces(engine, cfg, issues)

    # ---- walls/doors/windows: which rooms are on each side ---------------------------------------
    _probe_separating_elements(engine, cfg, issues)

    # ---- columns inside rooms -
    cols = [n for n in graph.nodes_of("column") if graph.node(n).get("mesh_key")]
    if cols:
        centres = np.array(
            [
                (np.asarray(graph.node(n)["bbox_min_m"]) + graph.node(n)["bbox_max_m"]) / 2
                for n in cols
            ]
        )
        for n, sid in zip(cols, engine._locate_many(centres), strict=True):
            if sid:
                graph.add_edge(
                    n, sid, "inside_space", "geometry", probes=1, method="bbox-centre point-in-mesh"
                )

    engine.issues = issues.result()
    engine.derived_note = (
        "IFC IfcRelSpaceBoundary present; geometry-derived relations complement it"
        if has_ifc_bounds
        else _NO_RELATION
    )
    logger.info("spatial graph %s: %s", model.building_id, graph.counts())
    return engine


def _spaces(engine: SpatialEngine, cfg: SpatialSettings, issues: _Issues) -> None:
    g = engine.graph
    ids = engine._sp_ids
    n = len(ids)
    vols = engine._sp_vol
    # interior representative point: bbox centre if inside, else seeded rejection sampling
    for i, sid in enumerate(ids):
        mesh = engine._mesh(sid)
        lo, hi = engine._sp_min[i], engine._sp_max[i]
        centre = (lo + hi) / 2
        point = centre if geom.points_in_mesh(centre, *mesh)[0] else None
        if point is None:
            rng = np.random.default_rng(cfg.random_seed + i)
            cand = lo + rng.random((400, 3)) * (hi - lo)
            inside = cand[geom.points_in_mesh(cand, *mesh)]
            point = inside[0] if len(inside) else None
        if point is not None:
            g.node(sid)["representative_point_m"] = [float(x) for x in point]
        else:
            issues.add("warning", "SPACE_NO_INTERIOR_POINT", "no interior point found", sid)
    # nesting / overlaps by sampled containment
    frac = np.zeros((n, n))
    for i, sid in enumerate(ids):
        rng = np.random.default_rng(cfg.random_seed + 10_000 + i)
        lo, hi = engine._sp_min[i], engine._sp_max[i]
        pts = lo + rng.random((cfg.overlap_samples, 3)) * (hi - lo)
        own = pts[geom.points_in_mesh(pts, *engine._mesh(sid))]
        if not len(own):
            continue
        for j, other in enumerate(ids):
            if i == j or not (np.all(engine._sp_min[j] < hi) and np.all(engine._sp_max[j] > lo)):
                continue
            frac[i, j] = geom.points_in_mesh(own, *engine._mesh(other)).mean()
    nested_pairs = set()
    for i, sid in enumerate(ids):
        parents = [
            j for j in range(n) if frac[i, j] >= cfg.nesting_min_fraction and vols[j] > vols[i]
        ]
        if parents:
            j = min(parents, key=lambda k: vols[k])
            g.add_edge(sid, ids[j], "nested_in", "geometry", fraction=round(float(frac[i, j]), 3),
                       method="sampled point-in-mesh")  # fmt: skip
            nested_pairs.add((i, j))
    for i in range(n):
        for j in range(i + 1, n):
            f_max = max(frac[i, j], frac[j, i])
            if cfg.overlap_report_min_fraction <= f_max < cfg.nesting_min_fraction and not (
                {(i, j), (j, i)} & nested_pairs
            ):
                pair = f"{g.node(ids[i]).get('name')}~{g.node(ids[j]).get('name')}:{f_max:.2f}"
                issues.add(
                    "info",
                    "SPACE_PARTIAL_OVERLAP",
                    "two spaces overlap partially (neither nests in the other)",
                    pair,
                )


def _probe_separating_elements(
    engine: SpatialEngine, cfg: SpatialSettings, issues: _Issues
) -> None:
    g = engine.graph
    if not engine._sp_ids:
        return
    for kind in PROBED:
        for nid in g.nodes_of(kind):
            d = g.node(nid)
            if not d.get("mesh_key"):
                continue
            v, f = engine._mesh(nid)
            plus, minus = [], []
            for off in cfg.probe_offsets_m:
                p, m, _ = geom.mirrored_probes(
                    v, f, offset=off, max_samples=cfg.max_probes_per_element,
                    min_area=cfg.min_probe_face_area_m2, z_margin=cfg.probe_z_margin_m,
                )  # fmt: skip
                if len(p):
                    plus.append(p)
                    minus.append(m)
            if not plus:
                issues.add(
                    "info", "NO_PROBE_FACES", f"{kind} has no usable faces for room probing", nid
                )
                continue
            a_rooms = engine._locate_many(np.vstack(plus))
            b_rooms = engine._locate_many(np.vstack(minus))
            seen: Counter = Counter()
            pairs: Counter = Counter()
            one_sided: Counter = Counter()
            for a, b in zip(a_rooms, b_rooms, strict=True):
                for s in (a, b):
                    if s:
                        seen[s] += 1
                if a and b and a != b:
                    pairs[tuple(sorted((a, b)))] += 1
                elif bool(a) != bool(b):
                    one_sided[a or b] += 1
            for sid, cnt in seen.items():
                if cnt >= cfg.min_probe_hits:
                    g.add_edge(nid, sid, "bounds_space", "geometry", probes=cnt,
                               method="mirrored point-in-mesh probes")  # fmt: skip
            asserted = 0
            for (s1, s2), cnt in pairs.items():
                if cnt < cfg.min_probe_hits:
                    continue
                asserted += 1
                attrs = {
                    "via": nid,
                    "via_kind": kind,
                    "probes": cnt,
                    "method": "mirrored point-in-mesh probes",
                }
                g.add_edge(s1, s2, "adjacent_to", "geometry", **attrs)
                if kind == "door":
                    g.add_edge(s1, s2, "door_connects", "geometry", **attrs)
            if kind == "door" and not asserted:
                lone = [s for s, c in one_sided.items() if c >= cfg.min_probe_hits]
                if lone:
                    d["leads_to_unspaced"] = True
                    d["unspaced_from"] = sorted(lone)
                else:
                    issues.add(
                        "info", "DOOR_NO_ROOM_EVIDENCE", "door touches no space on either side", nid
                    )
