#!/usr/bin/env python
"""M05 - Run a Sionna RT radio-map simulation on an M04 scene.

Examples
--------
  python scripts/run_simulation.py                                  # latest scene, configs/simulation.yaml
  python scripts/run_simulation.py --samples 2000000 --max-depth 6 --backend llvm
  python scripts/run_simulation.py --reproduce sim_20261201T120000000000_ab12cd34

Exit codes: 0 COMPLETED, 1 FAILED, 2 usage/scene error, 3 Sionna not usable (BLOCKED).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.radio.engine import SimulationEngine, SimulationError  # noqa: E402
from modules.radio.schemas import SimulationSettings  # noqa: E402
from modules.scene.sionna_loader import SionnaUnavailable  # noqa: E402


def _detect_building(storage: Path) -> str:
    ids = (
        sorted(p.name for p in (storage / "scenes").iterdir() if p.is_dir())
        if (storage / "scenes").is_dir()
        else []
    )
    if len(ids) == 1:
        return ids[0]
    sys.exit(
        "error: pass --building-id (found: "
        + (", ".join(ids) or "no scenes - run scripts/build_scene.py")
        + ")"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--building-id")
    ap.add_argument("--scene-id", help="default: most recent scene of the building")
    ap.add_argument("--config", default=str(ROOT / "configs" / "simulation.yaml"))
    ap.add_argument("--storage", default=str(ROOT / "storage"))
    ap.add_argument("--backend", choices=["auto", "cuda", "llvm"])
    ap.add_argument("--samples", type=int, help="override samples_per_tx")
    ap.add_argument("--max-depth", type=int, help="override max_depth")
    ap.add_argument(
        "--repeats", type=int, help="independent seeds averaged (>= 3 gives an uncertainty)"
    )
    ap.add_argument("--reproduce", metavar="SIM_ID", help="re-run a stored simulation and compare")
    args = ap.parse_args(argv)
    storage = Path(args.storage)
    eng = SimulationEngine(storage)
    try:
        if args.reproduce:
            res, cmp = eng.reproduce(args.reproduce)
            print(json.dumps(cmp, indent=2))
        else:
            data = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) or {}
            if args.backend:
                data["backend"] = args.backend
            rt = data.setdefault("ray_tracing", {}) or {}
            if args.samples:
                rt["samples_per_tx"] = args.samples
            if args.max_depth is not None:
                rt["max_depth"] = args.max_depth
            data["ray_tracing"] = rt
            if args.repeats:
                data["repeats"] = args.repeats
            settings = SimulationSettings.model_validate(data)
            res = eng.run(args.building_id or _detect_building(storage), args.scene_id, settings)
    except SionnaUnavailable as exc:
        print(f"BLOCKED: Sionna RT not usable - {exc}")
        return 3
    except (SimulationError, FileNotFoundError) as exc:
        print(f"error: {exc}")
        return 2
    r = res.record
    print(
        f"simulation  : {r.simulation_id}  status={r.status}"
        + (f"  error={r.error}" if r.error else "")
    )
    print(
        f"scene       : {r.scene_id}  ({r.building_id}/{r.scenario_id})  {r.frequency_hz / 1e9:g} GHz"
    )
    print(
        f"backend     : requested={r.backend_requested} -> {r.variant}  sionna-rt={r.software.get('sionna-rt')}"
    )
    rt = r.ray_tracing
    print(
        f"ray tracing : depth={rt.max_depth} samples={rt.samples_per_tx:,} refraction={rt.refraction} "
        f"specular={rt.specular_reflection} diffraction={rt.diffraction}  solver {r.solver_seconds}s"
    )
    if r.summary:
        s = r.summary
        b = s.best_received_power_dbm
        print(
            f"indoor      : {s.indoor_cells} cells, {s.indoor_cells_with_signal} with signal "
            f"({s.indoor_signal_fraction:.1%})"
        )
        if b.n:
            print(f"best Prx    : median {b.median:.1f} dBm (p10 {b.p10:.1f}, p90 {b.p90:.1f})")
        cells = []
        for k, v in s.coverage_fraction.items():
            iv = s.coverage_interval.get(k)
            cells.append(f">= {k} dBm: {v:.1%}" + (f" [{iv[0]:.1%}..{iv[1]:.1%}]" if iv else ""))
        print("coverage    : " + ", ".join(cells))
        if s.repeats > 1 and s.sem_db_median is not None:
            print(
                f"uncertainty : {s.repeats} repeats (seeds {r.seeds}); standard error of best Prx median "
                f"{s.sem_db_median:.3f} dB, p90 {s.sem_db_p90:.3f} dB; [..] = surely..possibly covered (+-2 SE)"
            )
    for i in r.issues:
        print(f"  {i.severity:7s} {i.code}: {i.message}")
    print(f"output      : {res.sim_dir}")
    return 0 if res.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
