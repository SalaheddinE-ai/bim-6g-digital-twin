"""IFC -> M01 ingest -> M02 geometry -> M03 spatial graph (saved under storage/spatial/).

python scripts/build_spatial.py tests/fixtures/real_ifc/BuildingBIMModel.ifc
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.config import load_settings  # noqa: E402
from modules.bim.ingest import ingest_ifc  # noqa: E402
from modules.geometry.pipeline import build_geometry  # noqa: E402
from modules.spatial.builder import build_spatial_graph  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("ifc", type=Path)
    ap.add_argument(
        "--storage", type=Path, default=None, help="default: settings paths.storage_dir"
    )
    args = ap.parse_args()
    settings = load_settings()
    storage = args.storage or settings.resolve_path(settings.paths.storage_dir)
    ing = ingest_ifc(args.ifc, storage)
    geo = build_geometry(
        ing.model, ing.ifc_path or args.ifc, storage_dir=storage, settings=settings.geometry
    )
    t0 = time.perf_counter()
    engine = build_spatial_graph(
        ing.model, geo.model, geo.meshes, settings=settings.spatial, geometry_dir=geo.geometry_dir
    )
    path = engine.save(storage)
    c = engine.graph.counts()
    print(f"building_id : {engine.building_id}")
    print(f"nodes       : {c['nodes']}")
    print("edges       :")
    for k, v in c["edges"].items():
        print(f"   {k:28s} {v}")
    print(f"issues      : {[(i.code, i.count) for i in engine.issues]}")
    print(f"built in    : {time.perf_counter() - t0:.1f}s (spatial step only)")
    print(f"output      : {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
