"""Synthetic sparse measurements sampled from a stored M05 simulation (kind = "simulated").

Sampling: `ratio` (or `count`) of the eligible cells - indoor, non-obstacle cells that received
signal in the simulation - drawn uniformly without replacement with a seeded generator. The value is
the simulated received power of the chosen transmitter at the cell centre, optionally plus Gaussian
noise (`noise_std_db`, a crude stand-in for measurement and small-scale-fading error).
Every value is SIMULATED and labelled so; provenance records simulation id, seed, ratio and noise.
"""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np

from modules.radio.storage import load_simulation

from .schemas import Measurement, MeasurementSet
from .store import new_set_id, save_set


class SamplingError(ValueError):
    pass


def eligible_cells(arrays: dict, tx_index: int) -> np.ndarray:
    prx = arrays["received_power_dbm"][tx_index]
    return arrays["indoor"] & ~arrays["obstacle"] & np.isfinite(prx)


def sample_from_simulation(storage_root, simulation_id: str, *, ratio: float | None = None,
                           count: int | None = None, seed: int = 0, noise_std_db: float = 0.0,
                           tx_id: str | None = None, save: bool = True) -> tuple[MeasurementSet, list[Measurement]]:
    if (ratio is None) == (count is None):
        raise SamplingError("give exactly one of ratio or count")
    if noise_std_db < 0:
        raise SamplingError("noise_std_db must be >= 0")
    rec, arr = load_simulation(storage_root, simulation_id)
    if rec.status != "COMPLETED":
        raise SamplingError(f"{simulation_id} is {rec.status}")
    tx_ids = [str(t) for t in arr["tx_ids"].tolist()]
    tx_id = tx_id or tx_ids[0]
    if tx_id not in tx_ids:
        raise SamplingError(f"tx {tx_id!r} not in simulation (have {tx_ids})")
    k = tx_ids.index(tx_id)
    elig = eligible_cells(arr, k)
    idx = np.flatnonzero(elig.ravel())
    if idx.size == 0:
        raise SamplingError("no eligible cell (indoor, non-obstacle, with signal)")
    n = count if count is not None else int(round(ratio * idx.size))
    if not (1 <= n <= idx.size):
        raise SamplingError(f"requested {n} samples, {idx.size} eligible cells")
    rng = np.random.default_rng(seed)
    pick = np.sort(rng.choice(idx, size=n, replace=False))
    centers = arr["cell_centers"].reshape(-1, 3)[pick]
    values = arr["received_power_dbm"][k].ravel()[pick].astype(np.float64)
    if noise_std_db > 0:
        values = values + rng.normal(0.0, noise_std_db, size=n)
    ms = [Measurement(x_m=float(c[0]), y_m=float(c[1]), z_m=float(c[2]), rss_dbm=float(np.clip(v, -150, 30)),
                      uncertainty_db=noise_std_db or None, device="synthetic") for c, v in zip(centers, values, strict=True)]
    payload = f"{simulation_id}|{seed}|{n}|{noise_std_db}|{tx_id}".encode()
    mset = MeasurementSet(
        set_id=new_set_id("simulated", payload), building_id=rec.building_id, kind="simulated",
        source=simulation_id, tx_id=tx_id, frequency_hz=rec.frequency_hz,
        description=f"SIMULATED: {n} cells sampled from {simulation_id} (not measurements)",
        created_utc=datetime.now(UTC).isoformat(timespec="seconds"), n_rows=n, n_accepted=n, n_rejected=0,
        provenance={"simulation_id": simulation_id, "scene_id": rec.scene_id, "seed": seed,
                    "ratio_of_eligible_cells": n / idx.size, "eligible_cells": int(idx.size),
                    "noise_std_db": noise_std_db, "sampling": "uniform without replacement over eligible cells",
                    "cell_flat_indices": pick.tolist()},
    )
    if save:
        mset, _ = save_set(storage_root, mset, ms)
    return mset, ms
