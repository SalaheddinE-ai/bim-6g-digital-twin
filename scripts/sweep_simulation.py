#!/usr/bin/env python
"""M05 - Sensitivity of a radio map to samples_per_tx and max_depth (baseline study).

Each combination is a normal, recorded simulation. Prints how many indoor cells are reached,
median best received power and solver time, to separate Monte-Carlo sampling limits from
depth (interaction-count) limits before any coverage figure is interpreted.

  python scripts/sweep_simulation.py                                   # latest scene
  python scripts/sweep_simulation.py --samples 1e6 1e7 --depths 5 8 12 --backend llvm

The last column is the change in coverage(>=-82 dBm) versus the previous (smaller) sample count at
the same depth: a run is considered converged when it stays below ~1 percentage point.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.radio.engine import SimulationEngine  # noqa: E402
from modules.radio.schemas import SimulationSettings  # noqa: E402
from modules.scene.sionna_loader import SionnaUnavailable  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--building-id")
    ap.add_argument("--scene-id")
    ap.add_argument("--samples", type=float, nargs="+", default=[1e7, 3e7, 1e8])
    ap.add_argument("--depths", type=int, nargs="+", default=[8, 12])
    ap.add_argument("--backend", choices=["auto", "cuda", "llvm"])
    args = ap.parse_args(argv)
    storage = ROOT / "storage"
    bid = args.building_id or sorted(p.name for p in (storage / "scenes").iterdir() if p.is_dir())[0]
    eng = SimulationEngine(storage)
    rows = []
    print(f"{'samples':>12} {'depth':>5} {'indoor reached':>15} {'median Prx':>11} {'>=-82 dBm':>10} {'solver s':>9} {'d cov':>7}  simulation")
    prev: dict[int, float] = {}
    for n in args.samples:
        for depth in args.depths:
            s = SimulationSettings(backend=args.backend,
                                   ray_tracing={"samples_per_tx": int(n), "max_depth": depth})
            try:
                r = eng.run(bid, args.scene_id, s).record
            except SionnaUnavailable as exc:
                print(f"BLOCKED: Sionna RT not usable - {exc}")
                return 3
            if r.status != "COMPLETED":
                print(f"{int(n):>12,} {depth:>5} FAILED {r.error}")
                continue
            sm = r.summary
            med = sm.best_received_power_dbm.median
            cov = sm.coverage_fraction.get("-82")
            rows.append({"samples_per_tx": int(n), "max_depth": depth, "simulation_id": r.simulation_id,
                         "indoor_signal_fraction": sm.indoor_signal_fraction, "median_best_prx_dbm": med,
                         "coverage_-82": cov, "solver_seconds": r.solver_seconds, "variant": r.variant})
            change_pt = None if depth not in prev else 100.0 * ((cov or 0.0) - prev[depth])
            prev[depth] = cov or 0.0
            rows[-1]["coverage_-82_change_pt"] = None if change_pt is None else round(change_pt, 3)
            delta = "" if change_pt is None else f"{change_pt:+.1f}pt"
            print(f"{int(n):>12,} {depth:>5} {sm.indoor_signal_fraction:>14.1%} "
                  f"{(f'{med:.1f}' if med is not None else '-'):>11} {(cov or 0):>9.1%} {r.solver_seconds:>9.2f} "
                  f"{delta:>7}  {r.simulation_id}")
    out = storage / "validation" / f"sweep_{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"building_id": bid, "scene_id": args.scene_id, "rows": rows}, indent=2))
    print(f"saved: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
