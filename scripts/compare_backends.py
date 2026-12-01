#!/usr/bin/env python
"""M05 - Run the SAME simulation on the LLVM (CPU) and CUDA/OptiX (GPU) backends and compare.

A Mitsuba variant is fixed per process, so each backend runs in its own subprocess
(scripts/run_simulation.py). Results go to storage/simulations/... as usual, plus
storage/validation/backend_comparison_<timestamp>.json.

  python scripts/compare_backends.py [--building-id ID] [--samples N] [--max-depth D]

Exit: 0 compared, 3 CUDA unavailable (BLOCKED), 1 a run failed.
Note (Mitsuba docs): CUDA/OptiX through WSL2 is slower than native; do not use WSL timings as
performance data for publications.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.radio.metrics import compare_maps  # noqa: E402
from modules.radio.storage import load_simulation  # noqa: E402


def _run(backend: str, extra: list[str]) -> tuple[int, str | None, str]:
    cmd = [
        sys.executable,
        str(ROOT / "scripts" / "run_simulation.py"),
        "--backend",
        backend,
        *extra,
    ]
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    m = re.search(r"^simulation\s*:\s*(\S+)", p.stdout, re.M)
    return p.returncode, (m.group(1) if m else None), p.stdout + p.stderr


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--building-id")
    ap.add_argument("--samples", type=int)
    ap.add_argument("--max-depth", type=int)
    args = ap.parse_args(argv)
    extra: list[str] = []
    if args.building_id:
        extra += ["--building-id", args.building_id]
    if args.samples:
        extra += ["--samples", str(args.samples)]
    if args.max_depth is not None:
        extra += ["--max-depth", str(args.max_depth)]

    from modules.radio.probe import probe_backend

    cuda = probe_backend("cuda")
    if not cuda.ok:
        print(f"BLOCKED: CUDA/OptiX backend unavailable: {cuda.detail}")
        print("run: bash scripts/setup_optix_wsl.sh")
        return 3
    results = {}
    for backend in ("llvm", "cuda"):
        code, sim_id, log = _run(backend, extra)
        print(log)
        if code != 0 or not sim_id:
            print(f"FAIL: {backend} run failed (exit {code})")
            return 1
        results[backend] = sim_id
    rec_l, arr_l = load_simulation(ROOT / "storage", results["llvm"])
    rec_c, arr_c = load_simulation(ROOT / "storage", results["cuda"])
    region = arr_l["indoor"] & ~arr_l["obstacle"]
    cmp = compare_maps(arr_l["path_gain"], arr_c["path_gain"], region)
    cmp.update(
        {
            "llvm": {
                "simulation_id": rec_l.simulation_id,
                "variant": rec_l.variant,
                "solver_seconds": rec_l.solver_seconds,
            },
            "cuda": {
                "simulation_id": rec_c.simulation_id,
                "variant": rec_c.variant,
                "solver_seconds": rec_c.solver_seconds,
            },
            "same_scene": rec_l.scene_id == rec_c.scene_id,
            "same_ray_tracing": rec_l.ray_tracing == rec_c.ray_tracing,
            "note": "Monte-Carlo ray sampling differs between backends; compare statistics, not bit equality. "
            "WSL2 timings are not representative of native performance.",
        }
    )
    out = (
        ROOT
        / "storage"
        / "validation"
        / f"backend_comparison_{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(cmp, indent=2), encoding="utf-8")
    print(json.dumps(cmp, indent=2))
    print(f"saved: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
