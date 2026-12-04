"""M07 comparison tests - orchestration with the TEST-ONLY wall-counting solver (no Sionna).

The stand-in solver is geometry-aware (Friis + 10 dB per closed solid on the straight line), which is
enough to check that the comparison measures the change where the geometry changed and refuses
incompatible runs. Real radio behaviour is tested in tests/integration/test_scenarios_sionna.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from modules.radio import storage as rst
from modules.radio.engine import SimulationEngine
from modules.radio.schemas import SimulationSettings
from modules.scenarios.compare import (
    TEST_KIND,
    ScenarioComparisonError,
    check_compatibility,
    compare_simulations,
)
from modules.scenarios.manager import ScenarioManager
from modules.scenarios.testing import LOSS_PER_SOLID_DB, add_room_b, wall_counting_solver
from modules.scene.schemas import SceneConfig
from modules.scene.testing import make_two_room_building, two_room_config_dict

ROOT = Path(__file__).resolve().parents[2]
MAPPING = ROOT / "configs" / "radio_materials.yaml"
BID = "bld_synthetic01"
DOOR = "4DOOR000000000000000D1"
SETTINGS = SimulationSettings(repeats=3)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    storage = tmp_path_factory.mktemp("m07cmp")
    make_two_room_building(storage, BID)
    add_room_b(storage, BID)
    m = ScenarioManager(storage, ROOT, MAPPING)
    m.ensure_baseline(BID)
    cfg = SceneConfig.model_validate(two_room_config_dict(str(MAPPING)))
    base, _ = m.build_scene(BID, "baseline", cfg)
    opened = m.create(
        BID, "baseline", [{"op": "set_door_state", "door_id": DOOR, "state": "open"}], "open"
    )
    part = m.create(
        BID,
        "baseline",
        [
            {
                "op": "add_partition",
                "start_xy": [3.25, 0.0],
                "end_xy": [3.25, 6.0],
                "storey": "00 - Ground",
            }
        ],
        "partition in room A",
    )
    s_open, _ = m.build_scene(BID, opened.scenario_id, cfg, base.manifest.receiver_grid)
    s_part, _ = m.build_scene(BID, part.scenario_id, cfg, base.manifest.receiver_grid)
    eng = SimulationEngine(storage, solver=wall_counting_solver)
    sims = {
        k: eng.run(BID, s.manifest.scene_id, SETTINGS).record
        for k, s in [("base", base), ("open", s_open), ("part", s_part)]
    }
    assert all(r.status == "COMPLETED" for r in sims.values()), [r.error for r in sims.values()]
    return storage, m, sims, opened, part


def _cells(storage, sim):
    _, arr = rst.load_simulation(storage, sim.simulation_id)
    return arr["cell_centers"]


def test_door_open_improves_only_behind_the_door(world):
    storage, m, sims, opened, _ = world
    rec, arr, out = compare_simulations(
        storage, sims["base"].simulation_id, sims["open"].simulation_id
    )
    assert rec.data_kind == TEST_KIND and out is not None
    assert (
        (out / "comparison.json").is_file()
        and (out / "delta.npz").is_file()
        and (out / "report.md").is_file()
    )
    assert all(v == "PASS" for k, v in rec.checks.items() if k != "same_scene")
    c = arr["cell_centers"]
    d = arr["delta_db"]
    room_a = arr["both_signal"] & (c[..., 0] < 4.9)
    room_b = arr["both_signal"] & (c[..., 0] > 5.1)
    assert np.nanmax(np.abs(d[room_a])) < 0.5  # nothing changed on the AP side
    # straight lines through the door opening gain exactly one wall (10 dB), others nothing
    assert np.nanmax(d[room_b]) == pytest.approx(LOSS_PER_SOLID_DB, abs=0.5)
    assert rec.cells_improved > 0 and rec.cells_degraded == 0
    assert rec.cells_significant == rec.cells_improved
    sp = {s.name: s for s in rec.per_space}
    assert sp["Room B"].significant_fraction > 0 and sp["Room A"].significant_fraction == 0
    assert sp["Room B"].cells_improved == rec.cells_improved and sp["Room A"].cells_improved == 0
    assert (
        rec.significance_factor == pytest.approx(2.776, abs=1e-3) and rec.significance_df == 4
    )  # 3+3 repeats
    assert rec.cells_improved_still_uncovered == 0  # everything above -82 dBm in this small fixture
    assert rec.changed_region_bbox[0] >= 4.9  # changed region lies east of the partition


def test_added_partition_degrades_beyond_it(world):
    storage, m, sims, _, part = world
    rec, arr, _ = compare_simulations(
        storage, sims["base"].simulation_id, sims["part"].simulation_id, save=False
    )
    c = arr["cell_centers"]
    beyond = arr["both_signal"] & (c[..., 0] > 3.4) & (c[..., 0] < 4.9)
    assert np.allclose(arr["delta_db"][beyond], -LOSS_PER_SOLID_DB, atol=0.5)
    # the partition's own cells are obstacles in the modified scene -> outside the region
    on = np.abs(c[..., 0] - 3.25) < 0.05  # cell centres inside the new partition (x 3.2..3.3)
    assert on.sum() > 0 and not arr["region"][on].any()
    assert rec.cells_degraded > 0 and rec.cells_improved == 0
    assert rec.delta_db.min == pytest.approx(-LOSS_PER_SOLID_DB, abs=0.5)


def test_same_scenario_twice_gives_zero_difference(world):
    storage, m, sims, _, _ = world
    eng = SimulationEngine(storage, solver=wall_counting_solver)
    again = eng.run(BID, sims["base"].scene_id, SETTINGS).record
    rec, arr, _ = compare_simulations(
        storage, sims["base"].simulation_id, again.simulation_id, save=False
    )
    assert rec.delta_db.max == 0.0 and rec.delta_db.min == 0.0
    assert rec.cells_improved == rec.cells_degraded == 0
    assert rec.checks["same_scene"].startswith("INFO")


def _tweak(storage: Path, sim_id: str, **update) -> str:
    """Copy a stored simulation with modified metadata (to test the compatibility gate)."""
    import shutil

    src = rst.find_sim_dir(storage, sim_id)
    new_id = sim_id + "_x" + str(abs(hash(json.dumps(update, sort_keys=True, default=str))) % 10**6)
    dst = src.parent / new_id
    shutil.copytree(src, dst)
    doc = json.loads((dst / "simulation.json").read_text("utf-8"))
    doc["simulation_id"] = new_id
    for k, v in update.items():
        cur = doc
        *path, last = k.split(".")
        for p in path:
            cur = cur[int(p)] if isinstance(cur, list) else cur[p]
        cur[int(last) if isinstance(cur, list) else last] = v
    (dst / "simulation.json").write_text(json.dumps(doc), "utf-8")
    return new_id


@pytest.mark.parametrize(
    "update, check",
    [
        ({"variant": "llvm_ad_mono_polarized"}, "same_backend_variant"),
        ({"ray_tracing.max_depth": 9}, "same_ray_tracing"),
        ({"seeds": [1, 2, 3]}, "same_seeds"),
        ({"frequency_hz": 2.4e9}, "same_frequency"),
        ({"transmitters.0.power_dbm": 10.0}, "same_transmitters"),
        ({"receiver_grid.center": [5.0, 3.1, 1.2]}, "same_receiver_grid"),
        ({"status": "FAILED"}, "both_completed"),
        ({"building_id": "other"}, "same_building"),
        ({"radio_materials.0.thickness_m": 0.5}, "same_radio_material_parameters"),
    ],
)
def test_incompatible_simulations_are_refused(world, update, check):
    storage, m, sims, _, _ = world
    other = _tweak(storage, sims["open"].simulation_id, **update)
    with pytest.raises(ScenarioComparisonError) as ei:
        compare_simulations(storage, sims["base"].simulation_id, other, save=False)
    assert check in ei.value.failed


def test_compatibility_helper_lists_all_failures(world):
    storage, _, sims, _, _ = world
    a, _ = rst.load_simulation(storage, sims["base"].simulation_id)
    b = a.model_copy(update={"variant": "x", "seeds": [9]})
    ok, bad = check_compatibility(a, b)
    assert set(bad) == {"same_backend_variant", "same_seeds"} and "same_receiver_grid" in ok


def test_single_repeat_has_no_uncertainty(world):
    storage, m, sims, _, _ = world
    eng = SimulationEngine(storage, solver=wall_counting_solver)
    one = SimulationSettings(repeats=1)
    a = eng.run(BID, sims["base"].scene_id, one).record
    b = eng.run(BID, sims["open"].scene_id, one).record
    rec, _, _ = compare_simulations(storage, a.simulation_id, b.simulation_id, save=False)
    assert not rec.uncertainty_available and rec.cells_significant is None
    assert any("no Monte-Carlo uncertainty" in n for n in rec.notes)
    assert rec.cells_improved > 0  # min_change_db threshold still applies


def test_simulations_are_associated_with_scenarios(world):
    storage, m, sims, opened, part = world
    assert sims["open"].scenario_id == opened.scenario_id
    ids = {s["simulation_id"] for s in m.simulations(BID, opened.scenario_id)}
    assert sims["open"].simulation_id in ids
    assert sims["base"].simulation_id in {
        s["simulation_id"] for s in m.simulations(BID, "baseline")
    }


def test_significance_factor_is_student_t():
    from modules.scenarios.compare import significance_factor

    assert significance_factor(5, 5) == (pytest.approx(2.306, abs=1e-3), 8)
    assert significance_factor(3, 3)[0] == pytest.approx(2.776, abs=1e-3)
    assert significance_factor(50, 50)[0] == pytest.approx(1.984, abs=1e-3)
    assert significance_factor(1, 1)[1] == 1


def test_improvements_below_every_threshold_are_counted(world):
    storage, m, sims, _, _ = world
    eng = SimulationEngine(storage, solver=wall_counting_solver)
    st = SimulationSettings(repeats=3, coverage_thresholds_dbm=(-5.0,))  # nothing reaches -5 dBm
    a = eng.run(BID, sims["base"].scene_id, st).record
    b = eng.run(BID, sims["open"].scene_id, st).record
    rec, _, _ = compare_simulations(storage, a.simulation_id, b.simulation_id, save=False)
    assert rec.cells_improved > 0 and rec.cells_improved_still_uncovered == rec.cells_improved
    assert rec.coverage_change_points == {"-5": 0.0}
