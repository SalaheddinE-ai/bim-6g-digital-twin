#!/usr/bin/env python
"""M06 - Reconstruction error vs measurement density, lambda, wall mode and noise.

  python scripts/reconstruction_experiment.py                       # latest reference, configs/reconstruction.yaml
  python scripts/reconstruction_experiment.py --simulation-id <sim> --seeds 0 1 2 3 4

Measurements are SIMULATED (sampled from the reference); errors are vs that SIMULATED reference.
Writes storage/reconstructions/<building>/experiments/<exp_id>/{experiment.json, summary.csv, report.md,
rmse_vs_density.png}.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.radio.storage import latest_reference as _latest  # noqa: E402
from modules.reconstruction.engine import ExperimentSettings, ReconstructionEngine  # noqa: E402


def latest_reference(storage: Path) -> str:
    sid = _latest(storage)
    if sid is None:
        sys.exit("error: no reference simulation with >= 3 repeats (python scripts/run_simulation.py --repeats 5)")
    return sid


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--simulation-id")
    ap.add_argument("--config", default=str(ROOT / "configs" / "reconstruction.yaml"))
    ap.add_argument("--seeds", type=int, nargs="+")
    args = ap.parse_args(argv)
    cfg = (yaml.safe_load(Path(args.config).read_text()) or {}).get("experiment", {})
    if args.seeds:
        cfg["seeds"] = args.seeds
    es = ExperimentSettings(**{k: tuple(v) if isinstance(v, list) else v for k, v in cfg.items()})
    sid = args.simulation_id or latest_reference(ROOT / "storage")
    print(f"reference: {sid} (SIMULATED ground truth within the experiment)")
    _, d = ReconstructionEngine(ROOT / "storage").experiment(sid, es)
    print((d / "report.md").read_text())
    print(f"saved: {d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
