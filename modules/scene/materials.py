"""Radio material resolution: BIM material class / IFC type -> ITU-R P.2040 material.

Electromagnetic parameters are NOT invented here: Sionna RT computes the
complex permittivity/conductivity of each ITU material from ITU-R P.2040 for
the configured frequency. What this module decides (and records) is *which*
ITU material and which slab thickness represent each BIM element, and whether
that choice is documented or an assumption.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from .schemas import Issue, RadioMaterialEntry, RadioMaterialMapping, SceneElement

# Valid frequency ranges (GHz) per ITU material type = sionna.rt.radio_materials.itu
# ITU_MATERIALS_PROPERTIES (Sionna RT 2.2.0, ITU-R P.2040). One entry per fitted range,
# order as in Sionna. Checked against the INSTALLED Sionna by
# tests/integration/test_scene_sionna.py::test_itu_bands_match_installed_sionna.
ITU_BANDS_GHZ: dict[str, tuple[tuple[float, float], ...]] = {
    "vacuum": ((0.001, 100),),
    "concrete": ((1, 100), (110, 330)),
    "brick": ((1, 40), (110, 330)),
    "plasterboard": ((1, 100), (110, 330), (100, 400)),
    "wood": ((0.001, 100), (110, 330), (100, 400)),
    "glass": ((0.1, 100), (220, 450), (100, 400)),
    "clear_acrylic": ((110, 330),),
    "ceiling_board": ((1, 100), (220, 450), (100, 400)),
    "chipboard": ((1, 100), (100, 200)),
    "plywood": ((1, 40), (110, 330), (100, 400)),
    "marble": ((1, 60), (110, 330), (100, 400)),
    "floorboard": ((50, 100), (220, 300), (300, 400), (400, 450), (100, 400)),
    "vinyl_tile": ((1, 40),),
    "carpet_tile": ((1, 40),),
    "asphalt_concrete": ((1, 40),),
    "metal": ((1, 100),),
    "very_dry_ground": ((1, 10),),
    "medium_dry_ground": ((1, 10),),
    "wet_ground": ((1, 10),),
}


def itu_supports(itu_type: str, frequency_hz: float) -> bool:
    f = frequency_hz / 1e9
    return any(lo <= f <= hi for lo, hi in ITU_BANDS_GHZ.get(itu_type, ()))


def load_mapping(path: str | Path) -> RadioMaterialMapping:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"radio material mapping not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    mapping = RadioMaterialMapping.model_validate(data)
    unknown = [
        e.itu_type
        for e in [*mapping.by_material_class.values(), *mapping.by_ifc_type.values(), mapping.default]
        if e.itu_type not in ITU_BANDS_GHZ
    ]
    if unknown:
        raise ValueError(f"unknown ITU material types in {path.name}: {sorted(set(unknown))}")
    return mapping


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def material_id(entry: RadioMaterialEntry) -> str:
    """Stable XML bsdf id; one ITU material per (type, thickness)."""
    t_mm = int(round(entry.thickness_m * 1000))
    return f"mat-itu_{entry.itu_type}_{t_mm}mm"


def resolve(element: SceneElement, mapping: RadioMaterialMapping) -> tuple[RadioMaterialEntry, str]:
    """Return (entry, resolved_from). Order: material class -> IFC type -> default."""
    if element.material_class:
        key = _norm(element.material_class)
        table = {_norm(k): v for k, v in mapping.by_material_class.items()}
        if key in table:
            return table[key], f"material_class:{key}"
    t = element.ifc_type
    if t in mapping.by_ifc_type:
        return mapping.by_ifc_type[t], f"ifc_type:{t}"
    return mapping.default, "default"


def check_frequency(entries: dict[str, RadioMaterialEntry], frequency_hz: float) -> list[Issue]:
    issues = []
    for mid, e in sorted(entries.items()):
        if not itu_supports(e.itu_type, frequency_hz):
            bands = ", ".join(f"{lo:g}-{hi:g}" for lo, hi in ITU_BANDS_GHZ[e.itu_type])
            issues.append(
                Issue(
                    severity="ERROR",
                    code="MATERIAL_FREQUENCY_UNSUPPORTED",
                    message=f"{mid}: ITU '{e.itu_type}' valid in [{bands}] GHz, not {frequency_hz/1e9:g} GHz",
                )
            )
    return issues
