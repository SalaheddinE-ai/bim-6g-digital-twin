"""M07 integration - REAL Sionna RT before/after simulations (BLOCKED without Sionna).

Two-room fixture (+ Room B space), AP in room A at (2, 3, 2.5). Nothing is mocked: the baseline and the
modified scenarios are built by M04 from M07 geometry and simulated by M05 with the same backend, seeds
and ray settings. Expectations are physical, with margins stated:
  - door D01 (wood, ITU-R P.2040 ~1.3 dB at 5 GHz) open: cells in room B on straight lines through the
    doorway gain; room A far from the door is unchanged within Monte-Carlo noise;
  - plasterboard partition across room A (P.2040 ~4.6 dB): cells beyond it lose power.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from modules.radio.engine import SimulationEngine
from modules.radio.schemas import SimulationSettings
from modules.scenarios.compare import DATA_KIND, compare_simulations
from modules.scenarios.manager import ScenarioManager
from modules.scenarios.testing import add_room_b
from modules.scene.schemas import SceneConfig
from modules.scene.sionna_loader import sionna_available
from modules.scene.testing import make_two_room_building, two_room_config_dict

ROOT = Path(__file__).resolve().parents[2]
MAPPING = ROOT / "configs" / "radio_materials.yaml"
BID = "bld_synthetic01"
DOOR = "4DOOR000000000000000D1"
_OK, _WHY = sionna_available()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.sionna,
    pytest.mark.skipif(not _OK, reason=f"BLOCKED: sionna-rt not usable ({_WHY})"),
]
SETTINGS = SimulationSettings(repeats=3, ray_tracing={"samples_per_tx": 1_000_000, "max_depth": 4})


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    storage = tmp_path_factory.mktemp("m07sionna")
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
                "start_xy": [3.0, 0.0],
                "end_xy": [3.0, 6.0],
                "storey": "00 - Ground",
            }
        ],
        "partition",
    )
    s_open, _ = m.build_scene(BID, opened.scenario_id, cfg, base.manifest.receiver_grid)
    s_part, _ = m.build_scene(BID, part.scenario_id, cfg, base.manifest.receiver_grid)
    eng = SimulationEngine(storage)
    sims = {
        k: eng.run(BID, s.manifest.scene_id, SETTINGS).record
        for k, s in [("base", base), ("open", s_open), ("part", s_part)]
    }
    for r in sims.values():
        assert r.status == "COMPLETED", r.error
    return storage, sims


def test_same_backend_and_real_engine(runs):
    _, sims = runs
    from modules.radio.probe import VARIANTS

    variants = {r.variant for r in sims.values()}
    assert len(variants) == 1 and variants <= set(VARIANTS.values())


def test_door_open_gains_behind_the_doorway(runs):
    storage, sims = runs
    rec, arr, _ = compare_simulations(
        storage, sims["base"].simulation_id, sims["open"].simulation_id
    )
    assert rec.data_kind == DATA_KIND and rec.uncertainty_available
    c, d, ok = arr["cell_centers"], arr["delta_db"], arr["both_signal"]
    # TX (2, 3) -> cells (5.3..7, 2.2..2.8): the straight line crosses x = 5 inside the door (y 2..3)
    shadow = ok & (c[..., 0] > 5.3) & (c[..., 0] < 7.0) & (c[..., 1] > 2.2) & (c[..., 1] < 2.8)
    far_a = ok & (c[..., 0] < 4.0)
    assert shadow.sum() >= 4
    assert np.median(d[shadow]) > 0.5, d[
        shadow
    ]  # wood door ~1.3 dB (P.2040), margin for MC + multipath
    assert abs(np.median(d[far_a])) < 0.3, np.median(d[far_a])
    assert rec.cells_significant and rec.cells_significant > 0


def test_partition_attenuates_beyond_it(runs):
    storage, sims = runs
    rec, arr, _ = compare_simulations(
        storage, sims["base"].simulation_id, sims["part"].simulation_id
    )
    c, d, ok = arr["cell_centers"], arr["delta_db"], arr["both_signal"]
    beyond = ok & (c[..., 0] > 3.3) & (c[..., 0] < 4.7)
    assert np.median(d[beyond]) < -2.0, np.median(d[beyond])  # plasterboard ~4.6 dB (P.2040)
    assert rec.cells_degraded > 0
    assert rec.coverage_change_points  # computed for every threshold
