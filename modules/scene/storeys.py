"""Storey elevations (from M01) and receiver-plane floor resolution.

The receiver plane must sit `height_m` above an actual floor. Taking the lowest
point of the geometry is wrong for real buildings: footings, pits or slab
undersides sit below the finished floor (BuildingBIMModel: lowest point
-1.22 m, entry level at 0.0 m -> receivers ended up inside the ground slab).

Resolution order (recorded in ReceiverGridRecord.floor_source):
  1. receiver_grid.floor_z_m           -> "config"
  2. receiver_grid.storey (name / id)  -> "storey:<name>"
  3. storey containing the first TX    -> "storey_of_tx:<name>"
  4. lowest geometry point             -> "geometry_min" (WARNING)
"""

from __future__ import annotations

import json
from pathlib import Path

from .schemas import Issue, ReceiverGridSettings, StoreyRecord, TransmitterSettings

_TOL_M = 0.05  # a TX standing exactly on a storey line belongs to that storey


def load_storeys(
    storage_root: str | Path,
    building_id: str,
    origin_offset_m: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> tuple[list[StoreyRecord], list[Issue]]:
    """Read IfcBuildingStorey records from storage/bim/<id>/building.json (M01).

    Elevation = z of the storey placement (world, metres) if present, else
    spatial.storey_elevation_m, else attributes.Elevation x length_unit_scale_m;
    converted to the M02 mesh frame by subtracting origin_offset_m[2].
    """
    path = Path(storage_root) / "bim" / building_id / "building.json"
    if not path.is_file():
        return [], [
            Issue(
                severity="INFO",
                code="STOREYS_UNAVAILABLE",
                message=f"{path} not found - storey-based floor detection disabled",
            )
        ]
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [], [
            Issue(severity="WARNING", code="STOREYS_UNREADABLE", message=f"{path.name}: {exc}")
        ]
    scale = doc.get("length_unit_scale_m") or 1.0
    out: list[StoreyRecord] = []
    for e in doc.get("elements", []):
        if not isinstance(e, dict) or e.get("ifc_class") != "IfcBuildingStorey":
            continue
        z = None
        origin = (e.get("placement") or {}).get("origin_m")
        if isinstance(origin, list) and len(origin) == 3:
            z = float(origin[2])
        elif (e.get("spatial") or {}).get("storey_elevation_m") is not None:
            z = float(e["spatial"]["storey_elevation_m"])
        elif (e.get("attributes") or {}).get("Elevation") is not None:
            z = float(e["attributes"]["Elevation"]) * float(scale)
        if z is None:
            continue
        out.append(
            StoreyRecord(
                global_id=e.get("global_id"),
                name=e.get("name"),
                elevation_m=round(z - float(origin_offset_m[2]), 6),
            )
        )
    out.sort(key=lambda s: s.elevation_m)
    issues = (
        []
        if out
        else [
            Issue(
                severity="INFO",
                code="STOREYS_UNAVAILABLE",
                message="building.json contains no storey with an elevation",
            )
        ]
    )
    return out, issues


def resolve_floor(
    settings: ReceiverGridSettings,
    storeys: list[StoreyRecord],
    transmitters: tuple[TransmitterSettings, ...],
    geometry_min_z: float,
) -> tuple[float, str, list[Issue]]:
    """Return (floor_z_m, floor_source, issues)."""
    if settings.floor_z_m is not None:
        return float(settings.floor_z_m), "config", []
    if settings.storey is not None:
        for s in storeys:
            if settings.storey in (s.name, s.global_id):
                return s.elevation_m, f"storey:{s.name}", []
        names = [s.name for s in storeys] or ["<none: building.json missing>"]
        return (
            geometry_min_z,
            "geometry_min",
            [
                Issue(
                    severity="ERROR",
                    code="STOREY_NOT_FOUND",
                    message=f"receiver_grid.storey={settings.storey!r} not found; "
                    f"available: {names}",
                )
            ],
        )
    if storeys and transmitters:
        tz = transmitters[0].position[2]
        below = [s for s in storeys if s.elevation_m <= tz + _TOL_M]
        s = below[-1] if below else storeys[0]
        return s.elevation_m, f"storey_of_tx:{s.name}", []
    return (
        geometry_min_z,
        "geometry_min",
        [
            Issue(
                severity="WARNING",
                code="FLOOR_FROM_GEOMETRY_MIN",
                message=f"no storey data: floor taken as lowest geometry point "
                f"z={geometry_min_z:.3f} m - "
                "footings/slab undersides make this too low; set receiver_grid.floor_z_m or storey",
            )
        ],
    )


def storey_ceiling(storeys: list[StoreyRecord], floor_z: float) -> float | None:
    """Elevation of the next storey above floor_z (None for the top storey)."""
    above = [s.elevation_m for s in storeys if s.elevation_m > floor_z + _TOL_M]
    return min(above) if above else None


def load_element_names(storage_root: str | Path, building_id: str) -> dict[str, str]:
    """GlobalId -> IFC Name from M01 building.json (M02 geometry.json carries no names)."""
    path = Path(storage_root) / "bim" / building_id / "building.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {
        e["global_id"]: e["name"]
        for e in doc.get("elements", [])
        if isinstance(e, dict)
        and isinstance(e.get("global_id"), str)
        and isinstance(e.get("name"), str)
    }
