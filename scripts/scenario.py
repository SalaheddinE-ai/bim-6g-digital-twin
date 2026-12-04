#!/usr/bin/env python
"""M07 - Scenario management CLI (versioned building modifications; never touches M02 / existing scenarios).

Examples
--------
  python scripts/scenario.py baseline
  python scripts/scenario.py find --class IfcDoor --near 11.68,25.85,2.5 --storey "01 - Entry Level"
  python scripts/scenario.py create --name "lobby door open" --open-door 2UMN_OQKrAshZl3dHPulEv
  python scripts/scenario.py create --name "lobby split" --add-partition 7.8,21,16.2,21 --storey "01 - Entry Level"
  python scripts/scenario.py create --name "..." --ops-file configs/scenarios/lobby_partition.yaml --dry-run
  python scripts/scenario.py create --parent <scenario_id> --name "door closed again" --close-door <door id>
  python scripts/scenario.py list | show <id> | diff <a> <b> | verify <id> | select <id>

Coordinates are in the M02 mesh frame (same as configs/scene.yaml). Exit codes: 0 OK, 1 rejected/invalid,
2 usage or storage error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.scenarios.manager import (  # noqa: E402
    ScenarioError,
    ScenarioManager,
    ScenarioValidationError,
)


def _detect_building(storage: Path) -> str:
    ids = (
        sorted(p.name for p in (storage / "geometry").iterdir() if p.is_dir())
        if (storage / "geometry").is_dir()
        else []
    )
    if len(ids) == 1:
        return ids[0]
    sys.exit("error: pass --building-id (found: " + (", ".join(ids) or "no M02 geometry") + ")")


def _floats(s: str, n: int) -> list[float]:
    v = [float(x) for x in s.split(",")]
    if len(v) != n:
        raise argparse.ArgumentTypeError(f"expected {n} comma-separated numbers, got {s!r}")
    return v


def _mods(a) -> list[dict]:
    mods: list[dict] = []
    if a.ops_file:
        doc = yaml.safe_load(Path(a.ops_file).read_text(encoding="utf-8")) or {}
        mods += list(doc.get("modifications", []))
        a.name = a.name or doc.get("name")
        a.description = a.description or doc.get("description", "")
        a.parent = a.parent or doc.get("parent")
    for d in a.open_door or []:
        mods.append({"op": "set_door_state", "door_id": d, "state": "open"})
    for d in a.close_door or []:
        mods.append({"op": "set_door_state", "door_id": d, "state": "closed"})
    for p in a.add_partition or []:
        x0, y0, x1, y1 = _floats(p, 4)
        op = {
            "op": "add_partition",
            "start_xy": [x0, y0],
            "end_xy": [x1, y1],
            "thickness_m": a.thickness,
            "material_class": a.material,
        }
        for k, v in (("storey", a.storey), ("base_z_m", a.base_z), ("height_m", a.height)):
            if v is not None:
                op[k] = v
        mods.append(op)
    for w in a.remove_partition or []:
        mods.append(
            {
                "op": "remove_partition",
                "element_id": w,
                "allow_load_bearing": a.allow_load_bearing,
                "remove_hosted": a.remove_hosted,
            }
        )
    return mods


def _print_issues(issues) -> None:
    for i in issues:
        loc = f" [{i.element_id}]" if i.element_id else ""
        op = f" (op {i.op_index})" if i.op_index is not None else ""
        print(f"  {i.severity:7s} {i.code}{op}{loc}: {i.message}")


def _summary(r, m: ScenarioManager | None = None) -> None:
    print(f"scenario    : {r.scenario_id}  v{r.version}  parent={r.parent_scenario_id}  '{r.name}'")
    print(
        f"geometry    : {r.geometry_version} (sha256 {r.geometry_sha256[:16]}...)  created {r.created_utc}"
    )
    if r.modified_element_ids:
        print(
            f"changes     : added {r.added_element_ids}  removed {r.removed_element_ids}  "
            f"restored {r.restored_element_ids}"
        )
    print(
        f"cumulative  : open doors {r.open_doors}  added {r.lineage_added_element_ids}  "
        f"removed {r.lineage_removed_element_ids}"
    )
    for a in r.modifications:
        print(f"  op {a.index}: {a.modification.model_dump(exclude_defaults=False)}")
        if a.details:
            print(f"        -> {json.dumps(a.details, default=str)}")
    _print_issues(r.issues)
    if m is not None:
        sims = m.simulations(r.building_id, r.scenario_id)
        print(f"simulations : {[s['simulation_id'] for s in sims] or 'none'}")


def _find(m: ScenarioManager, bid: str, a) -> int:
    bim_p = m.storage_root / "bim" / bid / "building.json"
    bim = json.loads(bim_p.read_text(encoding="utf-8")) if bim_p.is_file() else {"elements": []}
    names = {e.get("global_id"): e for e in bim["elements"]}
    geo = json.loads(
        (m.geometry_dir(bid, a.scenario or "baseline") / "geometry.json").read_text("utf-8")
    )
    near = _floats(a.near, 3) if a.near else None
    rows = []
    for r in geo["meshes"]:
        if a.ifc_class and r["ifc_class"] != a.ifc_class:
            continue
        e = names.get(r["global_id"], {})
        sp = e.get("spatial") or {}
        if a.storey and a.storey not in (sp.get("storey_name"), sp.get("storey_global_id")):
            continue
        if a.name_contains and a.name_contains.lower() not in (e.get("name") or "").lower():
            continue
        if not r.get("bbox_min_m"):
            continue
        c = [(lo + hi) / 2 for lo, hi in zip(r["bbox_min_m"], r["bbox_max_m"], strict=True)]
        dist = sum((x - y) ** 2 for x, y in zip(c, near, strict=True)) ** 0.5 if near else 0.0
        rows.append(
            (
                dist,
                r["global_id"],
                r["ifc_class"],
                (e.get("name") or "")[:48],
                sp.get("storey_name"),
                "in scene"
                if r["include_in_radio_scene"]
                else (r.get("excluded_reason") or "excluded"),
                [round(x, 2) for x in c],
            )
        )
    rows.sort()
    for d, gid, cls, name, storey, state, c in rows[: a.limit]:
        print(
            f"{gid}  {cls:14s} {state:26s} {storey or '-':18s} centre {c}"
            + (f"  {d:6.2f} m" if near else "")
            + f"  {name}"
        )
    print(f"({len(rows)} match(es), {min(len(rows), a.limit)} shown)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--building-id")
    ap.add_argument("--storage", default=str(ROOT / "storage"))
    ap.add_argument("--radio-materials", default=str(ROOT / "configs" / "radio_materials.yaml"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("baseline", help="snapshot the M02 geometry as scenario 'baseline' (once)")
    c = sub.add_parser("create", help="create a child scenario")
    c.add_argument("--parent")
    c.add_argument("--name")
    c.add_argument("--description", default="")
    c.add_argument("--ops-file", help="YAML with name/parent/description/modifications")
    c.add_argument("--open-door", action="append", metavar="DOOR_ID")
    c.add_argument("--close-door", action="append", metavar="DOOR_ID")
    c.add_argument("--add-partition", action="append", metavar="X0,Y0,X1,Y1")
    c.add_argument("--remove-partition", action="append", metavar="WALL_ID")
    c.add_argument("--thickness", type=float, default=0.10)
    c.add_argument("--material", default="plasterboard")
    c.add_argument("--storey")
    c.add_argument("--base-z", type=float)
    c.add_argument("--height", type=float)
    c.add_argument("--allow-load-bearing", action="store_true")
    c.add_argument("--remove-hosted", action="store_true")
    c.add_argument("--dry-run", action="store_true", help="validate only, store nothing")
    sub.add_parser("list")
    for name in ("show", "verify", "select"):
        sub.add_parser(name).add_argument("scenario")
    d = sub.add_parser("diff")
    d.add_argument("a")
    d.add_argument("b")
    f = sub.add_parser("find", help="list elements (e.g. doors near the AP) to pick ids")
    f.add_argument("--class", dest="ifc_class", default="IfcDoor")
    f.add_argument("--storey")
    f.add_argument("--near", metavar="X,Y,Z")
    f.add_argument("--name-contains")
    f.add_argument("--scenario", help="look in this scenario's geometry (default baseline)")
    f.add_argument("--limit", type=int, default=15)
    a = ap.parse_args(argv)

    storage = Path(a.storage)
    bid = a.building_id or _detect_building(storage)
    m = ScenarioManager(storage, ROOT, a.radio_materials)
    try:
        if a.cmd == "baseline":
            _summary(m.ensure_baseline(bid), m)
        elif a.cmd == "create":
            m.ensure_baseline(bid)
            mods = _mods(a)
            parent = a.parent or "baseline"
            if a.dry_run:
                issues = m.validate(bid, parent, mods)
                _print_issues(issues)
                bad = any(i.severity == "ERROR" for i in issues)
                print("dry run: " + ("REJECTED" if bad else "VALID") + " - nothing stored")
                return 1 if bad else 0
            if not a.name:
                ap.error("--name is required (or name: in --ops-file)")
            _summary(m.create(bid, parent, mods, a.name, a.description), m)
        elif a.cmd == "list":
            for r in m.list(bid):
                print(
                    f"{r.scenario_id:40s} v{r.version}  parent={str(r.parent_scenario_id):40s} "
                    f"{r.geometry_version}  {r.name}"
                )
            print(f"active: {m.active(bid)}")
        elif a.cmd == "show":
            _summary(m.load(bid, a.scenario), m)
        elif a.cmd == "verify":
            m.load(bid, a.scenario)  # integrity (hashes of every file)
            r = m.reproduce(bid, a.scenario)
            print(json.dumps({"integrity": "PASS", **r}, indent=2))
            return 0 if r["reproduced"] else 1
        elif a.cmd == "select":
            print(json.dumps(m.select(bid, a.scenario), indent=2))
        elif a.cmd == "diff":
            print(m.diff(bid, a.a, a.b).model_dump_json(indent=2))
        elif a.cmd == "find":
            return _find(m, bid, a)
    except ScenarioValidationError as exc:
        print("REJECTED - nothing stored:")
        _print_issues(exc.issues)
        return 1
    except (ScenarioError, FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
