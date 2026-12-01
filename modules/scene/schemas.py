"""M04 - Radio Scene Builder: input/output contracts.

Every value that influences the radio scene is declared here and validated
with Pydantic, so that a scene can be rebuilt bit-for-bit from its saved
configuration (reproducibility requirement of M05).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Vec3 = tuple[float, float, float]

# Ifc types that physically interact with radio waves and are exported by M02.
DEFAULT_INCLUDED_IFC_TYPES: tuple[str, ...] = (
    "IfcWall",
    "IfcWallStandardCase",
    "IfcSlab",
    "IfcDoor",
    "IfcWindow",
    "IfcColumn",
    "IfcCurtainWall",
    "IfcPlate",
    "IfcMember",
    "IfcRoof",
    "IfcCovering",
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --------------------------------------------------------------------------- #
# Input configuration (configs/scene.yaml)
# --------------------------------------------------------------------------- #
class SimulationSettings(_Strict):
    frequency_hz: float = Field(5.0e9, description="Carrier frequency in Hz")

    @field_validator("frequency_hz")
    @classmethod
    def _freq_range(cls, v: float) -> float:
        # ITU-R P.2040 models used by Sionna RT cover roughly 1 MHz - 450 GHz;
        # the project scope is sub-100 GHz. Per-material bands are checked later.
        if not (1.0e6 <= v <= 100.0e9):
            raise ValueError(f"frequency_hz={v:g} outside supported range [1 MHz, 100 GHz]")
        return float(v)


class AntennaArraySettings(_Strict):
    num_rows: int = Field(1, ge=1, le=64)
    num_cols: int = Field(1, ge=1, le=64)
    vertical_spacing: float = Field(0.5, gt=0, description="in wavelengths")
    horizontal_spacing: float = Field(0.5, gt=0, description="in wavelengths")
    pattern: Literal["iso", "dipole", "hw_dipole", "tr38901"] = "iso"
    polarization: Literal["V", "H", "VH", "cross"] = "V"


class TransmitterSettings(_Strict):
    id: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
    position: Vec3
    power_dbm: float = Field(20.0, ge=-30.0, le=60.0)
    orientation: Vec3 = (0.0, 0.0, 0.0)

    @field_validator("position", "orientation")
    @classmethod
    def _finite(cls, v: Vec3) -> Vec3:
        import math

        if not all(math.isfinite(c) for c in v):
            raise ValueError("coordinates must be finite numbers")
        return tuple(float(c) for c in v)  # type: ignore[return-value]


class ReceiverGridSettings(_Strict):
    resolution_m: float = Field(0.5, gt=0.05, le=10.0)
    height_m: float = Field(1.2, ge=0.0, le=10.0, description="above floor_z_m")
    floor_z_m: float | None = Field(
        None,
        description="Floor elevation (m, mesh frame). None = auto: storey given by `storey`, else the "
        "storey of the first transmitter (M01 building.json), else lowest geometry point (WARNING)",
    )
    storey: str | None = Field(
        None, description="IfcBuildingStorey name or GlobalId whose elevation is the floor (if floor_z_m is None)"
    )
    # Optional XY bounds [xmin, ymin, xmax, ymax]; None = building footprint + margin
    bounds_xy: tuple[float, float, float, float] | None = None
    margin_m: float = Field(0.0, ge=0.0, le=50.0)
    max_cells: int = Field(250_000, ge=1, description="Safety cap on grid size")

    @field_validator("bounds_xy")
    @classmethod
    def _bounds(cls, v):
        if v is not None and not (v[0] < v[2] and v[1] < v[3]):
            raise ValueError("bounds_xy must be [xmin, ymin, xmax, ymax] with min < max")
        return v


class RayTracingSettings(_Strict):
    """Passed unchanged to Sionna RT RadioMapSolver by M05 (recorded here for traceability)."""

    max_depth: int = Field(5, ge=0, le=20)
    samples_per_tx: int = Field(1_000_000, ge=1_000)
    los: bool = True
    specular_reflection: bool = True
    diffuse_reflection: bool = False
    refraction: bool = True
    diffraction: bool = False
    seed: int = 42


class GeometrySelection(_Strict):
    include_ifc_types: tuple[str, ...] = DEFAULT_INCLUDED_IFC_TYPES
    exclude_global_ids: tuple[str, ...] = ()
    # Optional vertical slice: only keep elements whose bbox intersects [zmin, zmax]
    z_range_m: tuple[float, float] | None = None


class SceneConfig(_Strict):
    scenario_id: str = Field("baseline", pattern=r"^[A-Za-z0-9_\-]+$")
    simulation: SimulationSettings = SimulationSettings()
    tx_array: AntennaArraySettings = AntennaArraySettings()
    rx_array: AntennaArraySettings = AntennaArraySettings()
    transmitters: tuple[TransmitterSettings, ...] = Field(..., min_length=1)
    receiver_grid: ReceiverGridSettings = ReceiverGridSettings()
    ray_tracing: RayTracingSettings = RayTracingSettings()
    geometry: GeometrySelection = GeometrySelection()
    radio_materials_file: str = "configs/radio_materials.yaml"
    # How material thickness is written for BIM solids (a ray crosses two faces of a closed solid,
    # and Sionna applies the slab model at each face - M05 validation: 2.0x the dB loss with "full"):
    #   calibrated - per material/thickness/frequency so that two faces = one ITU-R P.2040 slab (default)
    #   half       - d/2 per face (simple, up to ~1.6 dB too lossy per concrete wall at 5 GHz)
    #   full       - d per face (double counting; only to reproduce pre-r4 results)
    wall_model: Literal["calibrated", "half", "full"] = "calibrated"

    @model_validator(mode="after")
    def _unique_tx(self) -> SceneConfig:
        ids = [t.id for t in self.transmitters]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            raise ValueError(f"duplicate transmitter ids: {sorted(dup)}")
        return self


# --------------------------------------------------------------------------- #
# Radio material mapping (configs/radio_materials.yaml)
# --------------------------------------------------------------------------- #
class RadioMaterialEntry(_Strict):
    itu_type: str
    thickness_m: float = Field(..., gt=0.0, le=5.0)
    status: Literal["documented", "assumption"] = "assumption"
    source: str = ""


class RadioMaterialMapping(_Strict):
    # material class coming from M02 (configs/materials.yaml) -> ITU radio material
    by_material_class: dict[str, RadioMaterialEntry] = {}
    # fallback when the element has no usable material class
    by_ifc_type: dict[str, RadioMaterialEntry] = {}
    default: RadioMaterialEntry


# --------------------------------------------------------------------------- #
# Intermediate + output contracts
# --------------------------------------------------------------------------- #
class SceneElement(BaseModel):
    """One BIM element with a mesh, as delivered by M02."""

    model_config = ConfigDict(extra="forbid")

    global_id: str
    ifc_type: str = "Unknown"
    name: str | None = None
    material_class: str | None = None  # M02 MeshRecord.material.em_material
    material_status: str | None = None  # M02 MeshRecord.material.status (assumed_from_name, ...)
    ply_path: str  # absolute path on disk


class StoreyRecord(BaseModel):
    """IfcBuildingStorey from M01 building.json, elevation in the M02 mesh frame."""

    model_config = ConfigDict(extra="forbid")

    global_id: str | None
    name: str | None
    elevation_m: float


class Issue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["ERROR", "WARNING", "INFO"]
    code: str
    message: str
    global_id: str | None = None


class SceneObjectRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    object_name: str  # name expected in sionna Scene.objects
    shape_id: str  # id attribute in the Mitsuba XML
    global_id: str
    ifc_type: str
    name: str | None
    material_class: str | None
    radio_material_id: str
    material_resolved_from: str | None = None  # material_class:<c> | ifc_type:<T> | default
    material_status: str | None = None  # M02 MaterialAssignment.status
    ply_relpath: str  # relative to scene.xml
    n_vertices: int
    n_triangles: int
    bbox_min: Vec3
    bbox_max: Vec3


class RadioMaterialRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    material_id: str  # bsdf id in XML
    itu_type: str
    thickness_m: float  # value WRITTEN to scene.xml (per-face thickness Sionna uses)
    nominal_thickness_m: float | None = None  # physical thickness from radio_materials.yaml
    wall_model: str | None = None  # calibrated | half | full
    calibration: str | None = None  # calibrated | opaque_half | transparent | None
    target_loss_db: float | None = None  # ITU-R P.2040 single slab, normal incidence, scene frequency
    two_face_loss_db: float | None = None  # 2 x slab(thickness_m), normal incidence
    oblique_error_db: dict[str, float] = {}  # two-face minus single-slab loss (TE) by angle
    status: str
    source: str
    resolved_from: list[str]  # e.g. ["material_class:concrete", "ifc_type:IfcWall"]
    n_objects: int


class ReceiverGridRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    center: Vec3
    size: tuple[float, float]
    cell_size: tuple[float, float]
    orientation: Vec3
    n_cells_x: int
    n_cells_y: int
    z_m: float
    floor_z_m: float | None = None
    floor_source: str = "unknown"  # config | storey:<name> | storey_of_tx:<name> | geometry_min


class SceneManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "m04.v3"
    scene_id: str
    building_id: str
    scenario_id: str
    created_utc: str
    coordinate_system: str = "right-handed, metres, +Z up, origin = M02 geometry origin"
    frequency_hz: float
    scene_xml: str
    geometry_dir: str
    origin_offset_m: Vec3 = (0.0, 0.0, 0.0)  # M02: world_m = mesh_m + origin_offset_m
    storeys: list[StoreyRecord] = []
    geometry_input_sha256: str
    config_sha256: str
    bbox_min: Vec3
    bbox_max: Vec3
    objects: list[SceneObjectRecord]
    radio_materials: list[RadioMaterialRecord]
    transmitters: list[TransmitterSettings]
    tx_array: AntennaArraySettings
    rx_array: AntennaArraySettings
    receiver_grid: ReceiverGridRecord
    ray_tracing: RayTracingSettings
    issues: list[Issue]
    software: dict[str, str]
    status: Literal["VALID", "INVALID"]
