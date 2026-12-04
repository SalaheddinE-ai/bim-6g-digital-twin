"""Load the M02 geometry export: storage/geometry/<building_id>/{geometry.json, meshes/*.ply}.

The loader is deliberately tolerant about the exact key names used in
geometry.json (M02 may evolve) but strict about the result: every returned
SceneElement has a GlobalId and an existing PLY file. Anything that cannot be
resolved is reported as an Issue instead of being silently dropped.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .schemas import Issue, SceneElement

_GID_KEYS = ("global_id", "GlobalId", "globalId", "guid", "id")
_TYPE_KEYS = ("ifc_type", "IfcType", "entity", "type", "ifc_class", "element_type")
_NAME_KEYS = ("name", "Name")
_MATERIAL_KEYS = ("material_class", "material", "material_key", "materialClass")
_MESH_KEYS = ("mesh_path", "mesh", "ply", "ply_path", "mesh_file", "file", "path")
_LIST_KEYS = ("elements", "meshes", "objects", "items")


class GeometryNotFound(FileNotFoundError):
    pass


def geometry_dir(storage_root: str | Path, building_id: str) -> Path:
    return Path(storage_root) / "geometry" / building_id


def _first(d: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


def normalize_ifc_type(v: Any) -> str:
    """'wall' / 'curtain_wall' / 'IFCWALL' / 'IfcWall' -> 'IfcWall' style names."""
    if not isinstance(v, str) or not v.strip():
        return "Unknown"
    s = v.strip()
    if s.startswith("Ifc") and not s.isupper():
        return s
    if s.upper().startswith("IFC"):
        s = s[3:]
        known = {
            "WALLSTANDARDCASE": "WallStandardCase", "CURTAINWALL": "CurtainWall",
            "BUILDINGELEMENTPROXY": "BuildingElementProxy", "OPENINGELEMENT": "OpeningElement",
        }
        return "Ifc" + known.get(s.upper(), s.capitalize())
    return "Ifc" + "".join(p.capitalize() for p in s.replace("-", "_").split("_") if p)


def _material_value(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        # M02 MeshRecord.material = MaterialAssignment {"em_material": "plasterboard", "status": ...}.
        # em_material is the radio class; ifc_material_names are NOT radio classes.
        if "em_material" in v:
            return v["em_material"] if isinstance(v["em_material"], str) else None
        for k in ("class", "material_class", "key", "name"):
            if isinstance(v.get(k), str):
                return v[k]
    if isinstance(v, list) and v:
        return _material_value(v[0])
    return None


def _material_status(v: Any) -> str | None:
    return v.get("status") if isinstance(v, dict) and isinstance(v.get("status"), str) else None


def read_coordinate_system(gdir: Path) -> dict[str, Any]:
    """M02 geometry.json `coordinate_system` (empty dict if absent/unreadable)."""
    try:
        doc = json.loads((Path(gdir) / "geometry.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    cs = doc.get("coordinate_system") if isinstance(doc, dict) else None
    return cs if isinstance(cs, dict) else {}


def _mesh_value(v: Any) -> str | None:
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        for k in _MESH_KEYS:
            if isinstance(v.get(k), str):
                return v[k]
    return None


def _iter_records(doc: Any) -> list[dict[str, Any]]:
    if isinstance(doc, list):
        return [r for r in doc if isinstance(r, dict)]
    if isinstance(doc, dict):
        for k in _LIST_KEYS:
            v = doc.get(k)
            if isinstance(v, list):
                return [r for r in v if isinstance(r, dict)]
            if isinstance(v, dict):  # {global_id: {...}}
                out = []
                for gid, rec in v.items():
                    if isinstance(rec, dict):
                        out.append({"global_id": gid, **rec})
                return out
    return []


def _resolve_mesh(gdir: Path, rel: str | None, gid: str) -> Path | None:
    candidates: list[Path] = []
    if rel:
        p = Path(rel)
        candidates += [p] if p.is_absolute() else [gdir / p, gdir / "meshes" / p.name]
    candidates.append(gdir / "meshes" / f"{gid}.ply")
    for c in candidates:
        if c.is_file():
            return c.resolve()
    return None


def load_geometry(
    storage_root: str | Path, building_id: str, gdir: str | Path | None = None
) -> tuple[list[SceneElement], list[Issue], Path]:
    """Return (elements, issues, geometry_dir).

    `gdir` overrides the M02 directory (M07 scenario geometry: same layout, modified copy)."""
    gdir = Path(gdir) if gdir is not None else geometry_dir(storage_root, building_id)
    if not gdir.is_dir():
        raise GeometryNotFound(
            f"no M02 geometry for {building_id} at {gdir} - run scripts/build_geometry.py first"
        )
    issues: list[Issue] = []
    elements: list[SceneElement] = []
    seen: set[str] = set()
    gjson = gdir / "geometry.json"

    records: list[dict[str, Any]] = []
    if gjson.is_file():
        try:
            records = _iter_records(json.loads(gjson.read_text(encoding="utf-8")))
        except json.JSONDecodeError as exc:
            issues.append(Issue(severity="ERROR", code="GEOMETRY_JSON_INVALID", message=str(exc)))
        if gjson.is_file() and not records and not issues:
            issues.append(
                Issue(
                    severity="WARNING",
                    code="GEOMETRY_JSON_NO_ELEMENTS",
                    message="geometry.json has no recognisable element list; falling back to meshes/*.ply",
                )
            )
    else:
        issues.append(
            Issue(severity="WARNING", code="GEOMETRY_JSON_MISSING", message="falling back to meshes/*.ply")
        )

    excluded_by_m02: dict[str, int] = {}
    for rec in records:
        gid = _first(rec, _GID_KEYS)
        if not isinstance(gid, str):
            issues.append(Issue(severity="WARNING", code="ELEMENT_NO_GLOBAL_ID", message=f"record skipped: {list(rec)[:6]}"))
            continue
        if gid in seen:
            issues.append(Issue(severity="WARNING", code="ELEMENT_DUPLICATE", message="duplicate record ignored", global_id=gid))
            continue
        if rec.get("include_in_radio_scene") is False or rec.get("role") == "volume":
            # M02 decided this element is not a radio obstacle (IfcSpace volume, failed mesh, ...)
            seen.add(gid)
            if isinstance(mf := _mesh_value(_first(rec, _MESH_KEYS)), str):
                seen.add(Path(mf).stem)  # its PLY (e.g. a space volume) is not an orphan
            excluded_by_m02[rec.get("excluded_reason") or rec.get("status") or "excluded"] = (
                excluded_by_m02.get(rec.get("excluded_reason") or rec.get("status") or "excluded", 0) + 1
            )
            continue
        mesh_rel = _mesh_value(_first(rec, _MESH_KEYS))
        ply = _resolve_mesh(gdir, mesh_rel, gid)
        if ply is None:
            # Elements without geometry (e.g. spaces, failed tessellation) are expected in M02 output
            issues.append(Issue(severity="INFO", code="ELEMENT_NO_MESH", message=f"no PLY ({mesh_rel})", global_id=gid))
            continue
        seen.add(gid)
        elements.append(
            SceneElement(
                global_id=gid,
                ifc_type=normalize_ifc_type(_first(rec, _TYPE_KEYS)),
                name=(str(n) if (n := _first(rec, _NAME_KEYS)) is not None else None),
                material_class=_material_value(_first(rec, _MATERIAL_KEYS)),
                material_status=_material_status(_first(rec, _MATERIAL_KEYS)),
                ply_path=str(ply),
            )
        )
    for reason, n in sorted(excluded_by_m02.items()):
        issues.append(Issue(severity="INFO", code="ELEMENT_EXCLUDED_BY_M02", message=f"{n} x {reason}"))

    # Orphan PLY files (or no geometry.json at all): include with unknown type
    mdir = gdir / "meshes"
    if mdir.is_dir():
        known = {Path(e.ply_path).name for e in elements}
        for ply in sorted(mdir.glob("*.ply")):
            if ply.name in known or ply.stem in seen:
                continue
            seen.add(ply.stem)
            elements.append(SceneElement(global_id=ply.stem, ply_path=str(ply.resolve())))
            if records:
                issues.append(Issue(severity="WARNING", code="MESH_ORPHAN", message=f"{ply.name} not referenced in geometry.json", global_id=ply.stem))

    if not elements:
        issues.append(Issue(severity="ERROR", code="GEOMETRY_EMPTY", message="no usable meshes found"))
    elements.sort(key=lambda e: e.global_id)
    return elements, issues, gdir


def hash_geometry_inputs(elements: list[SceneElement], gdir: Path) -> str:
    """SHA-256 over geometry.json + every selected PLY (content), order-independent."""
    h = hashlib.sha256()
    gjson = gdir / "geometry.json"
    if gjson.is_file():
        h.update(gjson.read_bytes())
    for e in sorted(elements, key=lambda x: x.global_id):
        h.update(e.global_id.encode())
        h.update(hashlib.sha256(Path(e.ply_path).read_bytes()).digest())
    return h.hexdigest()
