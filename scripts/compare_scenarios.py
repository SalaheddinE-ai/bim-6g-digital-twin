#!/usr/bin/env python
"""M07 - Before/after radio comparison of two scenarios (real Sionna RT through M04 + M05).

Builds the M04 scene of each scenario (the AFTER grid is pinned to the BEFORE grid), runs both M05
simulations in ONE process with identical settings (same backend variant, seeds, ray tracing), then
compares the radio maps. Existing simulations can be reused with --before-sim / --after-sim; they must
pass the same compatibility checks.

Examples
--------
  python scripts/compare_scenarios.py --after <scenario_id>
  python scripts/compare_scenarios.py --after <id> --repeats 5 --backend cuda
  python scripts/compare_scenarios.py --after <id> --before-sim sim_20261202T160428027006_928b4d53

Exit codes: 0 OK, 1 simulation failed / comparison refused, 2 usage or scene error, 3 BLOCKED (no Sionna).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.radio import storage as rst  # noqa: E402
from modules.radio.engine import SimulationEngine, SimulationError  # noqa: E402
from modules.radio.schemas import SimulationSettings  # noqa: E402
from modules.scenarios.compare import (  # noqa: E402
    ScenarioComparisonError,
    compare_simulations,
    space_label,
)
from modules.scenarios.manager import ScenarioError, ScenarioManager  # noqa: E402
from modules.scene.builder import load_config  # noqa: E402
from modules.scene.sionna_loader import SionnaUnavailable  # noqa: E402


def _settings(a) -> SimulationSettings:
    data = yaml.safe_load(Path(a.sim_config).read_text(encoding="utf-8")) or {}
    if a.backend:
        data["backend"] = a.backend
    rt = data.setdefault("ray_tracing", {}) or {}
    if a.samples:
        rt["samples_per_tx"] = a.samples
    if a.max_depth is not None:
        rt["max_depth"] = a.max_depth
    data["ray_tracing"] = rt
    if a.seed is not None:
        rt["seed"] = a.seed
    if a.repeats:
        data["repeats"] = a.repeats
    return SimulationSettings.model_validate(data)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--building-id")
    ap.add_argument("--storage", default=str(ROOT / "storage"))
    ap.add_argument("--before", default="baseline", help="scenario id (default baseline)")
    ap.add_argument("--after", required=True, help="scenario id")
    ap.add_argument("--scene-config", default=str(ROOT / "configs" / "scene.yaml"))
    ap.add_argument("--sim-config", default=str(ROOT / "configs" / "simulation.yaml"))
    ap.add_argument("--backend", choices=["auto", "cuda", "llvm"])
    ap.add_argument("--samples", type=int)
    ap.add_argument("--max-depth", type=int)
    ap.add_argument("--repeats", type=int)
    ap.add_argument(
        "--seed", type=int, help="first seed (repeats use seed, seed+1, ...); same for both runs"
    )
    ap.add_argument(
        "--before-sim", help="reuse this simulation for BEFORE (checked for compatibility)"
    )
    ap.add_argument("--after-sim", help="reuse this simulation for AFTER")
    ap.add_argument("--min-change-db", type=float, default=1.0)
    a = ap.parse_args(argv)
    storage = Path(a.storage)
    if a.building_id:
        bid = a.building_id
    else:
        ids = (
            sorted(p.name for p in (storage / "scenarios").iterdir() if p.is_dir())
            if (storage / "scenarios").is_dir()
            else []
        )
        if len(ids) != 1:
            print(
                f"error: pass --building-id (scenario trees: {ids or 'none - run scripts/scenario.py baseline'})"
            )
            return 2
        bid = ids[0]
    m = ScenarioManager(storage, ROOT)
    try:
        cfg = load_config(a.scene_config)
        rb = m.load(bid, a.before)
        ra = m.load(bid, a.after)
        before_scene, _ = m.build_scene(bid, a.before, cfg)
        after_scene, pinned = m.build_scene(bid, a.after, cfg, before_scene.manifest.receiver_grid)
        for label, s in (("before", before_scene), ("after", after_scene)):
            print(
                f"scene {label:6s}: {s.manifest.scene_id}  scenario {s.manifest.scenario_id}  "
                f"{len(s.manifest.objects)} objects  status {s.manifest.status}"
            )
            if not s.ok:
                for i in s.manifest.issues:
                    if i.severity == "ERROR":
                        print(f"  ERROR {i.code}: {i.message}")
                return 2
        if pinned:
            print("grid        : AFTER receiver grid pinned to the BEFORE grid (footprint changed)")
        settings = _settings(a)
        eng = SimulationEngine(storage)
        ids = {}
        for label, reuse, scene in (
            ("before", a.before_sim, before_scene),
            ("after", a.after_sim, after_scene),
        ):
            if reuse:
                r, _ = rst.load_simulation(storage, reuse)
                if r.scene_id != scene.manifest.scene_id:
                    print(
                        f"error: {reuse} was run on scene {r.scene_id}, scenario {label} has "
                        f"{scene.manifest.scene_id}"
                    )
                    return 2
                ids[label] = reuse
                print(f"sim {label:7s}: reusing {reuse} ({r.variant})")
                continue
            res = eng.run(bid, scene.manifest.scene_id, settings)
            r = res.record
            print(
                f"sim {label:7s}: {r.simulation_id}  {r.status}  {r.variant}  solver {r.solver_seconds}s"
                + (f"  error={r.error}" if r.error else "")
            )
            if not res.ok:
                return 1
            ids[label] = r.simulation_id
        changes = {
            "before": {
                "scenario": rb.scenario_id,
                "open_doors": rb.open_doors,
                "added": rb.lineage_added_element_ids,
                "removed": rb.lineage_removed_element_ids,
            },
            "after": {
                "scenario": ra.scenario_id,
                "name": ra.name,
                "open_doors": ra.open_doors,
                "added": ra.lineage_added_element_ids,
                "removed": ra.lineage_removed_element_ids,
            },
            "diff": m.diff(bid, a.before, a.after).model_dump(
                include={"elements_only_in_a", "elements_only_in_b", "common_ancestor"}
            ),
        }
        rec, _, out = compare_simulations(
            storage, ids["before"], ids["after"], a.min_change_db, changes
        )
    except SionnaUnavailable as exc:
        print(f"BLOCKED: Sionna RT not usable - {exc}")
        return 3
    except ScenarioComparisonError as exc:
        print("comparison REFUSED:")
        for k, v in exc.failed.items():
            print(f"  FAIL {k}: {v}")
        return 1
    except (ScenarioError, SimulationError, FileNotFoundError) as exc:
        print(f"error: {exc}")
        return 2
    d = rec.delta_db
    f = lambda x: "n/a" if x is None else f"{x:+.2f}"  # noqa: E731
    print(f"\n{rec.data_kind}")
    print(
        f"comparison  : {rec.comparison_id}  ({rec.before.scenario_id} -> {rec.after.scenario_id}, "
        f"{rec.before.variant}, {rec.before.repeats} repeats)"
    )
    print(
        f"region      : {rec.region_cells} cells; signal in both {rec.cells_both_signal}, lost "
        f"{rec.cells_signal_lost}, gained {rec.cells_signal_gained}"
    )
    print(
        f"delta dB    : median {f(d.median)}  mean {f(d.mean)}  p5 {f(d.p5)}  p95 {f(d.p95)}  "
        f"min {f(d.min)}  max {f(d.max)}"
    )
    k = rec.significance_factor
    sig = (
        f"; |delta| > {k} SE in {rec.cells_significant} cells (SE median {rec.combined_se_db_median} dB, "
        f"Student t df {rec.significance_df})"
        if rec.uncertainty_available
        else ""
    )
    print(
        f"changed     : improved {rec.cells_improved} ({rec.cells_improved_still_uncovered} still below "
        f"every coverage threshold), degraded {rec.cells_degraded} (> max({rec.min_change_db} dB, "
        f"{k or 1} SE)){sig}"
    )
    if rec.changed_region_bbox:
        print(f"where       : bbox {rec.changed_region_bbox} (mesh frame)")
    print(
        "coverage    : "
        + ", ".join(
            f">= {k} dBm {rec.coverage_before[k]:.1%} -> {rec.coverage_after[k]:.1%} "
            f"({rec.coverage_change_points[k]:+.2f} pt)"
            for k in rec.coverage_before
        )
    )

    def line(s):
        sg = "" if s.significant_fraction is None else f", {s.significant_fraction:.0%} significant"
        return (
            f"  {space_label(s)[:30]:30s} {s.cells:5d} cells  median {f(s.median_db)} dB "
            f"(p10 {f(s.p10_db)}, p90 {f(s.p90_db)}{sg}; +{s.cells_improved}/-{s.cells_degraded})"
        )

    print("largest median change:")
    for s in rec.per_space[:8]:
        print(line(s))
    gains = sorted((s for s in rec.per_space if s.cells_improved), key=lambda s: -s.cells_improved)[
        :5
    ]
    if gains:
        print("most improved cells:")
        for s in gains:
            print(line(s))
    for n in rec.notes:
        print(f"  NOTE {n}")
    print(f"output      : {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
