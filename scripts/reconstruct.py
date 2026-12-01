#!/usr/bin/env python
"""M06 - Reconstruct a full radio map from one measurement set.

  python scripts/reconstruct.py <set_id> [--lam 1.0 --wall-mode weak --wall-alpha 0.1]
  python scripts/reconstruct.py <set_id> --reference <sim_id>     # evaluate against a simulation

SIMULATED sets are evaluated against the simulation they were sampled from; REAL sets have no ground
truth unless --reference is given (then errors are vs a SIMULATION, not vs reality).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.reconstruction.engine import ReconstructionEngine, ReconstructionSettings  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("set_id")
    ap.add_argument("--reference")
    ap.add_argument("--config", default=str(ROOT / "configs" / "reconstruction.yaml"))
    ap.add_argument("--lam", type=float)
    ap.add_argument("--wall-mode", choices=["plain", "weak", "cut"])
    ap.add_argument("--wall-alpha", type=float)
    args = ap.parse_args(argv)
    cfg = (yaml.safe_load(Path(args.config).read_text()) or {}).get("reconstruction", {})
    for k, v in (("lam", args.lam), ("wall_mode", args.wall_mode), ("wall_alpha", args.wall_alpha)):
        if v is not None:
            cfg[k] = v
    res = ReconstructionEngine(ROOT / "storage").run(args.set_id, ReconstructionSettings(**cfg), args.reference)
    r = res.record
    print(f"reconstruction : {r.reconstruction_id}")
    print(f"measurements   : {r.set_id} ({r.measurements_kind.upper()}), {r.measurements_used} used on "
          f"{r.measured_nodes} nodes; rejected {r.measurements_rejected}")
    print(f"graph          : {r.graph}")
    print(f"unobservable   : {r.unobservable_nodes} nodes | solver {r.solver_seconds} s")
    for m, sets in r.metrics.items():
        e = sets["held_out"]
        print(f"  {m:20s} held-out RMSE {e.get('rmse_db', float('nan')):6.2f} dB  MAE {e.get('mae_db', float('nan')):6.2f}"
              f"  bias {e.get('bias_db', float('nan')):+6.2f}  coverage {e.get('coverage', 0):.1%}")
    if r.reference_noise_rms_db is not None:
        print(f"reference noise: {r.reference_noise_rms_db:.3f} dB RMS (Monte-Carlo SE of the SIMULATED reference)")
    for i in r.issues:
        print(f"  {i.severity:7s} {i.code}: {i.message}")
    print(f"output         : {res.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
