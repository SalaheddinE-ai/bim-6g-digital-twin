"""M05 integration tests - REAL Sionna RT simulations (skipped as BLOCKED without Sionna).

Nothing here is mocked. Tolerances are stated with their reason; numbers observed on the user's
machine are recorded in docs/modules/M05_radio_simulation.md, not assumed here.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from modules.radio import storage as st
from modules.radio.engine import SimulationEngine
from modules.radio.schemas import SimulationSettings
from modules.radio.validation import p2040_slab_loss_db, run_validation
from modules.scene.builder import SceneBuilder
from modules.scene.receiver_grid import cell_centers
from modules.scene.schemas import SceneConfig
from modules.scene.sionna_loader import sionna_available
from modules.scene.testing import make_two_room_building, two_room_config_dict

ROOT = Path(__file__).resolve().parents[2]
BID = "bld_synthetic01"
_OK, _WHY = sionna_available()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.sionna,
    pytest.mark.skipif(not _OK, reason=f"BLOCKED: sionna-rt not usable ({_WHY})"),
]
SMALL = SimulationSettings(ray_tracing={"samples_per_tx": 1_000_000, "max_depth": 3})


@pytest.fixture(scope="module")
def synthetic(tmp_path_factory):
    storage = tmp_path_factory.mktemp("storage")
    make_two_room_building(storage, BID)
    cfg = SceneConfig.model_validate(
        two_room_config_dict(str(ROOT / "configs" / "radio_materials.yaml"))
    )
    assert SceneBuilder(storage, ROOT).build(BID, cfg).ok
    res = SimulationEngine(storage).run(BID, settings=SMALL)
    return storage, res


def test_real_simulation_completes(synthetic):
    from modules.radio.probe import VARIANTS

    _, res = synthetic
    r = res.record
    assert res.ok, r.error
    assert r.variant in VARIANTS.values()
    assert r.software.get("sionna-rt") not in (None, "not installed")
    assert r.solver_seconds is not None and r.solver_seconds > 0
    assert r.summary.indoor_signal_fraction > 0.9, r.summary  # 10 m x 6 m room, AP inside


def test_result_dimensions_and_values(synthetic):
    storage, res = synthetic
    _, arr = st.load_simulation(storage, res.record.simulation_id)
    g = res.record.receiver_grid
    pg = arr["path_gain"]
    assert pg.shape == (1, g.n_cells_y, g.n_cells_x)
    assert np.all(np.isfinite(pg)) and pg.min() >= 0 and pg.max() <= 1
    assert np.allclose(arr["cell_centers"], cell_centers(g))


def test_partition_attenuates(synthetic):
    """AP in room A (x < 5): median received power in A exceeds B (behind the partition)."""
    storage, res = synthetic
    _, arr = st.load_simulation(storage, res.record.simulation_id)
    prx = arr["received_power_dbm"][0]
    x = arr["cell_centers"][..., 0]
    a, b = prx[(x < 4.5) & np.isfinite(prx)], prx[(x > 5.5) & np.isfinite(prx)]
    assert a.size and b.size and np.median(a) > np.median(b)


def test_received_power_matches_sionna_rss(synthetic):
    """Unit check of our definition P_rx = P_tx + PG against Sionna's own rss (assumed W)."""
    _, res = synthetic
    x = res.record.summary.rss_crosscheck_max_abs_db
    if x is None:
        pytest.skip("NOT RUN: this Sionna version exposes no RadioMap.rss")
    assert x < 0.1


def test_reproduce_from_saved_record(synthetic):
    storage, res = synthetic
    new, cmp = SimulationEngine(storage).reproduce(res.record.simulation_id)
    assert new.ok and cmp["same_settings_sha256"] and cmp["same_variant"]
    # same seed + same backend: expected (near-)identical; tolerance covers parallel float summation
    assert cmp["signal_mask_agreement"] > 0.99, cmp
    assert cmp["abs_diff_db_median"] < 0.1, cmp


def test_simulation_failure_is_recorded(synthetic):
    """A real engine error (scene.xml pointing to a missing mesh) must end as a FAILED record."""
    storage, res = synthetic
    scene_dir = storage / res.record.scene_dir
    import shutil

    bad = scene_dir.parent / "scn_broken"
    shutil.copytree(scene_dir, bad)
    (bad / "scene.xml").write_text(
        "<scene version='2.1.0'><shape type='ply'><string name='filename' "
        "value='meshes/does_not_exist.ply'/></shape></scene>"
    )
    r = SimulationEngine(storage).run(BID, scene_id="scn_broken", settings=SMALL)
    assert not r.ok and r.record.error


def test_physics_validation_free_space_and_single_wall(tmp_path):
    """Known answers: Friis in free space; ITU-R P.2040 slab loss for a single-surface wall."""
    r = run_validation(
        5e9, cases=(("concrete", 0.20), ("plasterboard", 0.10)), samples=4_000_000, workdir=tmp_path
    )
    fs = r["free_space"]
    assert fs["cells_with_signal"] == fs["cells"]
    assert abs(fs["friis_deviation_db_median"]) < 0.5, fs
    for w in r["walls"]:
        assert w["plane_loss_db"] == pytest.approx(
            p2040_slab_loss_db(w["itu_type"], w["thickness_m"], 5e9), abs=1.0
        ), w
        assert w["solid_full_loss_db"] is not None and w["solid_half_loss_db"] is not None
        # M04 r4 fix: a closed solid with the calibrated per-face thickness loses what one slab loses
        assert w["solid_calibrated_loss_db"] == pytest.approx(w["plane_loss_db"], abs=0.3), w


def _real_scene():
    base = ROOT / "storage" / "scenes"
    hits = (
        sorted(base.glob("*/*/scene_manifest.json"), key=lambda p: p.stat().st_mtime)
        if base.is_dir()
        else []
    )
    return hits[-1].parent if hits else None


@pytest.mark.skipif(
    _real_scene() is None, reason="NOT RUN: no scene in storage/ (run scripts/build_scene.py)"
)
def test_real_building_simulation(tmp_path):
    sd = _real_scene()
    import shutil

    storage = tmp_path / "storage"
    (storage / "scenes" / sd.parent.name).mkdir(parents=True)
    shutil.copytree(sd, storage / "scenes" / sd.parent.name / sd.name)
    (storage / "geometry").mkdir()
    from modules.scene.sionna_loader import read_manifest

    m = read_manifest(sd)  # masks need the M02 space volumes: link the real geometry dir read-only
    (storage / "geometry" / m.building_id).symlink_to(
        (sd / m.geometry_dir).resolve(), target_is_directory=True
    )
    res = SimulationEngine(storage).run(
        m.building_id, m.scene_id, SimulationSettings(ray_tracing={"samples_per_tx": 1_000_000})
    )
    assert res.ok, res.record.error
    s = res.record.summary
    assert s.indoor_cells > 0 and s.indoor_cells_with_signal > 0


def test_p2040_table_matches_installed_sionna():
    """modules/scene/p2040.py parameters (a, b, c, d) must equal Sionna's for the band containing 5 GHz."""
    import json
    import subprocess
    import sys

    from modules.scene.p2040 import ITU_P2040_ABCD

    code = (
        "import json, sionna.rt.radio_materials.itu as itu;"
        "print('TABLE ' + json.dumps({k: [[list(r), list(v[r])] for r in v] "
        "for k, v in itu.ITU_MATERIALS_PROPERTIES.items()}))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180)
    assert out.returncode == 0, out.stderr[-800:]
    table = json.loads(next(ln for ln in out.stdout.splitlines() if ln.startswith("TABLE "))[6:])
    checked = 0
    for itu_type, bands in table.items():
        band = next((b for b in bands if b[0][0] <= 5.0 <= b[0][1]), None)
        if band is None or itu_type not in ITU_P2040_ABCD:
            continue
        assert tuple(map(float, band[1])) == pytest.approx(ITU_P2040_ABCD[itu_type], rel=1e-6), itu_type
        checked += 1
    assert checked >= 7


def test_real_repeats_give_uncertainty(synthetic):
    """Sionna: 3 seeds averaged; seeds really change the Monte-Carlo sample; the error is finite and small."""
    storage, res = synthetic
    r = SimulationEngine(storage).run(BID, settings=SimulationSettings(
        repeats=3, ray_tracing={"samples_per_tx": 1_000_000, "max_depth": 3})).record
    assert r.status == "COMPLETED", r.error
    _, arr = st.load_simulation(storage, r.simulation_id)
    reps = arr["path_gain_repeats"]
    assert reps.shape[0] == 3 and not np.allclose(reps[0], reps[1])  # seeds are used by the solver
    s = r.summary
    assert s.sem_db_median is not None and 0 < s.sem_db_median < 1.0, s
    lo, hi = s.coverage_interval["-82"]
    assert lo <= s.coverage_fraction["-82"] <= hi

