"""M05 - Radio Simulation Engine: contracts.

Metric definitions (units are part of the contract, see docs/simulation_methodology.md):

* path_gain            Sionna RT RadioMap.path_gain, LINEAR, dimensionless, per TX and cell:
                       average over the cell of the sum of squared path amplitudes for a unit
                       transmit power, INCLUDING tx/rx antenna patterns (iso => 0 dBi).
* path_gain_db         10*log10(path_gain) [dB]; -inf where no ray reached the cell.
* path_loss_db         -path_gain_db [dB]. Equals the propagation loss only for 0 dBi antennas
                       (iso pattern), which is the configured default.
* received_power_dbm   P_tx[dBm] + path_gain_db [dB]  (P_tx = Transmitter.power_dbm).
* best_tx              index of the TX with the highest received power per cell (-1: none).
* channel gain         NOT computed by M05: radio maps give cell-averaged power gains, not
                       per-path complex coefficients (those need PathSolver, future work).

Every value produced here is SIMULATED (ray tracing on an assumed material model), never a
measurement.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from modules.scene.schemas import (
    AntennaArraySettings,
    RadioMaterialRecord,
    RayTracingSettings,
    ReceiverGridRecord,
    TransmitterSettings,
)

DATA_KIND = "SIMULATED - Sionna RT ray tracing on assumed radio materials; not a measurement"

METRIC_DEFINITIONS: dict[str, str] = {
    "path_gain": "linear, dimensionless; Sionna RT RadioMap.path_gain (cell average, incl. antenna gains)",
    "path_gain_db": "dB = 10*log10(path_gain); -inf = no ray reached the cell",
    "path_loss_db": "dB = -path_gain_db (propagation loss only because antennas are iso, 0 dBi)",
    "received_power_dbm": "dBm = tx power_dbm + path_gain_db",
    "best_tx": "argmax over transmitters of received_power_dbm; -1 = no signal",
    "coverage_fraction": "share of indoor, non-obstacle cells with best received power >= threshold",
    "channel_gain": "not computed (radio maps hold cell-averaged power gains, not complex coefficients)",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RayTracingOverride(_Strict):
    """Optional per-simulation overrides of the scene's ray_tracing block (None = keep)."""

    max_depth: int | None = Field(None, ge=0, le=20)
    samples_per_tx: int | None = Field(None, ge=1_000, le=1_000_000_000)
    los: bool | None = None
    specular_reflection: bool | None = None
    diffuse_reflection: bool | None = None
    refraction: bool | None = None
    diffraction: bool | None = None
    seed: int | None = Field(None, ge=0)


class SimulationSettings(_Strict):
    """configs/simulation.yaml. Frequency, TX and grid are scene properties (M04 manifest);
    changing them requires rebuilding the scene, so they cannot be overridden here."""

    backend: Literal["auto", "cuda", "llvm"] | None = None  # None = radio.backend (app settings)
    ray_tracing: RayTracingOverride = RayTracingOverride()
    coverage_thresholds_dbm: tuple[float, ...] = (-67.0, -75.0, -82.0)
    min_indoor_signal_fraction: float = Field(0.5, ge=0.0, le=1.0)  # below -> WARNING
    # Independent runs with seeds seed, seed+1, ... averaged (= repeats x samples_per_tx rays at the memory
    # cost of one run) and used to estimate the Monte-Carlo standard error per cell.
    repeats: int = Field(1, ge=1, le=50)
    max_cells: int = Field(500_000, ge=1)

    @field_validator("coverage_thresholds_dbm")
    @classmethod
    def _thresholds(cls, v):
        if not v or any(not (-200.0 <= t <= 60.0) for t in v):
            raise ValueError("coverage thresholds must be non-empty, in [-200, 60] dBm")
        return tuple(sorted(v, reverse=True))


class Stats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    n: int
    min: float | None = None
    p10: float | None = None
    median: float | None = None
    p90: float | None = None
    max: float | None = None


class TxSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tx_id: str
    power_dbm: float
    indoor_cells: int
    indoor_cells_with_signal: int
    path_gain_db: Stats  # over indoor cells with signal
    received_power_dbm: Stats
    best_server_cells: int


class SimulationSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    n_cells: int
    indoor_cells: int
    obstacle_cells: int
    outdoor_cells: int
    indoor_cells_with_signal: int
    indoor_signal_fraction: float
    best_received_power_dbm: Stats  # indoor, with signal
    coverage_fraction: dict[str, float]  # threshold (dBm, as str) -> fraction of indoor cells
    per_tx: list[TxSummary]
    rss_crosscheck_max_abs_db: float | None = None  # ours vs Sionna RadioMap.rss (W)
    # Monte-Carlo uncertainty (M05 r4) - meaningful only with repeats >= 2
    repeats: int = 1
    sem_db_median: float | None = None  # median standard error (dB) of best Prx, indoor cells with signal
    sem_db_p90: float | None = None
    coverage_interval: dict[str, tuple[float, float]] = {}  # threshold -> (surely, possibly) covered
    coverage_by_repeats: dict[str, list[float]] = {}  # coverage of the running mean after 1..k repeats
    indoor_cells_partial_signal: int = 0  # reached in some repeats but not all: sampling-limited cells


class Issue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["ERROR", "WARNING", "INFO"]
    code: str
    message: str


class SimulationRecord(BaseModel):
    """simulation.json - everything needed to reproduce and to cite the result."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "m05.v2"
    simulation_id: str
    status: Literal["COMPLETED", "FAILED"]
    data_kind: str = DATA_KIND
    building_id: str
    scenario_id: str
    scene_id: str  # = scene version (content hash of geometry + scene config + materials)
    scene_dir: str  # relative to the storage root
    scene_geometry_sha256: str
    scene_config_sha256: str
    frequency_hz: float
    radio_materials: list[RadioMaterialRecord]
    transmitters: list[TransmitterSettings]
    tx_array: AntennaArraySettings
    rx_array: AntennaArraySettings
    receiver_grid: ReceiverGridRecord
    ray_tracing: RayTracingSettings  # effective values used
    settings: SimulationSettings
    settings_sha256: str  # hash of everything that defines the run (reproduction key)
    backend_requested: str | None
    variant: str | None = None  # e.g. llvm_ad_mono_polarized / cuda_ad_mono_polarized
    software: dict[str, str]
    started_utc: str
    finished_utc: str | None = None
    solver_seconds: float | None = None
    total_seconds: float | None = None
    outputs: dict[str, str] = {}  # name -> file relative to the simulation dir
    metric_definitions: dict[str, str] = METRIC_DEFINITIONS
    summary: SimulationSummary | None = None
    issues: list[Issue] = []
    error: str | None = None
    reproduces: str | None = None  # simulation_id this run re-executed
    seeds: list[int] = []  # one per repeat
