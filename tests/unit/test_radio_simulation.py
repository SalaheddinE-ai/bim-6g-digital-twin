"""M05 unit tests - metrics, settings, masks, storage, engine orchestration (NO Sionna).

The engine's real solver is Sionna RT (tests/integration/test_radio_simulation.py). Here the
solver is replaced only to test orchestration and failure handling; the analytic stand-in is
labelled variant="TEST-ONLY analytic free space" and is never used to claim the radio engine works.
"""

from __future__ import annotations

import warnings

import json
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from modules.radio import storage as st
from modules.radio.engine import SimulationEngine, SimulationError, effective_ray_tracing
from modules.radio.masks import compute_masks
from modules.radio.metrics import (
    SimulationResultError,
    best_tx,
    compare_maps,
    friis_path_gain,
    received_power_dbm,
    stats,
    summarize,
    to_db,
    validate_path_gain,
)
from modules.radio.schemas import SimulationSettings
from modules.radio.solver import SolverOutput
from modules.radio.validation import p2040_slab_loss_db
from modules.scene.builder import SceneBuilder
from modules.scene.receiver_grid import cell_centers
from modules.scene.schemas import SceneConfig
from modules.scene.sionna_loader import read_manifest
from modules.scene.testing import make_two_room_building, two_room_config_dict

ROOT = Path(__file__).resolve().parents[2]
BID = "bld_synthetic01"
TEST_VARIANT = "TEST-ONLY analytic free space"


# ----------------------------------------------------------------- metrics
def test_to_db_and_validation():
    assert to_db(np.array([1.0, 0.01, 0.0])).tolist() == [0.0, -20.0, -np.inf]
    with pytest.raises(SimulationResultError):
        to_db(np.array([-1.0]))
    ok = np.full((2, 3, 4), 1e-6)
    assert validate_path_gain(ok, 2, 3, 4).shape == (2, 3, 4)
    for bad, msg in (
        (np.full((2, 4, 3), 1e-6), "shape"),
        (np.full((2, 3, 4), np.nan), "non-finite"),
        (np.full((2, 3, 4), -1e-6), "negative"),
        (np.full((2, 3, 4), 2.0), "impossible"),
    ):
        with pytest.raises(SimulationResultError, match=msg):
            validate_path_gain(bad, 2, 3, 4)


def test_received_power_and_best_tx():
    pg = np.array([[[1e-6, 0.0]], [[1e-7, 0.0]]])  # 2 TX, 1x2 cells
    prx = received_power_dbm(pg, [20.0, 30.0])
    assert prx[0, 0, 0] == pytest.approx(-40.0) and prx[1, 0, 0] == pytest.approx(-40.0)
    assert np.isneginf(prx[:, 0, 1]).all()
    pg2 = np.array([[[1e-6, 0.0]], [[1e-9, 0.0]]])
    assert best_tx(received_power_dbm(pg2, [20, 20])).tolist() == [[0, -1]]


def test_stats_and_summary_indoor_only():
    assert stats(np.array([-np.inf])).n == 0
    pg = np.array([[[1e-6, 1e-8, 0.0, 1e-4]]])  # one TX, 1x4
    indoor = np.array([[True, True, True, False]])
    obstacle = np.array([[False, False, False, False]])
    s = summarize(pg, ["AP"], [20.0], indoor, obstacle, (-67.0, -82.0))
    assert s.indoor_cells == 3 and s.indoor_cells_with_signal == 2 and s.outdoor_cells == 1
    # -40 dBm and -60 dBm in, the no-signal cell counts as NOT covered, the outdoor -20 dBm cell is ignored
    assert s.coverage_fraction == {"-67": pytest.approx(2 / 3), "-82": pytest.approx(2 / 3)}
    assert s.best_received_power_dbm.max == pytest.approx(-40.0)
    s2 = summarize(pg, ["AP"], [20.0], indoor, np.array([[True, False, False, False]]), (-67.0,))
    assert s2.indoor_cells == 2 and s2.obstacle_cells == 1


def test_rss_crosscheck():
    pg = np.full((1, 2, 2), 1e-7)
    rss_w = 10 ** ((20 - 70 - 30) / 10) * np.ones((1, 2, 2))  # 20 dBm + (-70 dB) = -50 dBm
    s = summarize(
        pg, ["AP"], [20.0], np.ones((2, 2), bool), np.zeros((2, 2), bool), (-67.0,), rss_w
    )
    assert s.rss_crosscheck_max_abs_db == pytest.approx(0.0, abs=1e-9)


def test_compare_maps():
    a = np.full((1, 2, 2), 1e-6)
    b = a.copy()
    b[0, 0, 0] = 2e-6
    c = compare_maps(a, b)
    assert c["abs_diff_db_max"] == pytest.approx(10 * np.log10(2))
    assert c["signal_mask_agreement"] == 1.0
    b[0, 1, 1] = 0.0
    assert compare_maps(a, b)["signal_mask_agreement"] == pytest.approx(0.75)
    with pytest.raises(SimulationResultError):
        compare_maps(a, np.zeros((1, 3, 2)))


def test_compare_maps_no_signal_cells_do_not_warn():
    # cells without signal (path gain 0 -> NaN dB) on both sides must not trigger NaN arithmetic
    a = np.full((1, 2, 2), 1e-6)
    a[0, 0, 0] = 0.0
    b = a.copy()
    b[0, 1, 1] = 2e-6
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        c = compare_maps(a, b)
    assert c["cells_both_with_signal"] == 3
    assert c["abs_diff_db_max"] == pytest.approx(10 * np.log10(2))
    assert np.isfinite(c["abs_diff_db_median"])


def test_friis_reference():
    # 5 GHz, 10 m: 20log10(lambda/(4 pi d)) = -66.42 dB
    assert 10 * np.log10(friis_path_gain(10.0, 5e9)) == pytest.approx(-66.42, abs=0.01)


def test_p2040_permittivity_from_first_principles():
    """eta'' = sigma / (2 pi f eps0); ITU writes it as 17.98 sigma / f[GHz]. Concrete, 1 GHz."""
    from modules.radio.validation import p2040_permittivity

    eps0 = 8.8541878128e-12
    eta = p2040_permittivity("concrete", 1e9)
    assert eta.real == pytest.approx(5.24)
    assert -eta.imag == pytest.approx(0.0462 / (2 * np.pi * 1e9 * eps0), rel=1e-3)
    # sigma = c f^d: 5 GHz concrete conductivity 0.0462 * 5**0.7822
    assert -p2040_permittivity("concrete", 5e9).imag == pytest.approx(
        0.0462 * 5**0.7822 / (2 * np.pi * 5e9 * eps0), rel=1e-3)


def test_p2040_slab_physics():
    assert p2040_slab_loss_db("concrete", 1e-6, 5e9) == pytest.approx(0.0, abs=0.01)
    losses = [p2040_slab_loss_db("concrete", d, 5e9) for d in (0.05, 0.1, 0.2, 0.3)]
    assert all(b > a for a, b in zip(losses, losses[1:], strict=False))
    from modules.radio import validation as v

    # lossless slab of half a wavelength (in the material) is transparent (Fabry-Perot resonance)
    v.ITU_P2040_ABCD["_lossless"] = (4.0, 0.0, 0.0, 0.0)
    try:
        lam = 299_792_458.0 / 5e9
        assert v.p2040_slab_loss_db("_lossless", lam / (2 * 2.0), 5e9) == pytest.approx(
            0.0, abs=1e-9
        )
        assert v.p2040_slab_loss_db("_lossless", lam / (4 * 2.0), 5e9) > 0.5
    finally:
        del v.ITU_P2040_ABCD["_lossless"]


# ----------------------------------------------------------------- settings
def test_settings_validation_and_override():
    s = SimulationSettings(coverage_thresholds_dbm=(-82, -67))
    assert s.coverage_thresholds_dbm == (-67.0, -82.0)
    with pytest.raises(ValidationError):
        SimulationSettings(coverage_thresholds_dbm=())
    with pytest.raises(ValidationError):
        SimulationSettings(ray_tracing={"samples_per_tx": 10})
    with pytest.raises(ValidationError):
        SimulationSettings(frequency_hz=3e9)  # frequency belongs to the scene
    with pytest.raises(ValidationError):
        SimulationSettings(backend="opencl")
    from modules.scene.schemas import RayTracingSettings

    eff = effective_ray_tracing(
        RayTracingSettings(max_depth=5), SimulationSettings(ray_tracing={"max_depth": 2})
    )
    assert eff.max_depth == 2 and eff.samples_per_tx == RayTracingSettings().samples_per_tx


def test_repo_simulation_config_loads():
    import yaml

    SimulationSettings.model_validate(
        yaml.safe_load((ROOT / "configs" / "simulation.yaml").read_text())
    )


# ----------------------------------------------------------------- scene fixture
@pytest.fixture
def scene(tmp_path):
    make_two_room_building(tmp_path, BID)
    cfg = SceneConfig.model_validate(
        two_room_config_dict(str(ROOT / "configs" / "radio_materials.yaml"))
    )
    res = SceneBuilder(tmp_path, ROOT).build(BID, cfg)
    assert res.ok
    return tmp_path, res.scene_dir


def analytic_solver(scene_dir, manifest, rt, backend):
    """TEST-ONLY: Friis from each TX to each cell centre, walls ignored. Not a radio simulation."""
    c = cell_centers(manifest.receiver_grid)
    pg = np.stack(
        [
            friis_path_gain(
                np.linalg.norm(c - np.asarray(t.position), axis=-1), manifest.frequency_hz
            )
            for t in manifest.transmitters
        ]
    )
    return SolverOutput(
        path_gain=pg,
        rss_w=None,
        cell_centers=c,
        variant=TEST_VARIANT,
        seconds=0.0,
        software={"solver": "analytic test stand-in"},
    )


# ----------------------------------------------------------------- masks
def test_masks_indoor_from_m02_spaces(scene):
    _, sd = scene
    m = compute_masks(read_manifest(sd), sd)
    c = cell_centers(read_manifest(sd).receiver_grid)
    assert m.spaces_available and m.n_spaces_used == 1
    assert np.array_equal(m.indoor, c[..., 0] < 4.95)  # Room A space volume is x in [0, 4.95]


def test_masks_obstacle_cells(tmp_path):
    make_two_room_building(tmp_path, BID)
    d = two_room_config_dict(str(ROOT / "configs" / "radio_materials.yaml"))
    d["receiver_grid"]["resolution_m"] = (
        0.08  # cell centres at x = 0.04 + 0.08 k -> x = 5.00 in partition/door
    )
    res = SceneBuilder(tmp_path, ROOT).build(BID, SceneConfig.model_validate(d))
    m = compute_masks(res.manifest, res.scene_dir)
    c = cell_centers(res.manifest.receiver_grid)
    col = np.isclose(c[..., 0], 5.0)
    assert m.obstacle[col].all() and not m.obstacle[~col].any()


# ----------------------------------------------------------------- engine orchestration
def test_engine_run_persists_everything(scene):
    storage, sd = scene
    res = SimulationEngine(storage, solver=analytic_solver).run(BID)
    r = res.record
    assert res.ok and r.variant == TEST_VARIANT
    assert (
        r.scene_id == read_manifest(sd).scene_id
        and r.building_id == BID
        and r.scenario_id == "baseline"
    )
    assert r.frequency_hz == 5e9 and r.transmitters[0].id == "AP_001" and r.radio_materials
    assert (
        r.ray_tracing.max_depth == 3 and r.software["python"] and r.started_utc and r.finished_utc
    )
    assert {"radiomap", "report"} <= set(r.outputs)
    rec, arr = st.load_simulation(storage, r.simulation_id)
    assert rec == r
    g = r.receiver_grid
    assert arr["path_gain"].shape == (1, g.n_cells_y, g.n_cells_x)
    assert arr["best_tx"].shape == (g.n_cells_y, g.n_cells_x) and arr["tx_ids"].tolist() == [
        "AP_001"
    ]
    assert (
        r.summary.indoor_cells == int(arr["indoor"].sum())
        and r.summary.indoor_signal_fraction == 1.0
    )
    rep = (res.sim_dir / "report.md").read_text()
    assert "SIMULATED" in rep and r.simulation_id in rep


def test_engine_reproduce(scene):
    storage, _ = scene
    eng = SimulationEngine(storage, solver=analytic_solver)
    first = eng.run(BID, settings=SimulationSettings(ray_tracing={"samples_per_tx": 5000}))
    new, cmp = eng.reproduce(first.record.simulation_id)
    assert new.record.reproduces == first.record.simulation_id
    assert new.record.settings_sha256 == first.record.settings_sha256
    assert new.record.ray_tracing.samples_per_tx == 5000
    assert cmp["abs_diff_db_max"] == 0.0 and cmp["signal_mask_agreement"] == 1.0
    assert json.loads((new.sim_dir / "reproduction.json").read_text())["same_settings_sha256"]


def test_engine_records_solver_failure(scene):
    storage, _ = scene

    def broken(*_):
        raise RuntimeError("OptiX exploded")

    res = SimulationEngine(storage, solver=broken).run(BID)
    assert not res.ok and "OptiX exploded" in res.record.error
    rec, arr = st.load_simulation(storage, res.record.simulation_id)
    assert (
        rec.status == "FAILED" and arr == {} and "FAILED" in (res.sim_dir / "report.md").read_text()
    )


def test_engine_rejects_bad_solver_output(scene):
    storage, _ = scene

    def wrong_shape(scene_dir, manifest, rt, backend):
        out = analytic_solver(scene_dir, manifest, rt, backend)
        out.path_gain = out.path_gain[:, :-1, :]
        return out

    def shifted_grid(scene_dir, manifest, rt, backend):
        out = analytic_solver(scene_dir, manifest, rt, backend)
        out.cell_centers = out.cell_centers + 0.25
        return out

    r1 = SimulationEngine(storage, solver=wrong_shape).run(BID)
    assert not r1.ok and "shape" in r1.record.error
    r2 = SimulationEngine(storage, solver=shifted_grid).run(BID)
    assert not r2.ok and "deviate" in r2.record.error


def test_engine_input_validation(scene, tmp_path):
    storage, sd = scene
    eng = SimulationEngine(storage, solver=analytic_solver)
    with pytest.raises(SimulationError, match="not found"):
        eng.run(BID, scene_id="scn_nope")
    with pytest.raises(SimulationError, match="no scene"):
        SimulationEngine(tmp_path / "empty", solver=analytic_solver).run(BID)
    with pytest.raises(SimulationError, match="max_cells"):
        eng.run(BID, settings=SimulationSettings(max_cells=10))
    m = read_manifest(sd)
    (sd / m.objects[0].ply_relpath).unlink()
    with pytest.raises(SimulationError, match="missing"):
        eng.run(BID)
    bad = m.model_copy(update={"status": "INVALID"})
    (sd / "scene_manifest.json").write_text(bad.model_dump_json())
    with pytest.raises(SimulationError, match="INVALID"):
        eng.run(BID)


def test_low_signal_fraction_warning(scene):
    storage, _ = scene

    def dark(scene_dir, manifest, rt, backend):
        out = analytic_solver(scene_dir, manifest, rt, backend)
        out.path_gain = np.zeros_like(out.path_gain)
        out.path_gain[0, 0, 0] = 1e-6
        return out

    r = SimulationEngine(storage, solver=dark).run(BID).record
    assert r.status == "COMPLETED" and "LOW_INDOOR_SIGNAL_FRACTION" in {i.code for i in r.issues}


def test_unavailable_sionna_is_blocked_not_failed(scene):
    """Status labels: an unusable environment is BLOCKED; it must not produce a FAILED simulation record."""
    from modules.scene.sionna_loader import SionnaUnavailable

    storage, _ = scene

    def no_engine(*_):
        raise SionnaUnavailable("mitsuba not installed")

    with pytest.raises(SionnaUnavailable):
        SimulationEngine(storage, solver=no_engine).run(BID)
    assert not list((storage / "simulations").glob("*/*/simulation.json"))



# ----------------------------------------------------------------- Sionna name space (r2)
def test_validation_scenes_have_unique_sionna_names(tmp_path):
    """Regression (user's machine): shape "mesh-wall" and material "mat-wall" both became "wall"."""
    from modules.radio.validation import _write_scene
    from modules.scene.xml_writer import check_sionna_names, sionna_item_names

    for v in ("free", "plane", "solid_full", "solid_half"):
        xml = _write_scene(tmp_path / v, v, "concrete", 0.2).read_text()
        names = sionna_item_names(xml)
        assert len(names) == len(set(names)) and "tx" not in names
    old = ('<scene version="2.1.0"><bsdf type="itu-radio-material" id="mat-wall"/>'
           '<shape type="ply" id="mesh-wall"/></scene>')
    with pytest.raises(ValueError, match="name clash"):
        check_sionna_names(old)


# ----------------------------------------------------------------- repeats + uncertainty (M05 r4)
def test_combine_repeats_mean_and_standard_error():
    from modules.radio.metrics import DB_PER_LN, combine_repeats

    runs = [np.full((1, 1, 2), v) for v in (1e-6, 2e-6, 3e-6)]
    runs[0][0, 0, 1] = runs[1][0, 0, 1] = runs[2][0, 0, 1] = 0.0
    mean, sem_db = combine_repeats(runs)
    assert mean[0, 0, 0] == pytest.approx(2e-6) and mean[0, 0, 1] == 0.0
    sem = np.std([1e-6, 2e-6, 3e-6], ddof=1) / np.sqrt(3)
    assert sem_db[0, 0, 0] == pytest.approx(DB_PER_LN * sem / 2e-6)
    assert np.isnan(sem_db[0, 0, 1])  # no ray in any repeat: no error estimate
    m1, s1 = combine_repeats(runs[:1])
    assert np.array_equal(m1, runs[0]) and np.isnan(s1).all()  # one repeat: error UNKNOWN, not 0
    with pytest.raises(SimulationResultError):
        combine_repeats([])


def test_coverage_interval_bounds():
    from modules.radio.metrics import coverage_interval

    best = np.array([[-80.0, -83.0, -70.0, -np.inf]])
    sem = np.array([[1.5, 1.0, 0.1, np.nan]])
    region = np.ones((1, 4), bool)
    lo, hi = coverage_interval(best, sem, region, (-82.0,))["-82"]
    # -80 +-3 straddles -82 -> possibly; -83 +-2 reaches -81 -> possibly; -70 surely; no-signal never
    assert lo == pytest.approx(1 / 4) and hi == pytest.approx(3 / 4)
    lo1, hi1 = coverage_interval(best, np.full((1, 4), np.nan), region, (-82.0,))["-82"]
    assert lo1 == hi1 == pytest.approx(2 / 4)  # unknown error -> degenerate interval at the point value


def noisy_solver(scene_dir, manifest, rt, backend):
    """TEST-ONLY: Friis x seed-dependent multiplicative noise; emulates Monte-Carlo scatter."""
    out = analytic_solver(scene_dir, manifest, rt, backend)
    rng = np.random.default_rng(rt.seed)
    out.path_gain = out.path_gain * rng.uniform(0.7, 1.3, out.path_gain.shape)
    return out


def test_engine_repeats_average_store_and_report(scene):
    storage, _ = scene
    res = SimulationEngine(storage, solver=noisy_solver).run(
        BID, settings=SimulationSettings(repeats=4, ray_tracing={"seed": 10}))
    r = res.record
    assert res.ok and r.seeds == [10, 11, 12, 13]
    _, arr = st.load_simulation(storage, r.simulation_id)
    assert arr["path_gain_repeats"].shape[0] == 4 and arr["seeds"].tolist() == [10, 11, 12, 13]
    np.testing.assert_allclose(arr["path_gain"], arr["path_gain_repeats"].astype(np.float64).mean(0), rtol=1e-6)
    s = r.summary
    assert s.repeats == 4 and s.sem_db_median is not None and 0 < s.sem_db_median < 3
    lo, hi = s.coverage_interval["-82"]
    assert lo <= s.coverage_fraction["-82"] <= hi
    assert len(s.coverage_by_repeats["-82"]) == 4
    assert s.coverage_by_repeats["-82"][-1] == pytest.approx(s.coverage_fraction["-82"])
    assert s.rss_crosscheck_max_abs_db is None  # Sionna rss is per run, not for the mean
    assert "surely..possibly" in (res.sim_dir / "report.md").read_text()


def test_engine_single_repeat_flags_unknown_error(scene):
    storage, _ = scene
    r = SimulationEngine(storage, solver=noisy_solver).run(BID).record
    assert r.seeds == [r.ray_tracing.seed] and r.summary.repeats == 1 and r.summary.coverage_interval == {}
    assert "SINGLE_REPEAT" in {i.code for i in r.issues}


def test_repeats_reproducible_and_seed_sensitive(scene):
    storage, _ = scene
    eng = SimulationEngine(storage, solver=noisy_solver)
    first = eng.run(BID, settings=SimulationSettings(repeats=3))
    new, cmp = eng.reproduce(first.record.simulation_id)
    assert new.record.seeds == first.record.seeds and cmp["abs_diff_db_max"] == 0.0
    other = eng.run(BID, settings=SimulationSettings(repeats=3, ray_tracing={"seed": 99}))
    _, a = st.load_simulation(storage, first.record.simulation_id)
    _, b = st.load_simulation(storage, other.record.simulation_id)
    assert not np.allclose(a["path_gain"], b["path_gain"])


def test_repeats_bounds():
    with pytest.raises(ValidationError):
        SimulationSettings(repeats=0)
    with pytest.raises(ValidationError):
        SimulationSettings(repeats=1000)


def test_failure_in_any_repeat_fails_the_simulation(scene):
    storage, _ = scene
    calls = {"n": 0}

    def flaky(scene_dir, manifest, rt, backend):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("repeat 2 crashed")
        return noisy_solver(scene_dir, manifest, rt, backend)

    r = SimulationEngine(storage, solver=flaky).run(BID, settings=SimulationSettings(repeats=3)).record
    assert r.status == "FAILED" and "repeat 2 crashed" in r.error


def test_coverage_by_cumulative_repeats_is_a_running_mean():
    from modules.radio.metrics import coverage_by_cumulative_repeats

    # one TX at 0 dBm, two cells; threshold -82 dBm  <=> path gain 10**-8.2
    t = 10 ** -8.2
    runs = [np.array([[[2 * t, 0.5 * t]]]), np.array([[[0.2 * t, 0.5 * t]]]), np.array([[[0.2 * t, 2.5 * t]]])]
    curve = coverage_by_cumulative_repeats(runs, [0.0], np.ones((1, 2), bool), (-82.0,))["-82"]
    # running means: cell0 2t, 1.1t, 0.8t -> in, in, out ; cell1 0.5t, 0.5t, 1.17t -> out, out, in
    assert curve == [0.5, 0.5, 0.5]
    curve2 = coverage_by_cumulative_repeats(runs[:2] + [np.array([[[2 * t, 2.5 * t]]])], [0.0],
                                            np.ones((1, 2), bool), (-82.0,))["-82"]
    assert curve2 == [0.5, 0.5, 1.0]  # (2+0.2+2)/3 = 1.4t in, (0.5+0.5+2.5)/3 = 1.17t in
