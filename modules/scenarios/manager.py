"""M07 ScenarioManager: baseline snapshot, child scenarios, lineage, integrity, reproduction, scenes.

Storage (never modifies storage/geometry/<id> nor an existing scenario):
    storage/scenarios/<building_id>/
        <scenario_id>/scenario.json + geometry/{geometry.json, meshes/*.ply}
        active.json          the selected scenario (rollback = select another version); history kept

Scenario creation is atomic: everything is written into a temporary directory next to the target and
renamed only when every operation validated without ERROR.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from pydantic import TypeAdapter

from modules.geometry.schemas import GeometryModel
from modules.scene import materials as scene_materials
from modules.scene.geometry_loader import geometry_dir as m02_geometry_dir
from modules.scene.storeys import load_storeys

from .geometry_ops import OpContext, apply_modifications, radio_scene_ids
from .schemas import (
    BASELINE_ID,
    AppliedModification,
    Modification,
    ScenarioDiff,
    ScenarioIssue,
    ScenarioRecord,
)

RECORD = "scenario.json"
GEOMETRY = "geometry"
_MODS = TypeAdapter(list[Modification])


class ScenarioError(RuntimeError):
    pass


class ScenarioNotFound(ScenarioError):
    pass


class ScenarioIntegrityError(ScenarioError):
    pass


class BaselineSourceChanged(ScenarioError):
    pass


class ScenarioValidationError(ScenarioError):
    def __init__(self, issues: list[ScenarioIssue]):
        self.issues = issues
        errs = [i for i in issues if i.severity == "ERROR"]
        super().__init__("; ".join(f"{i.code}: {i.message}" for i in errs) or "invalid scenario")


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def geometry_sha256(gdir: Path) -> str:
    """Geometry version: geometry.json bytes + every mesh file it references (path + content)."""
    gjson = gdir / "geometry.json"
    h = hashlib.sha256()
    h.update(b"geometry.json\0" + bytes.fromhex(_sha_file(gjson)))
    doc = json.loads(gjson.read_text(encoding="utf-8"))
    files = sorted({m["mesh_file"] for m in doc.get("meshes", []) if m.get("mesh_file")})
    for rel in files:
        p = gdir / rel
        h.update(
            rel.encode() + b"\0" + (bytes.fromhex(_sha_file(p)) if p.is_file() else b"MISSING")
        )
    return h.hexdigest()


def _files_sha(sdir: Path) -> dict[str, str]:
    g = sdir / GEOMETRY
    return {
        p.relative_to(sdir).as_posix(): _sha_file(p) for p in sorted(g.rglob("*")) if p.is_file()
    }


def operations_sha256(parent_geometry_sha: str | None, mods: list) -> str:
    canon = json.dumps([m.model_dump(mode="json") for m in mods], sort_keys=True)
    return hashlib.sha256(f"{parent_geometry_sha}|{canon}".encode()).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _copy_geometry(src: Path, dst: Path) -> None:
    """geometry.json + meshes/ only (byte copies; never hard links: an M02 rebuild rewrites files)."""
    dst.mkdir(parents=True)
    shutil.copyfile(src / "geometry.json", dst / "geometry.json")
    if (src / "meshes").is_dir():
        shutil.copytree(src / "meshes", dst / "meshes")


class ScenarioManager:
    def __init__(
        self,
        storage_root: str | Path = "storage",
        project_root: str | Path = ".",
        radio_materials_file: str | Path = "configs/radio_materials.yaml",
    ):
        self.storage_root = Path(storage_root)
        self.project_root = Path(project_root)
        p = Path(radio_materials_file)
        self.radio_materials_file = p if p.is_absolute() else self.project_root / p

    # ------------------------------------------------------------------ paths
    def root(self, building_id: str) -> Path:
        return self.storage_root / "scenarios" / building_id

    def scenario_dir(self, building_id: str, scenario_id: str) -> Path:
        return self.root(building_id) / scenario_id

    def geometry_dir(self, building_id: str, scenario_id: str) -> Path:
        return self.scenario_dir(building_id, scenario_id) / GEOMETRY

    # ------------------------------------------------------------------ baseline
    def ensure_baseline(self, building_id: str) -> ScenarioRecord:
        """Snapshot the M02 export as scenario `baseline` (once). Refuses to continue silently when
        the M02 export changed after the snapshot (BaselineSourceChanged)."""
        src = m02_geometry_dir(self.storage_root, building_id)
        if not (src / "geometry.json").is_file():
            raise ScenarioError(
                f"no M02 geometry for {building_id} at {src} (run scripts/build_geometry.py)"
            )
        src_sha = geometry_sha256(src)
        target = self.scenario_dir(building_id, BASELINE_ID)
        if (target / RECORD).is_file():
            rec = self.load(building_id, BASELINE_ID)
            if rec.source_geometry_sha256 != src_sha:
                raise BaselineSourceChanged(
                    f"M02 geometry of {building_id} changed since the baseline snapshot "
                    f"({rec.source_geometry_sha256[:12]} -> {src_sha[:12]}). Scenarios stay bound to the "
                    "snapshot; archive storage/scenarios/<id> to start a new scenario tree."
                )
            return rec
        tmp = self._tmp(building_id)
        try:
            _copy_geometry(src, tmp / GEOMETRY)
            gsha = geometry_sha256(tmp / GEOMETRY)
            if gsha != src_sha:
                raise ScenarioIntegrityError(
                    "baseline snapshot differs from its M02 source after copying"
                )
            rec = ScenarioRecord(
                scenario_id=BASELINE_ID,
                building_id=building_id,
                parent_scenario_id=None,
                version=0,
                name="baseline",
                description="M02 geometry as exported from the IFC (doors as modelled: closed)",
                created_utc=_now(),
                geometry_version="g" + gsha[:12],
                geometry_sha256=gsha,
                parent_geometry_sha256=None,
                source_geometry_sha256=src_sha,
                operations_sha256=operations_sha256(None, []),
                files_sha256=_files_sha(tmp),
                software=self._software(),
            )
            self._commit(tmp, target, rec)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return rec

    # ------------------------------------------------------------------ create
    def validate(
        self, building_id: str, parent_id: str, modifications: list
    ) -> list[ScenarioIssue]:
        """Dry run: issues the scenario would get; nothing is stored."""
        mods = _MODS.validate_python(
            [m if isinstance(m, dict) else m.model_dump() for m in modifications]
        )
        tmp = self._tmp(building_id)
        try:
            _, issues, _ = self._apply(building_id, parent_id, mods, tmp)
            return issues
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def create(
        self,
        building_id: str,
        parent_id: str,
        modifications: list,
        name: str,
        description: str = "",
    ) -> ScenarioRecord:
        mods = _MODS.validate_python(
            [m if isinstance(m, dict) else m.model_dump() for m in modifications]
        )
        if not mods:
            raise ScenarioValidationError(
                [
                    ScenarioIssue(
                        severity="ERROR",
                        code="NO_MODIFICATION",
                        message="a child scenario needs >= 1 modification",
                    )
                ]
            )
        parent = self.load(building_id, parent_id)
        tmp = self._tmp(building_id)
        try:
            applied, issues, gsha = self._apply(building_id, parent_id, mods, tmp)
            if any(i.severity == "ERROR" for i in issues):
                raise ScenarioValidationError(issues)
            if gsha == parent.geometry_sha256:
                issues.append(
                    ScenarioIssue(
                        severity="INFO",
                        code="SAME_GEOMETRY_AS_PARENT",
                        message="the modifications cancel out: geometry equals the parent",
                    )
                )
            ops_sha = operations_sha256(parent.geometry_sha256, mods)
            sid = f"scen_{datetime.now(UTC):%Y%m%dT%H%M%S%f}_{ops_sha[:8]}"
            added = sorted({g for a in applied for g in a.added_element_ids})
            removed = sorted({g for a in applied for g in a.removed_element_ids})
            restored = sorted({g for a in applied for g in a.restored_element_ids})
            gm = GeometryModel.model_validate_json(
                (tmp / GEOMETRY / "geometry.json").read_text("utf-8")
            )
            open_doors = sorted(
                m.global_id
                for m in gm.meshes
                if m.global_id and m.excluded_reason == "M07 scenario: door open"
            )
            lineage_added = sorted(
                (set(parent.lineage_added_element_ids) | set(added))
                & {m.global_id for m in gm.meshes if m.include_in_radio_scene}
            )
            lineage_removed = sorted(
                m.global_id
                for m in gm.meshes
                if m.global_id and m.excluded_reason == "M07 scenario: element removed"
            )
            rec = ScenarioRecord(
                scenario_id=sid,
                building_id=building_id,
                parent_scenario_id=parent_id,
                version=parent.version + 1,
                name=name,
                description=description,
                created_utc=_now(),
                modifications=applied,
                modified_element_ids=sorted(set(added) | set(removed) | set(restored)),
                added_element_ids=added,
                removed_element_ids=removed,
                restored_element_ids=restored,
                open_doors=open_doors,
                lineage_added_element_ids=lineage_added,
                lineage_removed_element_ids=lineage_removed,
                geometry_version="g" + gsha[:12],
                geometry_sha256=gsha,
                parent_geometry_sha256=parent.geometry_sha256,
                source_geometry_sha256=parent.source_geometry_sha256,
                operations_sha256=ops_sha,
                files_sha256=_files_sha(tmp),
                radio_materials_file=str(self.radio_materials_file),
                issues=issues,
                software=self._software(),
            )
            self._commit(tmp, self.scenario_dir(building_id, sid), rec)
            return rec
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _apply(self, building_id: str, parent_id: str, mods: list, tmp: Path):
        parent = self.load(building_id, parent_id)
        pg = self.geometry_dir(building_id, parent_id)
        _copy_geometry(pg, tmp / GEOMETRY)
        gm = GeometryModel.model_validate_json((pg / "geometry.json").read_text(encoding="utf-8"))
        base_gm = GeometryModel.model_validate_json(
            (self.geometry_dir(building_id, BASELINE_ID) / "geometry.json").read_text(
                encoding="utf-8"
            )
        )
        bim_path = self.storage_root / "bim" / building_id / "building.json"
        bim = json.loads(bim_path.read_text(encoding="utf-8")) if bim_path.is_file() else None
        offset = tuple(gm.coordinate_system.origin_offset_m)
        storeys, _ = load_storeys(self.storage_root, building_id, offset)  # type: ignore[arg-type]
        try:
            mapping = scene_materials.load_mapping(self.radio_materials_file)
        except (FileNotFoundError, ValueError):
            mapping = None
        ctx = OpContext(
            gm=gm,
            geometry_dir_in=pg,
            meshes_dir_out=tmp / GEOMETRY / "meshes",
            baseline={m.global_id: m for m in base_gm.meshes if m.global_id},
            seed=parent.geometry_sha256,
            mapping=mapping,
            storeys=storeys,
            bim=bim,
            lineage_added=set(parent.lineage_added_element_ids),
        )
        applied, issues = apply_modifications(mods, ctx)
        if bim is None:
            issues.append(
                ScenarioIssue(
                    severity="WARNING",
                    code="NO_BIM_MODEL",
                    message=f"{bim_path} missing: wall properties and hosted elements "
                    "cannot be checked",
                )
            )
        (tmp / GEOMETRY / "geometry.json").write_text(
            gm.model_dump_json(indent=2), encoding="utf-8"
        )
        return applied, issues, geometry_sha256(tmp / GEOMETRY)

    # ------------------------------------------------------------------ read
    def load(self, building_id: str, scenario_id: str, verify: bool = True) -> ScenarioRecord:
        d = self.scenario_dir(building_id, scenario_id)
        if not (d / RECORD).is_file():
            raise ScenarioNotFound(
                f"scenario {scenario_id} of {building_id} not found in {self.root(building_id)}"
            )
        rec = ScenarioRecord.model_validate_json((d / RECORD).read_text(encoding="utf-8"))
        if verify:
            self.check_integrity(rec)
        return rec

    def check_integrity(self, rec: ScenarioRecord) -> None:
        d = self.scenario_dir(rec.building_id, rec.scenario_id)
        now = _files_sha(d)
        if now != rec.files_sha256:
            changed = sorted(
                k for k in set(now) | set(rec.files_sha256) if now.get(k) != rec.files_sha256.get(k)
            )
            raise ScenarioIntegrityError(
                f"scenario {rec.scenario_id} files changed after creation: {changed[:5]}"
            )
        if geometry_sha256(d / GEOMETRY) != rec.geometry_sha256:
            raise ScenarioIntegrityError(f"scenario {rec.scenario_id}: geometry hash mismatch")

    def list(self, building_id: str) -> list[ScenarioRecord]:
        recs = [
            ScenarioRecord.model_validate_json(p.read_text(encoding="utf-8"))
            for p in self.root(building_id).glob(f"*/{RECORD}")
        ]
        return sorted(recs, key=lambda r: (r.created_utc, r.scenario_id))

    def lineage(self, building_id: str, scenario_id: str) -> list[str]:
        out, sid = [], scenario_id
        while sid is not None:
            if sid in out:
                raise ScenarioIntegrityError(f"lineage cycle at {sid}")
            out.append(sid)
            sid = self.load(building_id, sid, verify=False).parent_scenario_id
        return list(reversed(out))

    def children(self, building_id: str, scenario_id: str) -> list[str]:
        return [
            r.scenario_id for r in self.list(building_id) if r.parent_scenario_id == scenario_id
        ]

    def radio_elements(self, building_id: str, scenario_id: str) -> set[str]:
        gm = GeometryModel.model_validate_json(
            (self.geometry_dir(building_id, scenario_id) / "geometry.json").read_text(
                encoding="utf-8"
            )
        )
        return radio_scene_ids(gm)

    def simulations(self, building_id: str, scenario_id: str) -> list[dict]:
        """Associated simulations: M05 records of this building whose scenario_id is this scenario."""
        out = []
        for p in sorted(
            (self.storage_root / "simulations" / building_id).glob("*/simulation.json")
        ):
            try:
                r = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if r.get("scenario_id") == scenario_id:
                out.append(
                    {
                        k: r.get(k)
                        for k in (
                            "simulation_id",
                            "status",
                            "scene_id",
                            "variant",
                            "scene_geometry_sha256",
                        )
                    }
                )
        return out

    # ------------------------------------------------------------------ compare / verify
    def diff(self, building_id: str, a: str, b: str) -> ScenarioDiff:
        ra, rb = self.load(building_id, a), self.load(building_id, b)
        la, lb = self.lineage(building_id, a), self.lineage(building_id, b)
        common = next((x for x in reversed(la) if x in lb), None)
        ea, eb = self.radio_elements(building_id, a), self.radio_elements(building_id, b)
        keys = (
            "parent_scenario_id",
            "version",
            "geometry_version",
            "source_geometry_sha256",
            "radio_materials_file",
        )
        md = {k: (getattr(ra, k), getattr(rb, k)) for k in keys if getattr(ra, k) != getattr(rb, k)}
        return ScenarioDiff(
            scenario_a=a,
            scenario_b=b,
            same_building=ra.building_id == rb.building_id,
            same_geometry=ra.geometry_sha256 == rb.geometry_sha256,
            common_ancestor=common,
            elements_only_in_a=sorted(ea - eb),
            elements_only_in_b=sorted(eb - ea),
            open_doors_a=ra.open_doors,
            open_doors_b=rb.open_doors,
            metadata_differences=md,
        )

    def reproduce(self, building_id: str, scenario_id: str) -> dict:
        """Re-apply the stored modifications to the parent and compare geometry hashes."""
        rec = self.load(building_id, scenario_id)
        if rec.parent_scenario_id is None:
            src = m02_geometry_dir(self.storage_root, building_id)
            now = geometry_sha256(src) if (src / "geometry.json").is_file() else None
            return {
                "scenario_id": scenario_id,
                "reproduced": now == rec.geometry_sha256,
                "stored_geometry_sha256": rec.geometry_sha256,
                "rebuilt_geometry_sha256": now,
                "basis": "M02 export re-hashed",
            }
        mods = [a.modification for a in rec.modifications]
        tmp = self._tmp(building_id)
        try:
            _, issues, gsha = self._apply(building_id, rec.parent_scenario_id, mods, tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        errors = [i.code for i in issues if i.severity == "ERROR"]
        return {
            "scenario_id": scenario_id,
            "reproduced": gsha == rec.geometry_sha256 and not errors,
            "stored_geometry_sha256": rec.geometry_sha256,
            "rebuilt_geometry_sha256": gsha,
            "errors": errors,
            "basis": f"modifications re-applied to {rec.parent_scenario_id}",
        }

    # ------------------------------------------------------------------ selection (rollback)
    def select(self, building_id: str, scenario_id: str) -> dict:
        self.load(building_id, scenario_id)
        p = self.root(building_id) / "active.json"
        doc = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {"history": []}
        doc["history"].append({"scenario_id": scenario_id, "selected_utc": _now()})
        doc["scenario_id"] = scenario_id
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        os.replace(tmp, p)
        return doc

    def active(self, building_id: str) -> str:
        p = self.root(building_id) / "active.json"
        return (
            json.loads(p.read_text(encoding="utf-8"))["scenario_id"] if p.is_file() else BASELINE_ID
        )

    # ------------------------------------------------------------------ scenes (M04)
    def build_scene(self, building_id: str, scenario_id: str, config, reference_grid=None):
        """Build the M04 radio scene of a scenario. With `reference_grid` (the scene of the other side
        of a comparison) the receiver grid is pinned to it when the scenario's own grid differs.
        Returns (BuildResult, grid_pinned: bool)."""
        from modules.scene.builder import SceneBuilder

        self.load(building_id, scenario_id)
        cfg = config.model_copy(update={"scenario_id": scenario_id})
        gdir = self.geometry_dir(building_id, scenario_id)
        builder = SceneBuilder(self.storage_root, self.project_root)
        res = builder.build(building_id, cfg, geometry_dir=gdir)
        if reference_grid is None or same_grid(res.manifest.receiver_grid, reference_grid):
            return res, False
        g = reference_grid
        bounds = (
            g.center[0] - g.size[0] / 2,
            g.center[1] - g.size[1] / 2,
            g.center[0] + g.size[0] / 2,
            g.center[1] + g.size[1] / 2,
        )
        rg = cfg.receiver_grid.model_copy(
            update={
                "bounds_xy": bounds,
                "floor_z_m": g.floor_z_m,
                "margin_m": 0.0,
                "resolution_m": g.cell_size[0],
            }
        )
        res = builder.build(
            building_id, cfg.model_copy(update={"receiver_grid": rg}), geometry_dir=gdir
        )
        if not same_grid(res.manifest.receiver_grid, reference_grid):
            raise ScenarioError("receiver grid could not be pinned to the reference grid")
        return res, True

    # ------------------------------------------------------------------ helpers
    def _tmp(self, building_id: str) -> Path:
        self.root(building_id).mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=".tmp_", dir=self.root(building_id)))

    @staticmethod
    def _commit(tmp: Path, target: Path, rec: ScenarioRecord) -> None:
        if target.exists():
            raise ScenarioError(f"{target} already exists - scenarios are immutable")
        (tmp / RECORD).write_text(rec.model_dump_json(indent=2), encoding="utf-8")
        os.rename(tmp, target)

    @staticmethod
    def _software() -> dict[str, str]:
        return {"python": platform.python_version(), "m07": "1"}


def same_grid(a, b, tol: float = 1e-6) -> bool:
    import numpy as np

    return (
        a.n_cells_x == b.n_cells_x
        and a.n_cells_y == b.n_cells_y
        and np.allclose(a.center, b.center, atol=tol)
        and np.allclose(a.size, b.size, atol=tol)
        and np.allclose(a.cell_size, b.cell_size, atol=tol)
        and np.allclose(a.orientation, b.orientation, atol=tol)
        and abs(a.z_m - b.z_m) <= tol
    )


__all__ = [
    "ScenarioManager",
    "ScenarioError",
    "ScenarioNotFound",
    "ScenarioIntegrityError",
    "ScenarioValidationError",
    "BaselineSourceChanged",
    "geometry_sha256",
    "same_grid",
    "AppliedModification",
]
