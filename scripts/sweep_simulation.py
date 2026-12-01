#!/usr/bin/env python
"""M05 - Sensitivity of a radio map to samples_per_tx, max_depth and repeats (convergence study).

Each combination is a normal, recorded simulation. Prints the share of indoor cells reached, the
median best received power, coverage (>= -82 dBm), solver time, the change of coverage versus the
previous (smaller) sample count at the same depth, and - with --repeats >= 2 - the Monte-Carlo
interval of that coverage (surely..possibly covered, +-2 standard errors).

  python scripts/sweep_simulation.py                                   # latest scene
  python scripts/sweep_simulation.py --samples 1e6 1e7 --depths 5 8 12 --backend llvm
  python scripts/sweep_simulation.py --samples 1e8 --depths 12 16 20 --repeats 3

A setting is considered converged when the change stays below ~1 percentage point AND the
interval is narrower than the effect you want to report.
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
    ap.add_argument("--repeats", type=int, default=1, help="seeds averaged per point (>= 3: uncertainty)")
    ap.add_argument("--backend", choices=["auto", "cuda", "llvm"])
    args = ap.parse_args(argv)
    storage = ROOT / "storage"
    bid = args.building_id or sorted(p.name for p in (storage / "scenes").iterdir() if p.is_dir())[0]
    eng = SimulationEngine(storage)
    rows: list[dict] = []
    prev: dict[int, float] = {}
    print(f"{'samples':>12} {'depth':>5} {'rep':>3} {'indoor reached':>15} {'median Prx':>11} "
          f"{'>=-82 dBm':>10} {'solver s':>9} {'d cov':>7} {'interval +-2SE':>15}  simulation")
    for n in args.samples:
        for depth in args.depths:
            s = SimulationSettings(backend=args.backend, repeats=args.repeats,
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
            cov = sm.coverage_fraction.get("-82") or 0.0
            change_pt = None if depth not in prev else 100.0 * (cov - prev[depth])
            prev[depth] = cov
            ivl = sm.coverage_interval.get("-82")
            rows.append({
                "samples_per_tx": int(n), "max_depth": depth, "repeats": sm.repeats,
                "simulation_id": r.simulation_id, "indoor_signal_fraction": sm.indoor_signal_fraction,
                "median_best_prx_dbm": med, "coverage_-82": cov,
                "coverage_-82_change_pt": None if change_pt is None else round(change_pt, 3),
                "coverage_-82_interval": ivl, "sem_db_median": sm.sem_db_median,
                "solver_seconds": r.solver_seconds, "variant": r.variant,
            })
            delta = "" if change_pt is None else f"{change_pt:+.1f}pt"
            iv = f"{ivl[0]:.1%}..{ivl[1]:.1%}" if ivl else "-"
            medtxt = f"{med:.1f}" if med is not None else "-"
            print(f"{int(n):>12,} {depth:>5} {sm.repeats:>3} {sm.indoor_signal_fraction:>14.1%} {medtxt:>11} "
                  f"{cov:>9.1%} {r.solver_seconds:>9.2f} {delta:>7} {iv:>15}  {r.simulation_id}")
    out = storage / "validation" / f"sweep_{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"building_id": bid, "scene_id": args.scene_id, "rows": rows}, indent=2))
    print(f"saved: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
