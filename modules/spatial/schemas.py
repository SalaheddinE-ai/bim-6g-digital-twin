"""Result models returned by the spatial engine (JSON-serialisable, no behaviour)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SpatialIssue(_M):
    severity: Literal["error", "warning", "info"]
    code: str
    message: str
    count: int = 1
    examples: list[str] = Field(default_factory=list)


class ElementRef(_M):
    global_id: str
    kind: str
    name: str | None = None


class SpaceRef(_M):
    global_id: str
    name: str | None = None
    long_name: str | None = None
    reference: str | None = None
    storey_name: str | None = None


class ElementInfo(_M):
    global_id: str
    kind: str
    ifc_class: str | None = None
    name: str | None = None
    long_name: str | None = None
    reference: str | None = None
    storey_id: str | None = None
    storey_name: str | None = None
    in_radio_scene: bool | None = None
    em_material: str | None = None
    material_status: str | None = None
    bbox_min_m: tuple[float, float, float] | None = None  # mesh frame (see origin_offset_m)
    bbox_max_m: tuple[float, float, float] | None = None
    relationship_counts: dict[str, int] = Field(default_factory=dict)


class ViaElement(_M):
    global_id: str
    kind: str
    name: str | None = None
    probes: int = 0  # number of independent observations behind the relation


class AdjacentRoom(_M):
    room: SpaceRef
    via: list[ViaElement]
    provenance: Literal["ifc", "geometry"] = "geometry"


class ConnectedSpace(_M):
    room: SpaceRef
    hops: int
    doors: list[str]  # door GlobalIds along the shortest path
    note: str = "doors are treated as traversable; door open/closed state is not considered"


class RoomDetails(_M):
    room: SpaceRef
    storey_id: str | None = None
    storey_elevation_m: float | None = None
    volume_m3: float | None = None
    floor_area_m2: float | None = None
    height_m: float | None = None
    bbox_min_m: tuple[float, float, float] | None = None
    bbox_max_m: tuple[float, float, float] | None = None
    parent_space: SpaceRef | None = None  # smallest space this one lies in (geometric nesting)
    child_spaces: list[SpaceRef] = Field(default_factory=list)
    bounding_elements: dict[str, list[ElementRef]] = Field(default_factory=dict)  # by kind
    inside_elements: list[ElementRef] = Field(default_factory=list)
    adjacent_rooms: list[SpaceRef] = Field(default_factory=list)
    connected_rooms: list[SpaceRef] = Field(default_factory=list)  # one door away
    doors_to_unspaced_area: list[str] = Field(default_factory=list)
    access_points: list[str] = Field(default_factory=list)
    derived_from: str = (
        "geometry (this IFC has no IfcRelSpaceBoundary)"  # overwritten by the builder if it has
    )


class RelationshipInfo(_M):
    relation: str
    direction: Literal["out", "in", "both"]
    other: ElementRef
    provenance: Literal["ifc", "geometry", "user"]
    attrs: dict = Field(default_factory=dict)


class ObstructionHit(_M):
    global_id: str
    kind: str
    ifc_class: str | None = None
    name: str | None = None
    em_material: str | None = None
    material_status: str | None = None  # always an assumption (M02)
    n_crossings: int
    first_distance_m: float
    last_distance_m: float
    inside_length_m: float | None = None  # sum of in-material spans; None if crossings are odd


class ObstructionReport(_M):
    start_m: tuple[float, float, float]  # as given (frame requested)
    end_m: tuple[float, float, float]
    frame: Literal["world", "mesh"]
    distance_m: float
    start_space: SpaceRef | None = None
    end_space: SpaceRef | None = None
    hits: list[ObstructionHit] = Field(default_factory=list)  # ordered along the segment
    by_kind: dict[str, int] = Field(default_factory=dict)
    caveats: list[str] = Field(default_factory=list)


class AccessPointInfo(_M):
    ap_id: str
    name: str | None = None
    position_m: tuple[float, float, float]  # world frame
    space: SpaceRef | None = None
    warning: str | None = None


class NearbyAccessPoint(_M):
    ap_id: str
    name: str | None = None
    distance_m: float
    space: SpaceRef | None = None
    same_room: bool
    obstructions_by_kind: dict[str, int] | None = None  # None when not checked
    n_obstructing_elements: int | None = None
