#!/usr/bin/env python
"""M05 - Validate the radio model against analytic references (real Sionna RT runs).

  python scripts/validate_radio_model.py                 # 5 GHz, 1e7 samples, backend from settings
  python scripts/validate_radio_model.py --backend llvm --samples 2000000

Writes storage/validation/<timestamp>/radio_model_validation.{json,md}.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.radio.validation import (  # noqa: E402
    render_validation_md,
    run_validation,
    save_validation,
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--frequency-hz", type=float, default=5.0e9)
    ap.add_argument("--samples", type=int, default=10_000_000)
    ap.add_argument("--backend", choices=["auto", "cuda", "llvm"])
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    r = run_validation(args.frequency_hz, samples=args.samples, backend=args.backend)
    out = (
        Path(args.out)
        if args.out
        else ROOT / "storage" / "validation" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    )
    save_validation(r, out)
    print(render_validation_md(r))
    print(f"saved: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
