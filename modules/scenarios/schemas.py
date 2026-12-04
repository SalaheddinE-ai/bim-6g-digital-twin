"""M07 data model: modifications (operations) and scenario records.

A scenario is an IMMUTABLE geometry version of one building:
    storage/scenarios/<building_id>/<scenario_id>/
        scenario.json        ScenarioRecord (this file's model)
        geometry/            M02 layout (geometry.json + meshes/*.ply), modified copy of the parent

The root scenario of every building is `baseline`: a byte-identical snapshot of the M02 export.
Children are created by applying a list of modifications to their parent. Nothing is ever written
into the M02 directory or into an existing scenario.

Coordinates are in the M02 MESH frame (metres, +Z up), like M04 transmitters and grids.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = "m07.v1"
BASELINE_ID = "baseline"
ID_PATTERN = r"^[A-Za-z0-9_\-]+$"
# Assumption recorded in every record: IFC models doors in their CLOSED position (leaf in the frame).
BASELINE_DOOR_STATE = "closed"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _finite(*vals: float) -> None:
    import math

    if not all(math.isfinite(v) for v in vals):
        raise ValueError("values must be finite numbers")


class SetDoorState(_Strict):
    """open = the IfcDoor element (leaf AND frame: one IFC mesh) is removed from the radio scene;
    closed = the door's original M02 record is restored. The host wall's opening is kept."""

    op: Literal["set_door_state"] = "set_door_state"
    door_id: str = Field(..., min_length=1, description="IfcDoor GlobalId")
    state: Literal["open", "closed"]


class AddPartition(_Strict):
    """Straight partition wall: a closed box from `start_xy` to `end_xy` (centre line), mesh frame."""

    op: Literal["add_partition"] = "add_partition"
    start_xy: tuple[float, float]
    end_xy: tuple[float, float]
    thickness_m: float = Field(0.10, ge=0.01, le=1.0)
    material_class: str = Field(
        "plasterboard", min_length=1, description="key of radio_materials.yaml by_material_class"
    )
    storey: str | None = Field(
        None,
        description="storey name/GlobalId: base = its elevation, "
        "top = next storey (when base_z_m / height_m are not given)",
    )
    base_z_m: float | None = None
    height_m: float | None = Field(None, gt=0.0, le=10.0)
    name: str | None = Field(None, max_length=120)

    @field_validator("start_xy", "end_xy")
    @classmethod
    def _xy(cls, v):
        _finite(*v)
        return (float(v[0]), float(v[1]))

    @model_validator(mode="after")
    def _length(self) -> AddPartition:
        import math

        if math.dist(self.start_xy, self.end_xy) < 0.1:
            raise ValueError("partition shorter than 0.1 m")
        if self.base_z_m is not None:
            _finite(self.base_z_m)
        return self


class RemovePartition(_Strict):
    op: Literal["remove_partition"] = "remove_partition"
    element_id: str = Field(..., min_length=1, description="IfcWall GlobalId")
    allow_load_bearing: bool = False  # Pset_WallCommon.LoadBearing = True is rejected unless set
    remove_hosted: bool = False  # also remove doors/windows hosted in the wall (else: rejected)


Modification = Annotated[SetDoorState | AddPartition | RemovePartition, Field(discriminator="op")]


class ScenarioIssue(_Strict):
    severity: Literal["ERROR", "WARNING", "INFO"]
    code: str
    message: str
    element_id: str | None = None
    op_index: int | None = None


class AppliedModification(_Strict):
    """What one operation actually changed (resolved values, for traceability)."""

    index: int
    modification: Modification
    added_element_ids: list[str] = []
    removed_element_ids: list[str] = []  # taken out of the radio scene (record kept, flagged)
    restored_element_ids: list[str] = []  # original M02 record put back
    details: dict = {}


class ScenarioRecord(_Strict):
    schema_version: str = SCHEMA_VERSION
    scenario_id: str = Field(..., pattern=ID_PATTERN)
    building_id: str
    parent_scenario_id: str | None
    version: int = Field(..., ge=0)  # 0 = baseline, child = parent.version + 1
    name: str
    description: str = ""
    created_utc: str
    modifications: list[AppliedModification] = []
    modified_element_ids: list[str] = []  # every element touched by this scenario's own operations
    added_element_ids: list[str] = []
    removed_element_ids: list[str] = []
    restored_element_ids: list[str] = []
    # Cumulative state vs baseline (inherited through the lineage)
    open_doors: list[str] = []
    lineage_added_element_ids: list[str] = []
    lineage_removed_element_ids: list[str] = []
    # Geometry version: content hash of geometry.json + every mesh file referenced by it
    geometry_version: str  # "g" + geometry_sha256[:12]
    geometry_sha256: str
    parent_geometry_sha256: str | None
    source_geometry_sha256: str  # M02 export the baseline was snapshotted from
    operations_sha256: str  # hash(parent geometry, canonical modifications) = reproduction key
    files_sha256: dict[str, str]  # relative path -> sha256 (tamper check)
    radio_materials_file: str | None = None  # mapping used to validate partition materials
    baseline_door_state: str = BASELINE_DOOR_STATE
    issues: list[ScenarioIssue] = []
    software: dict[str, str] = {}


class ScenarioDiff(_Strict):
    scenario_a: str
    scenario_b: str
    same_building: bool
    same_geometry: bool
    common_ancestor: str | None
    elements_only_in_a: list[str]  # in the radio scene of A but not of B
    elements_only_in_b: list[str]
    open_doors_a: list[str]
    open_doors_b: list[str]
    metadata_differences: dict[str, tuple] = {}
