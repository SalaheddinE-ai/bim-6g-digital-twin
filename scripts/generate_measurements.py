#!/usr/bin/env python
"""M06 - Sample SIMULATED sparse measurements from a stored M05 simulation (labelled kind=simulated).

  python scripts/generate_measurements.py --simulation-id <sim_id> --ratio 0.02 --seed 0 [--noise-db 4]
  python scripts/generate_measurements.py --count 100            # latest reference-quality simulation
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.measurements.synthetic import sample_from_simulation  # noqa: E402
from modules.radio.storage import latest_reference  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--simulation-id")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--ratio", type=float)
    g.add_argument("--count", type=int)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--noise-db", type=float, default=0.0)
    ap.add_argument("--tx-id")
    args = ap.parse_args(argv)
    sid = args.simulation_id or latest_reference(ROOT / "storage")
    if sid is None:
        print("error: no reference simulation with >= 3 repeats (python scripts/run_simulation.py --repeats 5)")
        return 2
    mset, ms = sample_from_simulation(ROOT / "storage", sid, ratio=args.ratio, count=args.count, seed=args.seed,
                                      noise_std_db=args.noise_db, tx_id=args.tx_id)
    print(f"set_id   : {mset.set_id}")
    print(f"kind     : {mset.kind.upper()} - {mset.description}")
    print(f"values   : {len(ms)} at {mset.provenance['ratio_of_eligible_cells']:.2%} of "
          f"{mset.provenance['eligible_cells']} eligible cells, noise {args.noise_db} dB, seed {args.seed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
