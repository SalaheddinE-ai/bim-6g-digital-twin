"""M06 integration - reconstruction on the REAL building against the stored Sionna RT reference.

Needs a COMPLETED Sionna simulation with >= 3 repeats in storage/ (M05 reference run); NOT RUN otherwise.
Copies the simulation + scene into a temp storage (the real storage is never written). No Sionna call:
the reference is read from disk. All measurement values are SIMULATED (sampled from the reference).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from modules.reconstruction.engine import ExperimentSettings, ReconstructionEngine, best_rows

ROOT = Path(__file__).resolve().parents[2]
STORAGE = ROOT / "storage"


def _reference() -> Path | None:
    best = None
    for p in sorted((STORAGE / "simulations").glob("*/*/simulation.json")) if (STORAGE / "simulations").is_dir() else []:
        r = json.loads(p.read_text())
        if (r.get("status") == "COMPLETED" and "TEST-ONLY" not in str(r.get("variant"))
                and len(r.get("seeds", [])) >= 3 and r.get("summary", {}).get("indoor_signal_fraction", 0) > 0.9):
            best = p.parent  # newest by name (timestamped ids)
    return best


REF = _reference()
pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(REF is None, reason="NOT RUN: no Sionna reference simulation with >= 3 repeats "
                                 "(run: python scripts/run_simulation.py --repeats 5)")]


@pytest.fixture(scope="module")
def experiment(tmp_path_factory):
    rec = json.loads((REF / "simulation.json").read_text())
    tmp = tmp_path_factory.mktemp("storage")
    shutil.copytree(REF, tmp / "simulations" / rec["building_id"] / REF.name)
    shutil.copytree(STORAGE / rec["scene_dir"], tmp / rec["scene_dir"])
    (tmp / "geometry").mkdir()
    (tmp / "geometry" / rec["building_id"]).symlink_to(STORAGE / "geometry" / rec["building_id"], target_is_directory=True)
    es = ExperimentSettings(ratios=(0.01, 0.05, 0.2), lambdas=(0.1, 1.0, 10.0), wall_modes=("plain", "weak", "cut"),
                            seeds=(0, 1), noise_std_db=(0.0,))
    agg, d = ReconstructionEngine(tmp).experiment(REF.name, es)
    print((d / "report.md").read_text())
    return agg


def test_error_decreases_with_density(experiment):
    best = {r["ratio"]: r["graph_laplacian_rmse_db"] for r in best_rows(experiment)}
    assert best[0.2] < best[0.05] < best[0.01], best


def test_graph_beats_global_mean(experiment):
    for r in best_rows(experiment):
        if r["ratio"] >= 0.05:
            assert r["graph_laplacian_rmse_db"] < r["global_mean_rmse_db"], r


def test_plain_and_weak_estimate_every_node(experiment):
    for r in experiment:
        if r["wall_mode"] in ("plain", "weak"):
            assert r["graph_laplacian_coverage"] == pytest.approx(1.0) and r["unobservable_nodes"] == 0


def test_errors_are_finite_and_above_reference_noise(experiment):
    for r in experiment:
        v = r["graph_laplacian_rmse_db"]
        assert v is not None and np.isfinite(v)
        assert v > r["reference_noise_rms_db"]  # cannot be scored more precisely than the reference noise
