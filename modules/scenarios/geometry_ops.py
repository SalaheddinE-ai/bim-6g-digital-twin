"""Apply M07 modifications to an M02 GeometryModel (pure: no storage layout, no Sionna).

Rules
- Records are never deleted: an element leaves the radio scene with include_in_radio_scene=False and an
  M07 `excluded_reason`, so its IFC GlobalId, mesh and history stay traceable.
- Restoring (door closed) puts back the element's ORIGINAL baseline record, byte-for-byte equal once
  serialised: opening then closing a door gives the baseline geometry hash again.
- New elements (partitions) get a deterministic IFC GlobalId and a closed box mesh.
- Every check produces a ScenarioIssue; any ERROR rejects the whole scenario (the manager writes
  nothing). Nothing here guesses: unknown wall properties are WARNINGs, not silent passes.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from modules.geometry.materials import MaterialAssignment
from modules.geometry.schemas import GeometryModel, MeshRecord
from modules.scene.materials import _norm
from modules.scene.ply_io import is_closed, read_ply, write_ply
from modules.scene.schemas import RadioMaterialMapping, StoreyRecord
from modules.scene.storeys import storey_ceiling
from modules.spatial.geom import points_in_mesh

from .guid import deterministic_guid
from .schemas import (
    AddPartition,
    AppliedModification,
    RemovePartition,
    ScenarioIssue,
    SetDoorState,
)

OPEN_TAG = "M07 scenario: door open"
REMOVED_TAG = "M07 scenario: element removed"
WALL_CLASSES = ("IfcWall", "IfcWallStandardCase")
HOSTED_CLASSES = ("IfcDoor", "IfcWindow")

# closed box, outward normals for a right-handed local frame (same order as modules.scene.testing)
_BOX_FACES = np.array(
    [
        [0, 2, 1],
        [0, 3, 2],
        [4, 5, 6],
        [4, 6, 7],
        [0, 1, 5],
        [0, 5, 4],
        [2, 3, 7],
        [2, 7, 6],
        [1, 2, 6],
        [1, 6, 5],
        [3, 0, 4],
        [3, 4, 7],
    ]
)


@dataclass
class OpContext:
    gm: GeometryModel  # modified in place (a private copy)
    geometry_dir_in: Path  # parent geometry (meshes are read from here)
    meshes_dir_out: Path  # new meshes are written here
    baseline: dict[str, MeshRecord]  # original records (door closed = restore)
    seed: str  # parent geometry sha256 (deterministic ids)
    mapping: RadioMaterialMapping | None
    storeys: list[StoreyRecord]
    bim: dict | None  # M01 building.json or None
    lineage_added: set[str] = field(default_factory=set)
    _bim_index: dict | None = None

    def bim_element(self, gid: str) -> dict | None:
        if self.bim is None:
            return None
        if self._bim_index is None:
            self._bim_index = {
                e.get("global_id"): e for e in self.bim.get("elements", []) if isinstance(e, dict)
            }
        return self._bim_index.get(gid)

    def hosted_in(self, host_gid: str) -> list[str]:
        if self.bim is None:
            return []
        return [
            r.get("source_global_id")
            for r in self.bim.get("relationships", [])
            if r.get("kind") == "hosted_in" and r.get("target_global_id") == host_gid
        ]


def _issue(sev: str, code: str, msg: str, idx: int, gid: str | None = None) -> ScenarioIssue:
    return ScenarioIssue(severity=sev, code=code, message=msg, element_id=gid, op_index=idx)


def find_records(gm: GeometryModel, gid: str) -> list[int]:
    return [i for i, m in enumerate(gm.meshes) if m.global_id == gid]


def radio_scene_ids(gm: GeometryModel) -> set[str]:
    return {m.global_id for m in gm.meshes if m.include_in_radio_scene and m.global_id}


def _lookup(ctx: OpContext, gid: str, idx: int, issues: list[ScenarioIssue]) -> int | None:
    hits = find_records(ctx.gm, gid)
    if not hits:
        issues.append(
            _issue(
                "ERROR",
                "UNKNOWN_ELEMENT",
                f"no element with GlobalId {gid!r} in the scenario geometry",
                idx,
                gid,
            )
        )
        return None
    if len(hits) > 1:
        issues.append(
            _issue(
                "ERROR",
                "AMBIGUOUS_ELEMENT",
                f"GlobalId {gid!r} has {len(hits)} M02 records (duplicate GlobalId in the IFC)",
                idx,
                gid,
            )
        )
        return None
    return hits[0]


def _exclude(ctx: OpContext, i: int, tag: str) -> None:
    ctx.gm.meshes[i] = ctx.gm.meshes[i].model_copy(
        update={"include_in_radio_scene": False, "excluded_reason": tag}
    )


# ------------------------------------------------------------------------------------- doors
def set_door_state(op: SetDoorState, idx: int, ctx: OpContext) -> tuple[AppliedModification, list]:
    issues: list[ScenarioIssue] = []
    applied = AppliedModification(index=idx, modification=op)
    i = _lookup(ctx, op.door_id, idx, issues)
    if i is None:
        return applied, issues
    rec = ctx.gm.meshes[i]
    if rec.ifc_class != "IfcDoor":
        issues.append(
            _issue(
                "ERROR",
                "NOT_A_DOOR",
                f"{op.door_id} is {rec.ifc_class}, not IfcDoor",
                idx,
                op.door_id,
            )
        )
        return applied, issues
    opened_by_m07 = (not rec.include_in_radio_scene) and rec.excluded_reason == OPEN_TAG
    if op.state == "open":
        if opened_by_m07:
            issues.append(
                _issue(
                    "ERROR",
                    "DOOR_ALREADY_OPEN",
                    f"{op.door_id} is already open in the parent scenario",
                    idx,
                    op.door_id,
                )
            )
        elif not rec.include_in_radio_scene:
            issues.append(
                _issue(
                    "ERROR",
                    "DOOR_NOT_IN_RADIO_SCENE",
                    f"{op.door_id} has no radio "
                    f"geometry ({rec.excluded_reason or rec.status}); its state cannot change",
                    idx,
                    op.door_id,
                )
            )
        else:
            _exclude(ctx, i, OPEN_TAG)
            applied.removed_element_ids.append(op.door_id)
            applied.details = {
                "previous_state": "closed",
                "new_state": "open",
                "removed_from_radio_scene": "IfcDoor element (leaf and frame: one IFC mesh)",
            }
    else:
        if rec.include_in_radio_scene:
            issues.append(
                _issue(
                    "ERROR",
                    "DOOR_ALREADY_CLOSED",
                    f"{op.door_id} is already closed in the parent scenario",
                    idx,
                    op.door_id,
                )
            )
        elif not opened_by_m07:
            issues.append(
                _issue(
                    "ERROR",
                    "DOOR_NOT_IN_RADIO_SCENE",
                    f"{op.door_id} has no radio "
                    f"geometry ({rec.excluded_reason or rec.status}); it cannot be closed",
                    idx,
                    op.door_id,
                )
            )
        elif op.door_id not in ctx.baseline:
            issues.append(
                _issue(
                    "ERROR",
                    "BASELINE_RECORD_MISSING",
                    f"original record of {op.door_id} not found in the baseline",
                    idx,
                    op.door_id,
                )
            )
        else:
            ctx.gm.meshes[i] = ctx.baseline[op.door_id].model_copy(deep=True)
            applied.restored_element_ids.append(op.door_id)
            applied.details = {
                "previous_state": "open",
                "new_state": "closed",
                "restored": "original M02 record",
            }
    return applied, issues


# ------------------------------------------------------------------------------- remove wall
def remove_partition(
    op: RemovePartition, idx: int, ctx: OpContext
) -> tuple[AppliedModification, list]:
    issues: list[ScenarioIssue] = []
    applied = AppliedModification(index=idx, modification=op)
    gid = op.element_id
    i = _lookup(ctx, gid, idx, issues)
    if i is None:
        return applied, issues
    rec = ctx.gm.meshes[i]
    if rec.ifc_class not in WALL_CLASSES:
        issues.append(
            _issue(
                "ERROR",
                "NOT_A_WALL",
                f"{gid} is {rec.ifc_class}; only {WALL_CLASSES} can be removed as partitions",
                idx,
                gid,
            )
        )
        return applied, issues
    if not rec.include_in_radio_scene:
        issues.append(
            _issue(
                "ERROR",
                "ELEMENT_NOT_IN_RADIO_SCENE",
                f"{gid} is not in the radio scene "
                f"of the parent ({rec.excluded_reason or rec.status})",
                idx,
                gid,
            )
        )
        return applied, issues
    details: dict = {}
    if gid in ctx.lineage_added:
        details["created_by_m07"] = True
    else:
        el = ctx.bim_element(gid)
        pset = ((el or {}).get("properties") or {}).get("Pset_WallCommon") or {}
        if el is None:
            issues.append(
                _issue(
                    "WARNING",
                    "PARTITION_STATUS_UNKNOWN",
                    f"{gid} not found in M01 "
                    "building.json: external/load-bearing status cannot be checked",
                    idx,
                    gid,
                )
            )
        else:
            if pset.get("IsExternal") is True:
                issues.append(
                    _issue(
                        "ERROR",
                        "WALL_IS_EXTERNAL",
                        f"{gid} is an external wall (Pset_WallCommon.IsExternal) - not a partition",
                        idx,
                        gid,
                    )
                )
            if pset.get("LoadBearing") is True:
                if op.allow_load_bearing:
                    issues.append(
                        _issue(
                            "WARNING",
                            "WALL_LOAD_BEARING",
                            f"{gid} is load-bearing; removed on request (allow_load_bearing)",
                            idx,
                            gid,
                        )
                    )
                else:
                    issues.append(
                        _issue(
                            "ERROR",
                            "WALL_LOAD_BEARING",
                            f"{gid} is load-bearing "
                            "(Pset_WallCommon.LoadBearing); set allow_load_bearing to remove "
                            "it anyway",
                            idx,
                            gid,
                        )
                    )
            missing = [
                k for k in ("IsExternal", "LoadBearing") if not isinstance(pset.get(k), bool)
            ]
            if missing:
                issues.append(
                    _issue(
                        "WARNING",
                        "PARTITION_STATUS_UNKNOWN",
                        f"{gid}: Pset_WallCommon.{'/'.join(missing)} not available in the IFC",
                        idx,
                        gid,
                    )
                )
        details["pset_wall_common"] = {k: pset.get(k) for k in ("IsExternal", "LoadBearing")}
    hosted = []
    for h in ctx.hosted_in(gid):
        hits = find_records(ctx.gm, h)
        if len(hits) == 1 and ctx.gm.meshes[hits[0]].include_in_radio_scene:
            hosted.append((h, hits[0]))
    if hosted and not op.remove_hosted:
        issues.append(
            _issue(
                "ERROR",
                "WALL_HOSTS_ELEMENTS",
                f"{gid} hosts {len(hosted)} door(s)/"
                f"window(s) still in the scene ({[h for h, _ in hosted][:5]}); set "
                "remove_hosted to remove them with the wall",
                idx,
                gid,
            )
        )
    if any(x.severity == "ERROR" for x in issues):
        return applied, issues
    _exclude(ctx, i, REMOVED_TAG)
    applied.removed_element_ids.append(gid)
    for h, j in hosted:
        _exclude(ctx, j, REMOVED_TAG)
        applied.removed_element_ids.append(h)
    details["hosted_removed"] = [h for h, _ in hosted]
    applied.details = details
    return applied, issues


# ---------------------------------------------------------------------------------- add wall
def partition_box(p0, p1, thickness: float, z0: float, z1: float) -> tuple[np.ndarray, np.ndarray]:
    """Closed box around the centre line p0->p1 (xy), outward-facing triangles."""
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    u = (p1 - p0) / np.linalg.norm(p1 - p0)
    n = np.array([-u[1], u[0]])  # u x n = +z -> same handedness as the axis-aligned fixture box
    h = thickness / 2.0
    a, b = p0 - n * h, p1 - n * h  # "y-" side
    c, d = p1 + n * h, p0 + n * h  # "y+" side
    base = [a, b, c, d]
    v = np.array([[*q, z0] for q in base] + [[*q, z1] for q in base], dtype=float)
    return v, _BOX_FACES.copy()


def _resolve_storey(ctx: OpContext, ref: str) -> StoreyRecord | None:
    for s in ctx.storeys:
        if ref in (s.name, s.global_id):
            return s
    return None


def _included_bounds(ctx: OpContext) -> tuple[np.ndarray, np.ndarray] | None:
    lo = [m.bbox_min_m for m in ctx.gm.meshes if m.include_in_radio_scene and m.bbox_min_m]
    hi = [m.bbox_max_m for m in ctx.gm.meshes if m.include_in_radio_scene and m.bbox_max_m]
    if not lo:
        return None
    return np.min(np.array(lo), axis=0), np.max(np.array(hi), axis=0)


def _centerline(op: AddPartition, step: float = 0.1, trim: float = 0.15) -> np.ndarray:
    p0, p1 = np.asarray(op.start_xy), np.asarray(op.end_xy)
    L = float(np.linalg.norm(p1 - p0))
    ts = np.arange(trim, max(L - trim, trim) + 1e-9, step) / L if L > 2 * trim else np.array([0.5])
    return p0 + np.outer(ts, p1 - p0)


def add_partition(op: AddPartition, idx: int, ctx: OpContext) -> tuple[AppliedModification, list]:
    issues: list[ScenarioIssue] = []
    applied = AppliedModification(index=idx, modification=op)
    details: dict = {}
    # material
    entry = None
    if ctx.mapping is None:
        issues.append(
            _issue("ERROR", "NO_RADIO_MATERIALS", "radio material mapping not loaded", idx)
        )
    else:
        table = {_norm(k): v for k, v in ctx.mapping.by_material_class.items()}
        entry = table.get(_norm(op.material_class))
        if entry is None:
            issues.append(
                _issue(
                    "ERROR",
                    "UNKNOWN_MATERIAL_CLASS",
                    f"{op.material_class!r} is not a "
                    f"by_material_class key of the radio material mapping "
                    f"({sorted(ctx.mapping.by_material_class)[:12]}...)",
                    idx,
                )
            )
        elif abs(entry.thickness_m - op.thickness_m) > 0.005:
            issues.append(
                _issue(
                    "INFO",
                    "PARTITION_RADIO_THICKNESS",
                    f"the radio loss uses the "
                    f"{op.material_class} slab thickness {entry.thickness_m} m of the mapping "
                    f"(M04 wall_model), not the geometric thickness {op.thickness_m} m "
                    "(mesh and obstacle cells only)",
                    idx,
                )
            )
    # vertical extent
    base, top, top_from = op.base_z_m, None, None
    storey = None
    if op.storey is not None:
        storey = _resolve_storey(ctx, op.storey)
        if storey is None:
            issues.append(
                _issue(
                    "ERROR",
                    "UNKNOWN_STOREY",
                    f"storey {op.storey!r} not in M01 storeys {[s.name for s in ctx.storeys]}",
                    idx,
                )
            )
    if base is None and storey is not None:
        base = storey.elevation_m
    if base is None and op.storey is None:
        issues.append(_issue("ERROR", "PARTITION_Z_UNDEFINED", "give base_z_m or storey", idx))
    bounds = _included_bounds(ctx)
    if base is not None:
        if op.height_m is not None:
            top, top_from = base + op.height_m, "height_m"
        else:
            ceiling = storey_ceiling(ctx.storeys, base)
            if ceiling is None:
                issues.append(
                    _issue(
                        "ERROR",
                        "PARTITION_HEIGHT_UNDEFINED",
                        f"no storey above z={base} m: give height_m",
                        idx,
                    )
                )
            else:
                top, top_from = ceiling, "next storey elevation"
                slabs = _slab_undersides(ctx, op, base, ceiling)
                if slabs:
                    top, top_from = (
                        min(slabs.values()),
                        f"slab underside {min(slabs, key=slabs.get)}",
                    )
    if base is not None and top is not None:
        if top - base < 0.1:
            issues.append(_issue("ERROR", "PARTITION_TOO_LOW", f"height {top - base:.3f} m", idx))
        details.update(base_z_m=round(base, 6), top_z_m=round(top, 6), top_from=top_from)
    # position
    if bounds is None:
        issues.append(
            _issue("ERROR", "NO_BUILDING_GEOMETRY", "no radio element to locate the building", idx)
        )
    else:
        lo, hi = bounds
        for p in (op.start_xy, op.end_xy):
            if not (lo[0] - 1e-6 <= p[0] <= hi[0] + 1e-6 and lo[1] - 1e-6 <= p[1] <= hi[1] + 1e-6):
                issues.append(
                    _issue(
                        "ERROR",
                        "PARTITION_OUTSIDE_BUILDING",
                        f"end point {p} outside the "
                        f"building footprint x[{lo[0]:.2f},{hi[0]:.2f}] y[{lo[1]:.2f},"
                        f"{hi[1]:.2f}] (mesh frame)",
                        idx,
                    )
                )
        if base is not None and top is not None and (base < lo[2] - 1e-6 or top > hi[2] + 1e-6):
            issues.append(
                _issue(
                    "ERROR",
                    "PARTITION_OUTSIDE_BUILDING",
                    f"z [{base:.2f},{top:.2f}] outside [{lo[2]:.2f},{hi[2]:.2f}]",
                    idx,
                )
            )
    if any(x.severity == "ERROR" for x in issues):
        return applied, issues
    assert base is not None and top is not None
    issues += _overlap_checks(ctx, op, base, top, idx)

    canonical = json.dumps(op.model_dump(mode="json"), sort_keys=True)
    taken = {m.global_id for m in ctx.gm.meshes if m.global_id} | {m.key for m in ctx.gm.meshes}
    gid = deterministic_guid(f"{ctx.seed}|{idx}|{canonical}", taken)
    v, f = partition_box(op.start_xy, op.end_xy, op.thickness_m, base, top)
    mesh_file = f"meshes/{gid}.ply"
    ctx.meshes_dir_out.mkdir(parents=True, exist_ok=True)
    write_ply(ctx.meshes_dir_out / f"{gid}.ply", v, f)
    L = math.dist(op.start_xy, op.end_xy)
    rec = MeshRecord(
        key=gid,
        global_id=gid,
        ifc_class="IfcWall",
        category="wall",
        role="solid",
        status="ok",
        mesh_file=mesh_file,
        n_vertices=8,
        n_faces=12,
        bbox_min_m=tuple(float(x) for x in v.min(axis=0)),
        bbox_max_m=tuple(float(x) for x in v.max(axis=0)),
        area_m2=round(
            2 * (L * (top - base) + L * op.thickness_m + op.thickness_m * (top - base)), 6
        ),
        volume_m3=round(L * op.thickness_m * (top - base), 6),
        watertight=True,
        material=MaterialAssignment(
            ifc_material_names=[],
            em_material=op.material_class,
            status="user_override",
            rule="M07 add_partition",
            basis="ASSUMPTION: material chosen by the scenario author",
        ),
        include_in_radio_scene=True,
    )
    ctx.gm.meshes.append(rec)
    applied.added_element_ids.append(gid)
    details.update(
        global_id=gid,
        length_m=round(L, 6),
        name=op.name,
        mesh_file=mesh_file,
        radio_material=(
            None
            if entry is None
            else {
                "itu_type": entry.itu_type,
                "thickness_m": entry.thickness_m,
                "status": entry.status,
            }
        ),
    )
    applied.details = details
    return applied, issues


def _footprint_overlaps(op: AddPartition, lo, hi, pad: float) -> bool:
    pts = _centerline(op, step=0.05, trim=0.0)
    return bool(
        np.any(
            (pts[:, 0] > lo[0] - pad)
            & (pts[:, 0] < hi[0] + pad)
            & (pts[:, 1] > lo[1] - pad)
            & (pts[:, 1] < hi[1] + pad)
        )
    )


def _slab_undersides(
    ctx: OpContext, op: AddPartition, base: float, ceiling: float
) -> dict[str, float]:
    """Slabs above the partition footprint whose underside lies between base and the next storey."""
    out = {}
    for m in ctx.gm.meshes:
        if not (
            m.include_in_radio_scene and m.ifc_class == "IfcSlab" and m.bbox_min_m and m.bbox_max_m
        ):
            continue
        lo, hi = m.bbox_min_m, m.bbox_max_m
        if base + 0.5 < lo[2] <= ceiling + 1e-3 and _footprint_overlaps(op, lo, hi, 0.0):
            out[m.global_id or m.key] = float(lo[2])
    return out


def _overlap_checks(ctx: OpContext, op: AddPartition, base: float, top: float, idx: int) -> list:
    issues = []
    zmid = (base + top) / 2.0
    for m in ctx.gm.meshes:
        if not (m.include_in_radio_scene and m.ifc_class == "IfcDoor" and m.bbox_min_m):
            continue
        lo, hi = m.bbox_min_m, m.bbox_max_m
        if lo[2] < top and hi[2] > base and _footprint_overlaps(op, lo, hi, op.thickness_m / 2):
            issues.append(
                _issue(
                    "WARNING",
                    "PARTITION_BLOCKS_DOOR",
                    f"the partition crosses door {m.global_id}",
                    idx,
                    m.global_id,
                )
            )
    pts2 = _centerline(op)
    pts = np.column_stack([pts2, np.full(len(pts2), zmid)])
    hits, maybe = [], []
    for m in ctx.gm.meshes:
        if not (
            m.include_in_radio_scene
            and m.role == "solid"
            and m.mesh_file
            and m.bbox_min_m
            and m.ifc_class != "IfcDoor"
        ):
            continue
        lo, hi = np.asarray(m.bbox_min_m), np.asarray(m.bbox_max_m)
        sel = np.all((pts >= lo) & (pts <= hi), axis=1)
        if not sel.any():
            continue
        if not m.watertight:  # open mesh: inside/outside undefined -> bounding-box test only
            maybe.append(m.global_id)
            continue
        try:
            mesh = read_ply(ctx.geometry_dir_in / m.mesh_file)
        except Exception:  # noqa: BLE001 - unreadable mesh: cannot test, say so
            issues.append(
                _issue(
                    "INFO",
                    "OVERLAP_NOT_TESTED",
                    f"mesh of {m.global_id} unreadable",
                    idx,
                    m.global_id,
                )
            )
            continue
        if is_closed(mesh) and points_in_mesh(pts[sel], mesh.vertices, mesh.faces).any():
            hits.append(m.global_id)
    if hits:
        issues.append(
            _issue(
                "WARNING",
                "PARTITION_OVERLAPS_ELEMENT",
                f"the partition centre line runs "
                f"inside {len(hits)} existing solid(s) {hits[:5]} - overlapping solids are "
                "crossed twice by rays",
                idx,
                hits[0],
            )
        )
    if maybe:
        issues.append(
            _issue(
                "WARNING",
                "PARTITION_MAY_OVERLAP_ELEMENT",
                f"the partition centre line enters "
                f"the bounding box of {len(maybe)} non-watertight solid(s) {maybe[:5]} (exact test "
                "impossible on open meshes) - check the end points",
                idx,
                maybe[0],
            )
        )
    return issues


def apply_modifications(
    mods: list, ctx: OpContext
) -> tuple[list[AppliedModification], list[ScenarioIssue]]:
    applied, issues = [], []
    for k, op in enumerate(mods):
        fn = {
            "set_door_state": set_door_state,
            "add_partition": add_partition,
            "remove_partition": remove_partition,
        }[op.op]
        a, iss = fn(op, k, ctx)
        applied.append(a)
        issues += iss
        if isinstance(op, AddPartition):
            ctx.lineage_added.update(a.added_element_ids)
    return applied, issues
