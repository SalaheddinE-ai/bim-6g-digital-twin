"""M06 - Measurement contracts.

A measurement is a received power (dBm) of ONE transmitter at a 3-D point, in the M02 mesh frame
(metres; = world frame when origin_offset_m is 0). Every measurement set says whether its values are
REAL (measured with a device) or SIMULATED (sampled from a simulation) and where they come from.
Simulated values must never be presented as measurements.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MeasurementKind = Literal["real", "simulated"]

# plausible received-power range for indoor radio measurements
MIN_DBM, MAX_DBM = -150.0, 30.0


class Measurement(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    x_m: float
    y_m: float
    z_m: float
    rss_dbm: float = Field(ge=MIN_DBM, le=MAX_DBM)
    uncertainty_db: float | None = Field(None, ge=0.0, le=50.0)
    timestamp: str | None = None
    device: str | None = None

    @field_validator("x_m", "y_m", "z_m")
    @classmethod
    def _finite(cls, v: float) -> float:
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError("coordinate must be finite")
        return v


class RejectedRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row: int  # 1-based data row (header excluded)
    reason: str


class MeasurementIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["ERROR", "WARNING", "INFO"]
    code: str
    message: str


class MeasurementSet(BaseModel):
    """measurement_set.json - one campaign / one synthetic draw, one transmitter, one frequency."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "m06.v1"
    set_id: str
    building_id: str
    kind: MeasurementKind
    source: str = Field(min_length=1)  # device / campaign name, or the simulation id it was sampled from
    description: str = ""
    tx_id: str = Field(min_length=1)
    frequency_hz: float = Field(gt=0)
    quantity: str = "received_power_dbm"
    coordinate_frame: str = "M02 mesh frame, metres, z up"
    created_utc: str
    n_rows: int
    n_accepted: int
    n_rejected: int
    rejected: list[RejectedRow] = []
    issues: list[MeasurementIssue] = []
    provenance: dict = {}  # synthetic: simulation_id, seed, ratio, noise_std_db, sampling; real: file name, sha256
    file: str = "measurements.csv"
    file_sha256: str = ""
