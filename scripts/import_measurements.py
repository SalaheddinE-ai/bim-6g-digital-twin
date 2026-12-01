#!/usr/bin/env python
"""M06 - Import a measurement CSV (columns x_m, y_m, z_m, rss_dbm [, uncertainty_db, timestamp, device]).

  python scripts/import_measurements.py survey.csv --building-id bld_x --tx-id AP_001 --source "walk 2026-12-01" \\
      [--kind real] [--frequency-hz 5e9]

Coordinates must be in the M02 mesh frame (metres). --kind simulated for values that did not come from a device.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.measurements.store import MeasurementError, import_csv  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv")
    ap.add_argument("--building-id", required=True)
    ap.add_argument("--tx-id", required=True)
    ap.add_argument("--source", required=True, help="device / campaign description")
    ap.add_argument("--kind", choices=["real", "simulated"], default="real")
    ap.add_argument("--frequency-hz", type=float, default=5.0e9)
    ap.add_argument("--description", default="")
    args = ap.parse_args(argv)
    try:
        mset, d = import_csv(ROOT / "storage", args.csv, building_id=args.building_id, kind=args.kind,
                             source=args.source, tx_id=args.tx_id, frequency_hz=args.frequency_hz,
                             description=args.description)
    except MeasurementError as exc:
        print(f"error: {exc}")
        return 2
    print(f"set_id   : {mset.set_id}  ({mset.kind.upper()})")
    print(f"rows     : {mset.n_rows} read, {mset.n_accepted} accepted, {mset.n_rejected} rejected")
    for r in mset.rejected[:10]:
        print(f"  rejected row {r.row}: {r.reason}")
    print(f"stored   : {d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
