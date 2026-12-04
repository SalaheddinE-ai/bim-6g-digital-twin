"""M04 - Radio Scene Builder.

Input : storage/geometry/<building_id>/ (M02) + configs/scene.yaml + configs/radio_materials.yaml
Output: storage/scenes/<building_id>/<scene_id>/
          scene.xml                  Mitsuba 3 XML, loadable by sionna.rt.load_scene(merge_shapes=False)
          scene_manifest.json        SceneManifest (object <-> GlobalId map, materials, TX, grid, hashes)
          scene_config.yaml          fully-resolved SceneConfig (rebuild input)
          radio_materials.snapshot.yaml
          validation_report.md

The builder never imports Sionna: it is pure Python + numpy and runs in CPU-only
CI. Loading the result in Sionna RT is done by modules.scene.sionna_loader.
"""

from __future__ import annotations

import hashlib
import json
import logging
import platform
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

import numpy as np
import yaml

from . import materials as mat
from . import p2040
from .geometry_loader import hash_geometry_inputs, load_geometry, read_coordinate_system
from .ply_io import PlyError, contains_point, is_closed, read_ply, validate_mesh
from .receiver_grid import build_grid
from .schemas import (
    Issue,
    RadioMaterialEntry,
    RadioMaterialRecord,
    SceneConfig,
    SceneElement,
    SceneManifest,
    SceneObjectRecord,
)
from .storeys import load_element_names, load_storeys, resolve_floor, storey_ceiling
from .xml_writer import SHAPE_PREFIX, object_name_for, relpath_posix, write_scene_xml

log = logging.getLogger(__name__)

NEVER_IN_RADIO_SCENE = {"IfcSpace", "IfcOpeningElement", "IfcSite", "IfcBuilding", "IfcBuildingStorey", "IfcZone"}
MAX_PLAUSIBLE_EXTENT_M = 2000.0  # anything larger is almost certainly mm/feet units


@dataclass
class BuildResult:
    manifest: SceneManifest
    scene_dir: Path

    @property
    def ok(self) -> bool:
        return self.manifest.status == "VALID"


def _copy_mesh(src: str | Path, scene_dir: Path, object_name: str) -> str:
    """Copy an M02 PLY into the scene as meshes/<object_name>.ply and return its relative path.

    Mitsuba substitutes `$name` parameters in every XML attribute value, and IFC GlobalIds
    contain '$' -> M02 file names cannot be referenced from scene.xml (Sionna load error
    "undefined parameter: $..."). object_name never contains '$'. The copy also makes the
    scene self-contained (immune to later M02 rebuilds); content is byte-identical, so the
    geometry hash is unchanged.
    """
    dst = scene_dir / "meshes" / f"{object_name}.ply"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    return f"meshes/{object_name}.ply"


def _material_record(mid: str, e: RadioMaterialEntry, config: SceneConfig, resolved: list[str],
                     n: int) -> RadioMaterialRecord:
    """Apply the wall model: per-face thickness written to scene.xml + its documented accuracy."""
    f = config.simulation.frequency_hz
    nominal = e.thickness_m
    how = None
    if config.wall_model == "full":
        face = nominal
    elif config.wall_model == "half":
        face = nominal / 2
    else:
        face, how = p2040.calibrated_thickness(e.itu_type, nominal, f)
    target = p2040.slab_loss_db(e.itu_type, nominal, f)
    two = p2040.two_face_loss_db(e.itu_type, face, f)
    finite = np.isfinite(target) and target <= p2040.OPAQUE_DB
    return RadioMaterialRecord(
        material_id=mid, itu_type=e.itu_type, thickness_m=round(face, 9), nominal_thickness_m=nominal,
        wall_model=config.wall_model, calibration=how,
        target_loss_db=round(target, 4) if finite else None,
        two_face_loss_db=round(two, 4) if np.isfinite(two) and two <= 2 * p2040.OPAQUE_DB else None,
        oblique_error_db=p2040.oblique_errors_db(e.itu_type, nominal, face, f) if finite else {},
        status=e.status, source=e.source, resolved_from=resolved, n_objects=n)


def load_config(path: str | Path) -> SceneConfig:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return SceneConfig.model_validate(data)


def _versions() -> dict[str, str]:
    out = {"python": platform.python_version()}
    for pkg in ("numpy", "pydantic", "PyYAML", "sionna-rt", "mitsuba", "drjit", "ifcopenshell"):
        try:
            out[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            out[pkg] = "not installed"
    return out


def _config_hash(cfg: SceneConfig, mapping_text: str) -> str:
    payload = json.dumps(cfg.model_dump(mode="json"), sort_keys=True) + "\n" + mapping_text
    return hashlib.sha256(payload.encode()).hexdigest()


class SceneBuilder:
    def __init__(self, storage_root: str | Path = "storage", project_root: str | Path = "."):
        self.storage_root = Path(storage_root)
        self.project_root = Path(project_root)

    # ------------------------------------------------------------------ #
    def build(
        self, building_id: str, config: SceneConfig, geometry_dir: str | Path | None = None
    ) -> BuildResult:
        """`geometry_dir`: None = M02 output of the building; M07 passes a scenario geometry copy."""
        issues: list[Issue] = []

        mapping_path = Path(config.radio_materials_file)
        if not mapping_path.is_absolute():
            mapping_path = self.project_root / mapping_path
        mapping = mat.load_mapping(mapping_path)
        mapping_text = mapping_path.read_text(encoding="utf-8")

        elements, geo_issues, gdir = load_geometry(self.storage_root, building_id, geometry_dir)
        issues += geo_issues
        names = load_element_names(self.storage_root, building_id)  # M02 has no names: join M01
        elements = [e.model_copy(update={"name": names[e.global_id]})
                    if e.name is None and e.global_id in names else e for e in elements]

        selected = self._select(elements, config, issues)
        meshes = self._load_meshes(selected, config, issues)
        if not meshes:
            issues.append(Issue(severity="ERROR", code="SCENE_EMPTY", message="no valid element meshes selected"))

        # Bounding box of the radio scene
        if meshes:
            bmin = np.min([m[1] for m in meshes.values()], axis=0)
            bmax = np.max([m[2] for m in meshes.values()], axis=0)
        else:
            bmin = bmax = np.zeros(3)
        extent = float(np.max(bmax - bmin))
        if extent > MAX_PLAUSIBLE_EXTENT_M:
            issues.append(Issue(severity="ERROR", code="UNITS_SUSPECT",
                                message=f"scene extent {extent:.0f} > {MAX_PLAUSIBLE_EXTENT_M:.0f} m - geometry probably not in metres"))
        elif meshes and extent < 0.5:
            issues.append(Issue(severity="WARNING", code="SCENE_TINY", message=f"scene extent only {extent:.3f} m"))

        # Materials
        entries: dict[str, RadioMaterialEntry] = {}
        resolved_from: dict[str, set[str]] = {}
        counts: dict[str, int] = {}
        per_element_mat: dict[str, str] = {}
        per_element_how: dict[str, str] = {}
        for gid, (el, _, _, _) in meshes.items():
            entry, how = mat.resolve(el, mapping)
            mid = mat.material_id(entry)
            entries.setdefault(mid, entry)
            resolved_from.setdefault(mid, set()).add(how)
            counts[mid] = counts.get(mid, 0) + 1
            per_element_mat[gid] = mid
            per_element_how[gid] = how
            if how == "default":
                issues.append(Issue(severity="INFO", code="MATERIAL_DEFAULT",
                                    message=f"{el.ifc_type} (material_class={el.material_class!r}) -> default", global_id=gid))
        unmapped: dict[str, int] = {}
        for gid, (el, _, _, _) in meshes.items():
            if el.material_class and not resolved_from_el(per_element_how[gid]):
                unmapped[el.material_class] = unmapped.get(el.material_class, 0) + 1
        for cls, n in sorted(unmapped.items()):
            issues.append(Issue(severity="WARNING", code="MATERIAL_CLASS_UNMAPPED",
                                message=f"{n} objects have M02 material class {cls!r} with no entry in "
                                f"by_material_class; IFC-type fallback used instead"))
        issues += mat.check_frequency(entries, config.simulation.frequency_hz)
        n_assumed = sum(counts[m] for m, e in entries.items() if e.status == "assumption")
        if n_assumed:
            issues.append(Issue(severity="WARNING", code="MATERIAL_ASSUMPTION",
                                message=f"{n_assumed}/{len(meshes)} objects use radio materials marked 'assumption'"))

        # Coordinate frame + storeys (M01) -> receiver floor
        cs = read_coordinate_system(gdir)
        offset = tuple(float(v) for v in (cs.get("origin_offset_m") or (0.0, 0.0, 0.0)))
        if any(abs(v) > 0 for v in offset):
            issues.append(Issue(severity="INFO", code="ORIGIN_OFFSET",
                                message=f"M02 recentred the geometry: world = mesh + {offset}; "
                                "transmitter/grid coordinates are in the mesh frame"))
        storeys, st_issues = load_storeys(self.storage_root, building_id, offset)  # type: ignore[arg-type]
        issues += st_issues
        floor_z, floor_src, fl_issues = resolve_floor(
            config.receiver_grid, storeys, config.transmitters, float(bmin[2]))
        issues += fl_issues
        ceiling = storey_ceiling(storeys, floor_z) if floor_src.startswith("storey") else None

        # Transmitters
        taken = {object_name_for(g) for g in meshes} | {mat.material_id(e).removeprefix("mat-")
                                                       for e in entries.values()}
        for tx in config.transmitters:
            if tx.id in taken:  # Sionna: devices, objects and materials share one name space
                issues.append(Issue(severity="ERROR", code="TX_NAME_COLLISION",
                                    message=f"transmitter id {tx.id!r} equals a scene object/material name"))
        for tx in config.transmitters:
            p = np.asarray(tx.position)
            for gid, (el, lo, hi, mesh) in meshes.items():
                if np.all(p >= lo) and np.all(p <= hi) and is_closed(mesh) and contains_point(mesh, p):
                    issues.append(Issue(severity="ERROR", code="TX_INSIDE_ELEMENT",
                                        message=f"{tx.id} at {tx.position} lies inside solid {el.ifc_type} "
                                        f"{el.name or ''}", global_id=gid))
            if floor_src != "config" and (p[2] < floor_z or (ceiling is not None and p[2] > ceiling)):
                issues.append(Issue(severity="WARNING", code="TX_NOT_ON_GRID_STOREY",
                                    message=f"{tx.id} z={p[2]} m is not between the receiver floor "
                                    f"{floor_z:.2f} m and the next storey {ceiling} m"))
        for tx in config.transmitters:
            p = np.asarray(tx.position)
            if meshes and (np.any(p < bmin - 1e-6) or np.any(p > bmax + 1e-6)):
                issues.append(Issue(severity="WARNING", code="TX_OUTSIDE_BBOX",
                                    message=f"{tx.id} at {tx.position} outside scene bbox "
                                    f"{tuple(np.round(bmin, 2))}-{tuple(np.round(bmax, 2))}"))
            # Non-closed meshes cannot be tested exactly: fall back to the thin-element bbox heuristic
            inside = [gid for gid, (_, lo, hi, mesh) in meshes.items()
                      if np.all(p > lo + 1e-3) and np.all(p < hi - 1e-3) and np.min(hi - lo) < 1.0
                      and not is_closed(mesh)]
            if inside:
                issues.append(Issue(severity="WARNING", code="TX_INSIDE_ELEMENT_BBOX",
                                    message=f"{tx.id} lies inside the bbox of thin non-watertight element(s) "
                                    f"{inside[:3]} (exact test impossible)"))

        grid, grid_issues = build_grid(config.receiver_grid, bmin, bmax, floor_z, floor_src)
        issues += grid_issues
        # Receiver plane must not run through a slab (e.g. floor taken from footing bottoms)
        gx0, gy0 = grid.center[0] - grid.size[0] / 2, grid.center[1] - grid.size[1] / 2
        gx1, gy1 = gx0 + grid.size[0], gy0 + grid.size[1]
        cutting = [gid for gid, (el, lo, hi, _) in meshes.items()
                   if el.ifc_type == "IfcSlab" and lo[2] + 1e-3 < grid.z_m < hi[2] - 1e-3
                   and lo[0] < gx1 and hi[0] > gx0 and lo[1] < gy1 and hi[1] > gy0]
        if cutting:
            issues.append(Issue(severity="WARNING", code="GRID_INSIDE_SLAB",
                                message=f"receiver plane z={grid.z_m} m passes through {len(cutting)} slab(s)",
                                global_id=cutting[0]))

        # Identity + output dir
        geo_hash = hash_geometry_inputs([m[0] for m in meshes.values()], gdir) if meshes else "none"
        cfg_hash = _config_hash(config, mapping_text)
        scene_id = "scn_" + hashlib.sha256(f"{geo_hash}:{cfg_hash}".encode()).hexdigest()[:12]
        scene_dir = self.storage_root / "scenes" / building_id / scene_id
        if scene_dir.exists():
            shutil.rmtree(scene_dir)  # deterministic id => same inputs, safe to regenerate
        scene_dir.mkdir(parents=True)

        objects: list[SceneObjectRecord] = []
        names_seen: set[str] = set()
        for gid, (el, lo, hi, mesh) in sorted(meshes.items()):
            oname = object_name_for(gid)
            if oname in names_seen:  # cannot happen with valid GlobalIds; guard anyway
                issues.append(Issue(severity="ERROR", code="OBJECT_NAME_COLLISION", message=oname, global_id=gid))
                continue
            names_seen.add(oname)
            objects.append(SceneObjectRecord(
                object_name=oname, shape_id=SHAPE_PREFIX + oname, global_id=gid,
                ifc_type=el.ifc_type, name=el.name, material_class=el.material_class,
                radio_material_id=per_element_mat[gid],
                material_resolved_from=per_element_how[gid], material_status=el.material_status,
                ply_relpath=_copy_mesh(el.ply_path, scene_dir, oname),
                n_vertices=mesh.n_vertices, n_triangles=mesh.n_triangles,
                bbox_min=tuple(float(v) for v in lo), bbox_max=tuple(float(v) for v in hi),
            ))
        material_records = [
            _material_record(mid, e, config, sorted(resolved_from[mid]), counts[mid])
            for mid, e in sorted(entries.items())
        ]
        write_scene_xml(scene_dir / "scene.xml", objects, material_records)

        status = "INVALID" if any(i.severity == "ERROR" for i in issues) else "VALID"
        manifest = SceneManifest(
            scene_id=scene_id, building_id=building_id, scenario_id=config.scenario_id,
            created_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            frequency_hz=config.simulation.frequency_hz, scene_xml="scene.xml",
            geometry_dir=relpath_posix(gdir, scene_dir), origin_offset_m=offset, storeys=storeys,
            geometry_input_sha256=geo_hash,
            config_sha256=cfg_hash,
            bbox_min=tuple(float(v) for v in bmin), bbox_max=tuple(float(v) for v in bmax),
            objects=objects, radio_materials=material_records,
            transmitters=list(config.transmitters), tx_array=config.tx_array, rx_array=config.rx_array,
            receiver_grid=grid, ray_tracing=config.ray_tracing, issues=issues,
            software=_versions(), status=status,
        )
        (scene_dir / "scene_manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
        (scene_dir / "scene_config.yaml").write_text(
            yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
        (scene_dir / "radio_materials.snapshot.yaml").write_text(mapping_text, encoding="utf-8")
        (scene_dir / "validation_report.md").write_text(render_report(manifest), encoding="utf-8")
        log.info("scene %s built: %d objects, status %s", scene_id, len(objects), status)
        return BuildResult(manifest=manifest, scene_dir=scene_dir)

    # ------------------------------------------------------------------ #
    @staticmethod
    def _select(elements: list[SceneElement], cfg: SceneConfig, issues: list[Issue]) -> list[SceneElement]:
        include = set(cfg.geometry.include_ifc_types)
        exclude = set(cfg.geometry.exclude_global_ids)
        out, skipped, unknown = [], {}, 0
        for el in elements:
            if el.global_id in exclude:
                skipped["excluded_by_id"] = skipped.get("excluded_by_id", 0) + 1
                continue
            if el.ifc_type in NEVER_IN_RADIO_SCENE:
                skipped[el.ifc_type] = skipped.get(el.ifc_type, 0) + 1
                continue
            if el.ifc_type == "Unknown":
                unknown += 1
                out.append(el)
                continue
            if el.ifc_type not in include:
                skipped[el.ifc_type] = skipped.get(el.ifc_type, 0) + 1
                continue
            out.append(el)
        for k, n in sorted(skipped.items()):
            issues.append(Issue(severity="INFO", code="ELEMENT_NOT_SELECTED", message=f"{n} x {k}"))
        if unknown:
            issues.append(Issue(severity="WARNING", code="ELEMENT_TYPE_UNKNOWN",
                                message=f"{unknown} meshes without IFC type kept in scene - check M02 geometry.json"))
        return out

    @staticmethod
    def _load_meshes(selected: list[SceneElement], cfg: SceneConfig, issues: list[Issue]):
        meshes = {}
        zr = cfg.geometry.z_range_m
        n_zcut = 0
        for el in selected:
            try:
                mesh = read_ply(el.ply_path)
            except PlyError as exc:
                issues.append(Issue(severity="WARNING", code="MESH_UNREADABLE", message=str(exc), global_id=el.global_id))
                continue
            problems = validate_mesh(mesh)
            fatal = [p for p in problems if p[0] != "MESH_SOME_DEGENERATE"]
            for code, msg in problems:
                issues.append(Issue(severity="WARNING" if fatal else "INFO", code=code, message=msg, global_id=el.global_id))
            if fatal:
                continue
            lo, hi = mesh.bbox()
            if zr is not None and (hi[2] < zr[0] or lo[2] > zr[1]):
                n_zcut += 1
                continue
            meshes[el.global_id] = (el, lo, hi, mesh)
        if n_zcut:
            issues.append(Issue(severity="INFO", code="ELEMENT_OUTSIDE_Z_RANGE", message=f"{n_zcut} elements outside z_range_m {zr}"))
        return meshes


def resolved_from_el(how: str) -> bool:
    """True if the radio material came from the element's own (M02) material class."""
    return how.startswith("material_class:")


# ---------------------------------------------------------------------- #
def render_report(m: SceneManifest) -> str:
    by_sev = {s: [i for i in m.issues if i.severity == s] for s in ("ERROR", "WARNING", "INFO")}
    by_type: dict[str, int] = {}
    for o in m.objects:
        by_type[o.ifc_type] = by_type.get(o.ifc_type, 0) + 1
    g = m.receiver_grid
    lines = [
        f"# M04 scene validation report - {m.scene_id}",
        "",
        f"- **Status:** {m.status}",
        f"- Building: `{m.building_id}` | Scenario: `{m.scenario_id}` | Created (UTC): {m.created_utc}",
        f"- Frequency: {m.frequency_hz/1e9:g} GHz",
        f"- Objects: {len(m.objects)} | Triangles: {sum(o.n_triangles for o in m.objects):,}",
        f"- BBox (m): min {tuple(round(v, 2) for v in m.bbox_min)} max {tuple(round(v, 2) for v in m.bbox_max)}",
        f"- Receiver grid: {g.n_cells_x} x {g.n_cells_y} cells of {g.cell_size[0]} m at z = {g.z_m} m "
        f"(center {g.center}, size {g.size})",
        f"- Receiver floor: z = {g.floor_z_m} m from `{g.floor_source}` | storeys: "
        + (", ".join(f"{s.name} @ {s.elevation_m:g} m" for s in m.storeys) or "none"),
        f"- Geometry SHA-256: `{m.geometry_input_sha256[:16]}...` | Config SHA-256: `{m.config_sha256[:16]}...`",
        "",
        "## Objects by IFC type",
        "",
        "| IFC type | count |",
        "|---|---:|",
        *[f"| {t} | {n} |" for t, n in sorted(by_type.items())],
        "",
        "## Radio materials (ITU-R P.2040 via Sionna RT)",
        "",
        f"Wall model: `{m.radio_materials[0].wall_model if m.radio_materials else '-'}` "
        "(BIM solids have two faces; Sionna applies the slab model at each face).",
        "",
        "| id | ITU type | nominal d (m) | per-face d in XML (m) | P.2040 slab loss (dB) | two-face loss (dB) "
        "| error at 0/30/45/60 deg (dB) | status | objects | resolved from |",
        "|---|---|---:|---:|---:|---:|---|---|---:|---|",
        *[f"| {r.material_id} | {r.itu_type} | {r.nominal_thickness_m} | {r.thickness_m:.4g} | "
          f"{r.target_loss_db} | {r.two_face_loss_db} | "
          f"{' / '.join(str(v) for v in r.oblique_error_db.values()) or r.calibration} | {r.status} | "
          f"{r.n_objects} | {', '.join(r.resolved_from)} |"
          for r in m.radio_materials],
        "",
        "## Transmitters",
        "",
        *[f"- {t.id}: position {t.position}, {t.power_dbm} dBm, orientation {t.orientation}" for t in m.transmitters],
        "",
        f"## Issues ({len(by_sev['ERROR'])} errors, {len(by_sev['WARNING'])} warnings, {len(by_sev['INFO'])} info)",
        "",
    ]
    for sev in ("ERROR", "WARNING", "INFO"):
        items = by_sev[sev]
        if not items:
            continue
        lines.append(f"### {sev}")
        lines.append("")
        agg: dict[str, list[Issue]] = {}
        for i in items:
            agg.setdefault(i.code, []).append(i)
        for code, lst in sorted(agg.items()):
            lines.append(f"- **{code}** x{len(lst)}: {lst[0].message}"
                         + (f" (e.g. `{lst[0].global_id}`)" if lst[0].global_id else ""))
        lines.append("")
    lines += ["## Software", "", *[f"- {k}: {v}" for k, v in m.software.items()], ""]
    return "\n".join(lines)
