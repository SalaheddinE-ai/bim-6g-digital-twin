"""M04 integration tests - require Sionna RT (skipped as BLOCKED otherwise).

These load the generated Mitsuba XML with the real sionna.rt.load_scene and,
for the synthetic building, run a tiny RadioMapSolver smoke test. Nothing
here is mocked.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from modules.scene.builder import SceneBuilder, load_config
from modules.scene.schemas import SceneConfig
from modules.scene.sionna_loader import (
    load_in_sionna,
    preview_radio_map,
    sionna_available,
)
from modules.scene.testing import make_two_room_building, two_room_config_dict

ROOT = Path(__file__).resolve().parents[2]
_OK, _WHY = sionna_available()
needs_sionna = pytest.mark.skipif(not _OK, reason=f"BLOCKED: sionna-rt not importable ({_WHY})")


@pytest.fixture(scope="module")
def synthetic_scene(tmp_path_factory):
    storage = tmp_path_factory.mktemp("storage")
    make_two_room_building(storage, "bld_synthetic01")
    cfg = SceneConfig.model_validate(two_room_config_dict(str(ROOT / "configs" / "radio_materials.yaml")))
    res = SceneBuilder(storage, ROOT).build("bld_synthetic01", cfg)
    assert res.ok
    return res


@needs_sionna
def test_sionna_loads_synthetic_scene(synthetic_scene):
    scene, manifest, rep = load_in_sionna(synthetic_scene.scene_dir)
    assert rep.ok, rep.to_dict()
    assert rep.loaded_objects == len(manifest.objects)
    assert rep.frequency_hz == pytest.approx(5e9)
    assert rep.transmitters == ["AP_001"]
    assert scene.get("AP_001") is not None


@needs_sionna
def test_sionna_preview_radio_map(synthetic_scene, tmp_path):
    scene, manifest, rep = load_in_sionna(synthetic_scene.scene_dir)
    meta = preview_radio_map(scene, manifest, tmp_path, samples_per_tx=50_000, max_depth=2)
    assert meta["shape"] == meta["expected_shape"]
    assert meta["cells_with_signal"] > 0
    pg = np.load(tmp_path / "preview_radiomap.npz")["path_gain_db"][0]
    g = manifest.receiver_grid
    # TX is in room A (x < 5). Median gain in room A must exceed room B (behind the partition).
    xs = g.center[0] - g.size[0] / 2 + g.cell_size[0] * (np.arange(g.n_cells_x) + 0.5)
    room_a, room_b = pg[:, xs < 4.5], pg[:, xs > 5.5]
    assert np.nanmedian(np.where(np.isfinite(room_a), room_a, np.nan)) > \
        np.nanmedian(np.where(np.isfinite(room_b), room_b, np.nan))


def _real_building_id() -> str | None:
    gdir = ROOT / "storage" / "geometry"
    ids = sorted(p.name for p in gdir.iterdir() if p.is_dir()) if gdir.is_dir() else []
    return ids[0] if ids else None


@needs_sionna
@pytest.mark.skipif(_real_building_id() is None,
                    reason="BLOCKED: no M02 geometry in storage/ - run scripts/build_geometry.py first")
def test_sionna_loads_real_building(tmp_path):
    bid = _real_building_id()
    cfg = load_config(ROOT / "configs" / "scene.yaml")
    res = SceneBuilder(ROOT / "storage", ROOT).build(bid, cfg)
    assert res.ok, [i for i in res.manifest.issues if i.severity == "ERROR"]
    _, _, rep = load_in_sionna(res.scene_dir)
    assert rep.ok, rep.to_dict()
