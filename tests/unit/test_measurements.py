"""M06 unit tests - measurement CSV import/validation/storage and synthetic sampling (no Sionna).

The reference simulation used for sampling is produced with the TEST-ONLY stand-in solver
(modules/radio/testing.py): these tests check bookkeeping, not radio physics.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from modules.measurements.store import (
    MeasurementError,
    import_csv,
    list_sets,
    load_set,
    parse_csv,
)
from modules.measurements.synthetic import SamplingError, sample_from_simulation
from modules.radio.engine import SimulationEngine
from modules.radio.schemas import SimulationSettings
from modules.radio.storage import load_simulation
from modules.radio.testing import TEST_VARIANT, noisy_free_space_solver
from modules.scene.builder import SceneBuilder
from modules.scene.schemas import SceneConfig
from modules.scene.testing import make_two_room_building, two_room_config_dict

ROOT = Path(__file__).resolve().parents[2]
BID = "bld_synthetic01"
CSV_OK = "X,y_m,Z,RSSI_dBm,device\n1.0,2.0,1.2,-55.5,phone\n2,3,1.2,-60,\n"


@pytest.fixture
def ref(tmp_path):
    make_two_room_building(tmp_path, BID)
    cfg = SceneConfig.model_validate(two_room_config_dict(str(ROOT / "configs" / "radio_materials.yaml")))
    assert SceneBuilder(tmp_path, ROOT).build(BID, cfg).ok
    r = SimulationEngine(tmp_path, solver=noisy_free_space_solver).run(
        BID, settings=SimulationSettings(repeats=2)).record
    assert r.variant == TEST_VARIANT
    return tmp_path, r.simulation_id


# ----------------------------------------------------------------- CSV
def test_parse_csv_aliases_and_optional_columns():
    acc, rej, n = parse_csv(CSV_OK)
    assert n == 2 and rej == [] and acc[0].rss_dbm == -55.5 and acc[0].device == "phone" and acc[1].device is None


@pytest.mark.parametrize("row,reason", [("1,2,1.2,abc", "could not convert"), ("1,2,1.2,", "empty"),
                                        ("nan,2,1.2,-50", "finite"), ("1,2,1.2,-500", "greater than or equal"),
                                        ("1,2,1.2,99", "less than or equal")])
def test_parse_csv_rejects_bad_rows(row, reason):
    acc, rej, _ = parse_csv("x,y,z,rss_dbm\n1,1,1.2,-50\n" + row + "\n")
    assert len(acc) == 1 and rej[0].row == 2 and reason in rej[0].reason


def test_parse_csv_file_errors():
    with pytest.raises(MeasurementError, match="missing required"):
        parse_csv("x,y,rss_dbm\n1,2,-50\n")
    with pytest.raises(MeasurementError, match="no header"):
        parse_csv("")


def test_import_store_load_roundtrip(tmp_path):
    f = tmp_path / "campaign.csv"
    f.write_text(CSV_OK + "1,1,1.2,oops\n")
    mset, d = import_csv(tmp_path, f, building_id=BID, kind="real", source="survey-2026-12", tx_id="AP_001",
                         frequency_hz=5e9)
    assert mset.kind == "real" and mset.n_rows == 3 and mset.n_accepted == 2 and mset.n_rejected == 1
    assert mset.file_sha256 and mset.provenance["original_file"] == "campaign.csv"
    assert "ROWS_REJECTED" in {i.code for i in mset.issues}
    m2, rows = load_set(tmp_path, mset.set_id)
    assert m2 == mset and [r.rss_dbm for r in rows] == [-55.5, -60.0]
    assert [s.set_id for s in list_sets(tmp_path, BID)] == [mset.set_id]
    (d / "measurements.csv").write_text((d / "measurements.csv").read_text() + "9,9,1.2,-40,,,\n")
    with pytest.raises(MeasurementError, match="modified"):
        load_set(tmp_path, mset.set_id)


def test_import_refuses_mostly_invalid_and_empty(tmp_path):
    f = tmp_path / "bad.csv"
    f.write_text("x,y,z,rss\n1,1,1,-50\n1,1,1,x\n1,1,1,y\n")
    with pytest.raises(MeasurementError, match="rejected"):
        import_csv(tmp_path, f, building_id=BID, kind="real", source="s", tx_id="AP", frequency_hz=5e9)
    f.write_text("x,y,z,rss\n1,1,1,x\n")
    with pytest.raises(MeasurementError, match="no valid row"):
        import_csv(tmp_path, f, building_id=BID, kind="real", source="s", tx_id="AP", frequency_hz=5e9)


# ----------------------------------------------------------------- synthetic
def test_synthetic_sampling_values_labels_and_determinism(ref):
    storage, sid = ref
    _, arr = load_simulation(storage, sid)
    mset, ms = sample_from_simulation(storage, sid, ratio=0.1, seed=3)
    assert mset.kind == "simulated" and mset.source == sid and "SIMULATED" in mset.description
    assert mset.provenance["seed"] == 3 and mset.provenance["noise_std_db"] == 0.0
    cells = np.asarray(mset.provenance["cell_flat_indices"])
    elig = (arr["indoor"] & ~arr["obstacle"]).ravel()
    assert elig[cells].all() and len(ms) == len(cells) == round(0.1 * elig.sum())
    np.testing.assert_allclose([m.rss_dbm for m in ms], arr["received_power_dbm"][0].ravel()[cells], atol=1e-4)
    _, ms2 = sample_from_simulation(storage, sid, ratio=0.1, seed=3, save=False)
    assert [m.x_m for m in ms] == [m.x_m for m in ms2]
    _, ms3 = sample_from_simulation(storage, sid, ratio=0.1, seed=4, save=False)
    assert [m.x_m for m in ms] != [m.x_m for m in ms3]
    assert load_set(storage, mset.set_id)[0].set_id == mset.set_id


def test_synthetic_noise_statistics(ref):
    storage, sid = ref
    _, clean = sample_from_simulation(storage, sid, count=100, seed=1, save=False)
    _, noisy = sample_from_simulation(storage, sid, count=100, seed=1, noise_std_db=4.0, save=False)
    d = np.array([a.rss_dbm - b.rss_dbm for a, b in zip(noisy, clean, strict=True)])
    assert abs(d.mean()) < 1.0 and 3.0 < d.std() < 5.0
    assert all(m.uncertainty_db == 4.0 for m in noisy)


def test_synthetic_sampling_errors(ref):
    storage, sid = ref
    for kw, msg in (({"ratio": 0.1, "count": 5}, "exactly one"), ({}, "exactly one"),
                    ({"count": 10**6}, "eligible"), ({"ratio": 0.1, "tx_id": "AP_X"}, "not in simulation"),
                    ({"ratio": 0.1, "noise_std_db": -1}, ">= 0")):
        with pytest.raises(SamplingError, match=msg):
            sample_from_simulation(storage, sid, save=False, **kw)
