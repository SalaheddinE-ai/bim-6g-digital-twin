#!/usr/bin/env python
"""M04 - Build a Sionna RT radio scene from M02 geometry.

Examples
--------
  # building id auto-detected when storage/geometry/ holds a single building
  python scripts/build_scene.py
  python scripts/build_scene.py --building-id bld_050081f9f7a6 --config configs/scene.yaml
  # also load the scene in Sionna RT (acceptance check) and run a small preview radio map
  python scripts/build_scene.py --load-sionna --preview

Exit codes: 0 scene VALID (and Sionna load OK if requested), 1 INVALID / load failed,
            2 usage error, 3 Sionna requested but not importable (BLOCKED).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.scene.builder import SceneBuilder, load_config


def _detect_building(storage: Path) -> str:
    gdir = storage / "geometry"
    ids = sorted(p.name for p in gdir.iterdir() if p.is_dir()) if gdir.is_dir() else []
    if len(ids) == 1:
        return ids[0]
    if not ids:
        sys.exit(f"error: no building under {gdir} - run scripts/build_geometry.py <file.ifc> first")
    sys.exit("error: several buildings found, pass --building-id one of: " + ", ".join(ids))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--building-id", help="e.g. bld_050081f9f7a6 (default: auto-detect)")
    ap.add_argument("--config", default=str(ROOT / "configs" / "scene.yaml"))
    ap.add_argument("--storage", default=str(ROOT / "storage"))
    ap.add_argument("--load-sionna", action="store_true", help="load the scene in Sionna RT and verify it")
    ap.add_argument("--preview", action="store_true", help="with --load-sionna: small RadioMapSolver smoke test")
    ap.add_argument("--backend", choices=["auto", "cuda", "llvm"], default=None,
                    help="Mitsuba backend (default: radio.backend from configs/default.yaml)")
    ap.add_argument("--preview-samples", type=int, default=200_000)
    ap.add_argument("--preview-depth", type=int, default=3)
    args = ap.parse_args(argv)

    storage = Path(args.storage)
    building_id = args.building_id or _detect_building(storage)
    cfg = load_config(args.config)

    t0 = time.perf_counter()
    res = SceneBuilder(storage_root=storage, project_root=ROOT).build(building_id, cfg)
    m = res.manifest
    n_err = sum(i.severity == "ERROR" for i in m.issues)
    n_warn = sum(i.severity == "WARNING" for i in m.issues)
    by_type: dict[str, int] = {}
    for o in m.objects:
        by_type[o.ifc_type] = by_type.get(o.ifc_type, 0) + 1

    print(f"building_id : {building_id}")
    print(f"scene_id    : {m.scene_id}")
    print(f"status      : {m.status}  ({n_err} errors, {n_warn} warnings)")
    print(f"objects     : {len(m.objects)}  {by_type}")
    print(f"triangles   : {sum(o.n_triangles for o in m.objects):,}")
    print("materials   : " + ", ".join(f"{r.material_id}({r.n_objects})" for r in m.radio_materials))
    print(f"bbox (m)    : {tuple(round(v, 2) for v in m.bbox_min)} -> {tuple(round(v, 2) for v in m.bbox_max)}")
    g = m.receiver_grid
    print(f"rx grid     : {g.n_cells_x} x {g.n_cells_y} cells @ {g.cell_size[0]} m, z = {g.z_m} m")
    print("tx          : " + ", ".join(f"{t.id}@{t.position}" for t in m.transmitters))
    agg: dict[tuple[str, str], list] = {}
    for i in m.issues:
        if i.severity in ("ERROR", "WARNING"):
            agg.setdefault((i.severity, i.code), []).append(i)
    for (sev, code), lst in sorted(agg.items()):
        print(f"  {sev:7s} {code} x{len(lst)}: {lst[0].message}")
    print(f"built in    : {time.perf_counter() - t0:.1f}s")
    print(f"output      : {res.scene_dir}")
    if not res.ok:
        print("see validation_report.md for details")
        return 1

    if not args.load_sionna:
        print("sionna load : NOT RUN (use --load-sionna)")
        return 0

    from modules.scene.sionna_loader import (
        SionnaUnavailable,
        load_in_sionna,
        preview_radio_map,
    )

    try:
        scene, manifest, rep = load_in_sionna(res.scene_dir, backend=args.backend)
    except SionnaUnavailable as exc:
        print(f"sionna load : BLOCKED - {exc}")
        return 3
    (res.scene_dir / "sionna_load_report.json").write_text(json.dumps(rep.to_dict(), indent=2), encoding="utf-8")
    print(f"sionna load : {'PASS' if rep.ok else 'FAIL'}  variant={rep.variant} sionna-rt={rep.sionna_version} "
          f"objects={rep.loaded_objects}/{rep.expected_objects} in {rep.load_seconds}s")
    for e in rep.errors + [f"missing: {rep.missing_objects[:5]}"] * bool(rep.missing_objects) \
            + [f"material mismatch: {rep.material_mismatches[:5]}"] * bool(rep.material_mismatches):
        print(f"  {e}")
    if not rep.ok:
        return 1
    if args.preview:
        meta = preview_radio_map(scene, manifest, res.scene_dir, args.preview_samples, args.preview_depth)
        print(f"preview     : {meta['shape']} (expected {meta['expected_shape']}), "
              f"{meta['cells_with_signal']} cells with signal, "
              f"path gain {meta['path_gain_db_min']:.1f} .. {meta['path_gain_db_max']:.1f} dB, {meta['seconds']}s"
              if meta["cells_with_signal"] else f"preview     : no cell received signal ({meta['seconds']}s)")
        print(f"              {res.scene_dir / 'preview_radiomap.png'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
