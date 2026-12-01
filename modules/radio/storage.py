"""Simulation storage: storage/simulations/<building_id>/<simulation_id>/

    simulation.json   SimulationRecord (metadata, summary, issues)
    radiomap.npz      path_gain [n_tx,ny,nx] linear (float64), received_power_dbm, best_tx,
                      cell_centers [ny,nx,3], indoor/obstacle masks, tx_ids, (rss_w if available)
    report.md         human-readable report
    radiomap.png      best received power (indoor cells), optional (matplotlib)

Large arrays live in .npz files, never in JSON or a relational table.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from .schemas import SimulationRecord

RECORD = "simulation.json"
ARRAYS = "radiomap.npz"


def simulations_root(storage_root: str | Path) -> Path:
    return Path(storage_root) / "simulations"


def sim_dir(storage_root: str | Path, building_id: str, simulation_id: str) -> Path:
    return simulations_root(storage_root) / building_id / simulation_id


def find_sim_dir(storage_root: str | Path, simulation_id: str) -> Path:
    hits = list(simulations_root(storage_root).glob(f"*/{simulation_id}/{RECORD}"))
    if not hits:
        raise FileNotFoundError(
            f"simulation {simulation_id} not found under {simulations_root(storage_root)}"
        )
    return hits[0].parent


def save_record(d: Path, record: SimulationRecord) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / RECORD).write_text(record.model_dump_json(indent=2), encoding="utf-8")


def save_arrays(d: Path, **arrays: np.ndarray) -> None:
    d.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(d / ARRAYS, **{k: v for k, v in arrays.items() if v is not None})


def load_simulation(
    storage_root: str | Path, simulation_id: str
) -> tuple[SimulationRecord, dict[str, np.ndarray]]:
    d = find_sim_dir(storage_root, simulation_id)
    rec = SimulationRecord.model_validate_json((d / RECORD).read_text(encoding="utf-8"))
    arrays: dict[str, np.ndarray] = {}
    if (d / ARRAYS).is_file():
        with np.load(d / ARRAYS) as z:
            arrays = {k: z[k] for k in z.files}
    return rec, arrays
