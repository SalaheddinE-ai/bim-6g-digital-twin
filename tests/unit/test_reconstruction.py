"""M06 unit tests - radio measurement graph, Laplacian reconstruction, baselines, metrics, engine.

Mathematical checks use exact known answers (harmonic interpolation on a path, constants, PSD
Laplacian). Engine tests use a TEST-ONLY reference (analytic stand-in solver): plumbing only.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from modules.measurements.store import import_csv
from modules.measurements.synthetic import sample_from_simulation
from modules.radio.engine import SimulationEngine
from modules.radio.schemas import SimulationSettings
from modules.radio.testing import noisy_free_space_solver
from modules.reconstruction.engine import (
    ESTIMATE_LABEL,
    REFERENCE_LABEL,
    ExperimentSettings,
    ReconstructionEngine,
    ReconstructionSettings,
)
from modules.reconstruction.graph import (
    _segments_intersect,
    build_graph,
    edges_crossing,
    slice_mesh,
)
from modules.reconstruction.solver import (
    ReconstructionError,
    aggregate,
    error_metrics,
    global_mean,
    laplacian_reconstruct,
    nearest_measurement,
)
from modules.scene.builder import SceneBuilder
from modules.scene.schemas import SceneConfig
from modules.scene.testing import box, make_two_room_building, two_room_config_dict

ROOT = Path(__file__).resolve().parents[2]
BID = "bld_synthetic01"
NO_WALLS = np.zeros((0, 2, 2))


def grid(ny, nx, cell=0.5):
    c = np.zeros((ny, nx, 3))
    c[..., 0] = (np.arange(nx) + 0.5) * cell
    c[..., 1] = ((np.arange(ny) + 0.5) * cell)[:, None]
    c[..., 2] = 1.2
    return c


# ----------------------------------------------------------------- geometry
def test_slice_mesh_box_outline_and_vertex_on_plane():
    v, f = box((0, 0, 0), (1, 0.2, 3))
    s = slice_mesh(v, f, 1.2)
    assert len(s) == 8
    np.testing.assert_allclose(s.reshape(-1, 2).min(0), (0, 0)) and np.testing.assert_allclose(s.reshape(-1, 2).max(0), (1, 0.2))
    # vertices exactly on the plane count as just above it: a solid standing on the plane is not cut,
    # a plane an epsilon higher gives the full outline (documented rule, no degenerate segments)
    assert len(slice_mesh(v, f, 0.0)) == 0 and len(slice_mesh(v, f, 1e-6)) == 8
    assert len(slice_mesh(v, f, 5.0)) == 0


@pytest.mark.parametrize("p,q,a,b,hit", [
    ((0, 0), (1, 0), (0.5, -1), (0.5, 1), True),   # crossing
    ((0, 0), (1, 0), (0, 1), (1, 1), False),        # parallel
    ((0, 0), (1, 0), (1, 0), (1, 1), True),         # touching at an end point
    ((0, 0), (1, 0), (2, -1), (2, 1), False),       # disjoint
    ((0, 0), (1, 1), (0, 1), (1, 0), True),         # diagonals
])
def test_segment_intersection(p, q, a, b, hit):
    arr = [np.array([x], float) for x in (p, q, a, b)]
    assert bool(_segments_intersect(*arr)[0]) is hit


def test_wall_splits_graph_by_mode():
    region = np.ones((4, 6), bool)
    c = grid(4, 6)
    wall = np.array([[[1.5, -1.0], [1.5, 5.0]]])  # vertical wall between columns 2 and 3
    plain = build_graph(region, c, wall, wall_mode="plain")
    weak = build_graph(region, c, wall, wall_mode="weak", alpha=0.1)
    cut = build_graph(region, c, wall, wall_mode="cut")
    assert plain.n_components == weak.n_components == 1 and cut.n_components == 2
    # 8-connectivity: 4 horizontal + 3 + 3 diagonal edges cross the wall
    assert plain.crosses_wall.sum() == weak.crosses_wall.sum() == cut.n_wall_edges_removed == 10
    np.testing.assert_allclose(weak.weights[weak.crosses_wall], plain.weights[plain.crosses_wall] * 0.1)
    assert len(cut.edges) == len(plain.edges) - 10
    xs = edges_crossing(c.reshape(-1, 3)[[2], :2], c.reshape(-1, 3)[[3], :2], wall, (0, 0), 0.5, (4, 6))
    assert xs.tolist() == [True]


def test_graph_nodes_follow_region_and_connectivity():
    region = np.ones((3, 3), bool)
    region[1, 1] = False  # obstacle cell
    g4 = build_graph(region, grid(3, 3), NO_WALLS, wall_mode="plain", connectivity=4)
    g8 = build_graph(region, grid(3, 3), NO_WALLS, wall_mode="plain", connectivity=8)
    assert g4.n_nodes == g8.n_nodes == 8 and len(g4.edges) == 8 and len(g8.edges) == 12
    with pytest.raises(ValueError):
        build_graph(region, grid(3, 3), NO_WALLS, wall_mode="soft")


def test_laplacian_properties():
    g = build_graph(np.ones((5, 5), bool), grid(5, 5), np.array([[[1.25, -1], [1.25, 9]]]), wall_mode="weak")
    L = g.laplacian().toarray()
    np.testing.assert_allclose(L, L.T)
    np.testing.assert_allclose(L.sum(axis=1), 0, atol=1e-12)
    assert np.linalg.eigvalsh(L).min() > -1e-9


# ----------------------------------------------------------------- solver
def test_harmonic_interpolation_on_a_path():
    g = build_graph(np.ones((1, 11), bool), grid(1, 11), NO_WALLS, wall_mode="plain", connectivity=4)
    x = laplacian_reconstruct(g, np.array([0, 10]), np.array([-40.0, -60.0]), 1e-6)
    np.testing.assert_allclose(x, np.linspace(-40, -60, 11), atol=1e-3)


def test_constant_field_and_lambda_limit():
    g = build_graph(np.ones((6, 6), bool), grid(6, 6), NO_WALLS, wall_mode="plain")
    idx = np.array([0, 7, 20, 35])
    np.testing.assert_allclose(laplacian_reconstruct(g, idx, np.full(4, -70.0), 3.0), -70.0)
    vals = np.array([-50.0, -60.0, -70.0, -80.0])
    x_small = laplacian_reconstruct(g, idx, vals, 1e-8)
    np.testing.assert_allclose(x_small[idx], vals, atol=1e-4)  # lambda -> 0: data are interpolated
    x_big = laplacian_reconstruct(g, idx, vals, 1e8)
    np.testing.assert_allclose(x_big, vals.mean(), atol=1e-3)  # lambda -> inf: the mean everywhere


def test_duplicates_are_aggregated_with_counts():
    c, y = aggregate(np.array([2, 2, 5]), np.array([-50.0, -60.0, -70.0]), 6)
    assert c.tolist() == [0, 0, 2, 0, 0, 1] and y[2] == -55.0 and y[5] == -70.0
    g = build_graph(np.ones((1, 2), bool), grid(1, 2), NO_WALLS, wall_mode="plain", connectivity=4)
    x = laplacian_reconstruct(g, np.array([0, 0, 1]), np.array([-50.0, -50.0, -80.0]), 1e-9)
    np.testing.assert_allclose(x, [-50.0, -80.0], atol=1e-4)


def test_unobservable_components_are_nan_not_invented():
    region = np.ones((4, 6), bool)
    g = build_graph(region, grid(4, 6), np.array([[[1.5, -1.0], [1.5, 5.0]]]), wall_mode="cut")
    left = np.flatnonzero(g.xy[:, 0] < 1.5)
    x = laplacian_reconstruct(g, left[:2], np.array([-50.0, -52.0]), 1.0)
    assert np.isfinite(x[g.xy[:, 0] < 1.5]).all() and np.isnan(x[g.xy[:, 0] > 1.5]).all()


def test_solver_input_errors():
    g = build_graph(np.ones((2, 2), bool), grid(2, 2), NO_WALLS, wall_mode="plain")
    with pytest.raises(ReconstructionError, match="lambda"):
        laplacian_reconstruct(g, np.array([0]), np.array([-50.0]), 0.0)
    with pytest.raises(ReconstructionError, match="no measurement"):
        laplacian_reconstruct(g, np.array([], int), np.array([]), 1.0)


def test_baselines_and_error_metrics():
    g = build_graph(np.ones((1, 4), bool), grid(1, 4), NO_WALLS, wall_mode="plain", connectivity=4)
    idx, vals = np.array([0, 3]), np.array([-40.0, -70.0])
    assert nearest_measurement(g, idx, vals).tolist() == [-40.0, -40.0, -70.0, -70.0]
    assert global_mean(g, idx, vals).tolist() == [-55.0] * 4
    e = error_metrics(np.array([1.0, 2.0, np.nan, 4.0]), np.array([0.0, 0.0, 0.0, 0.0]), np.array([True, True, True, False]))
    assert e["n"] == 2 and e["n_requested"] == 3 and e["coverage"] == pytest.approx(2 / 3)
    assert e["rmse_db"] == pytest.approx(np.sqrt(2.5)) and e["mae_db"] == 1.5 and e["bias_db"] == 1.5
    assert error_metrics(np.full(2, np.nan), np.zeros(2), np.ones(2, bool))["n"] == 0


# ----------------------------------------------------------------- engine
@pytest.fixture
def ref(tmp_path):
    make_two_room_building(tmp_path, BID)
    cfg = SceneConfig.model_validate(two_room_config_dict(str(ROOT / "configs" / "radio_materials.yaml")))
    assert SceneBuilder(tmp_path, ROOT).build(BID, cfg).ok
    r = SimulationEngine(tmp_path, solver=noisy_free_space_solver).run(BID, settings=SimulationSettings(repeats=2)).record
    return tmp_path, r.simulation_id


def test_engine_run_records_labels_metrics_and_files(ref):
    storage, sid = ref
    mset, _ = sample_from_simulation(storage, sid, ratio=0.2, seed=0)
    res = ReconstructionEngine(storage).run(mset.set_id, ReconstructionSettings(lam=1.0, wall_mode="weak"))
    r = res.record
    assert r.reference_simulation_id == sid and r.reference_label == REFERENCE_LABEL and r.estimate_label == ESTIMATE_LABEL
    assert r.measurements_kind == "simulated" and "SIMULATED_MEASUREMENTS" in {i.code for i in r.issues}
    assert set(r.metrics) == {"graph_laplacian", "nearest_measurement", "global_mean"}
    assert r.metrics["graph_laplacian"]["held_out"]["n"] == r.graph["nodes"] - r.measured_nodes
    assert r.reference_noise_rms_db is not None and r.reference_noise_rms_db > 0
    for f in ("reconstruction.json", "estimate.npz", "report.md"):
        assert (res.out_dir / f).is_file()
    z = np.load(res.out_dir / "estimate.npz")
    assert z["estimate_dbm"].shape == z["region"].shape and np.isnan(z["estimate_dbm"][~z["region"]]).all()
    assert "SIMULATED ground truth" in (res.out_dir / "report.md").read_text()


def test_engine_rejects_and_flags_measurements(ref, tmp_path):
    storage, sid = ref
    f = tmp_path / "m.csv"
    f.write_text("x,y,z,rss\n1.0,1.0,1.2,-50\n2.0,2.0,3.5,-55\n8.0,3.0,1.2,-70\n50,50,1.2,-60\n4.0,3.0,1.2,-75\n")
    mset, _ = import_csv(storage, f, building_id=BID, kind="real", source="test", tx_id="AP_001", frequency_hz=5e9)
    r = ReconstructionEngine(storage).run(mset.set_id, reference_simulation_id=sid).record
    assert r.measurements_used == 3 and r.measurements_off_plane == 1
    assert r.measurements_rejected == {"outside_grid": 1, "outdoor_or_obstacle_cell": 1}  # (8,3) is room B: no space
    codes = {i.code for i in r.issues}
    assert {"MEASUREMENTS_NOT_ON_GRAPH", "MEASUREMENTS_OFF_PLANE"} <= codes and "SIMULATED_MEASUREMENTS" not in codes


def test_engine_without_reference_and_input_checks(ref, tmp_path):
    storage, _ = ref
    f = tmp_path / "m.csv"
    f.write_text("x,y,z,rss\n1.0,1.0,1.2,-50\n3.0,4.0,1.2,-58\n")
    mset, _ = import_csv(storage, f, building_id=BID, kind="real", source="t", tx_id="AP_001", frequency_hz=5e9)
    r = ReconstructionEngine(storage).run(mset.set_id).record
    assert r.reference_simulation_id is None and r.metrics == {} and r.unobservable_nodes == 0
    bad, _ = import_csv(storage, f, building_id=BID, kind="real", source="t", tx_id="AP_001", frequency_hz=3.5e9)
    with pytest.raises(ValueError, match="frequency"):
        ReconstructionEngine(storage).run(bad.set_id)
    with pytest.raises(ValidationError):
        ReconstructionSettings(wall_mode="soft")
    with pytest.raises(ValidationError):
        ReconstructionSettings(lam=0)


def test_experiment_outputs(ref):
    storage, sid = ref
    es = ExperimentSettings(ratios=(0.1, 0.3), lambdas=(0.1, 1.0), wall_modes=("plain", "cut"), seeds=(0, 1),
                            noise_std_db=(0.0,))
    agg, d = ReconstructionEngine(storage).experiment(sid, es)
    assert len(agg) == 2 * 2 * 2 and all(r["seeds"] == 2 for r in agg)
    meta = json.loads((d / "experiment.json").read_text())
    assert len(meta["rows"]) == 2 * 2 * 2 * 2 and "SIMULATED" in meta["measurements_label"]
    assert (d / "summary.csv").is_file() and "Best setting per density" in (d / "report.md").read_text()
    # with more measurements the error must not grow (same lambda/mode, mean over seeds)
    for mode in ("plain", "cut"):
        r = {x["ratio"]: x["graph_laplacian_rmse_db"] for x in agg if x["wall_mode"] == mode and x["lambda"] == 0.1}
        assert r[0.3] <= r[0.1] + 1e-9


def test_measurement_maps_to_the_cell_that_contains_it():
    """A point anywhere inside a cell (not only at its centre) belongs to that cell; outside -> rejected."""
    from modules.measurements.schemas import Measurement
    from modules.reconstruction.engine import _Context

    c = grid(2, 3)  # cells 0.5 m: x in [0,0.5),[0.5,1),[1,1.5); y in [0,0.5),[0.5,1)
    region = np.ones((2, 3), bool)
    region[1, 2] = False
    ctx = _Context(building_id="b", scene_id="s", scene_dir=Path("."), centers=c, region=region, z=1.2,
                   footprints=NO_WALLS, reference=None, reference_sem=None, reference_id=None)
    g = build_graph(region, c, NO_WALLS, wall_mode="plain")
    pts = [(0.01, 0.01), (0.49, 0.49), (0.51, 0.26), (1.49, 0.01), (1.3, 0.8), (-0.01, 0.2), (0.2, 1.01)]
    ms = [Measurement(x_m=x, y_m=y, z_m=1.2, rss_dbm=-50.0) for x, y in pts]
    idx, _, rejected, off = ReconstructionEngine.map_to_nodes(ctx, g, ms, 0.5)
    cells = g.node_cells[idx].tolist()
    assert cells == [0, 0, 1, 2]  # (0.49,0.49) stays in cell 0 although it is closer to the cell corner
    assert rejected == {"outside_grid": 2, "outdoor_or_obstacle_cell": 1} and off == 0


def test_experiment_fair_common_nodes_and_lambda_edge_warning(ref):
    """r2: every (mode, lambda) is also scored on the SAME held-out nodes; a best lambda at the edge of the
    tested range is flagged (the user's first run had lambda = 0.01, its minimum, best everywhere)."""
    storage, sid = ref
    es = ExperimentSettings(ratios=(0.05,), lambdas=(0.01, 0.1), wall_modes=("plain", "cut"), seeds=(0,),
                            noise_std_db=(0.0,))
    agg, d = ReconstructionEngine(storage).experiment(sid, es)
    rows = json.loads((d / "experiment.json").read_text())["rows"]
    common = {r["common_nodes"] for r in rows}
    assert len(common) == 1  # one draw -> one common node set for every (mode, lambda)
    n_common = common.pop()
    held = rows[0]["nodes"] - rows[0]["n_measurements"]
    cut_cov = min(r["graph_laplacian_coverage"] for r in rows if r["wall_mode"] == "cut")
    assert n_common <= round(cut_cov * held) and n_common > 0
    assert all(r["graph_laplacian_common_rmse_db"] is not None for r in rows)
    assert len({r["nearest_measurement_common_rmse_db"] for r in rows}) == 1
    rep = (d / "report.md").read_text()
    assert "COMMON held-out nodes" in rep
    best_lam = min(agg, key=lambda r: r["graph_laplacian_rmse_db"])["lambda"]
    flagged = "best lambda at the edge" in rep or "lambda -> 0 limit" in rep
    assert flagged == (best_lam in (0.01, 0.1))


def test_lambda_lower_edge_limit_note_vs_warning():
    from modules.reconstruction.engine import render_experiment

    meta = {"experiment_id": "e", "reference_simulation_id": "s", "reference_label": "L", "measurements_label": "M",
            "graph": {"weak": {"nodes": 1, "edges": 1, "components": 1, "wall_crossing_edges_kept": 0,
                               "wall_crossing_edges_removed": 0}}, "seconds": 0}

    def rows(rmse_small, rmse_next):
        base = {"noise_std_db": 0.0, "ratio": 0.1, "wall_mode": "weak", "n_measurements": 1, "nodes": 1,
                "reference_noise_rms_db": 0.5, "common_nodes": 1}
        return [dict(base, **{"lambda": 1e-5, "graph_laplacian_rmse_db": rmse_small}),
                dict(base, **{"lambda": 1e-3, "graph_laplacian_rmse_db": rmse_next}),
                dict(base, **{"lambda": 1.0, "graph_laplacian_rmse_db": 9.0})]

    assert "lambda -> 0 limit" in render_experiment(meta, rows(4.00, 4.01))  # converged: note, no warning
    rep = render_experiment(meta, rows(3.0, 4.0))  # still improving at the edge: warning
    assert "WARNING - best lambda at the edge" in rep


def test_repo_config_matches_code_defaults_and_experiment_findings():
    """configs/reconstruction.yaml must hold the defaults chosen from the M06 experiment (lambda 1.0 over-smoothed)."""
    import yaml

    cfg = yaml.safe_load((ROOT / "configs" / "reconstruction.yaml").read_text())
    s = ReconstructionSettings(**cfg["reconstruction"])
    assert s == ReconstructionSettings() and s.lam == 0.01 and s.wall_mode == "weak"
    es = ExperimentSettings(**{k: tuple(v) if isinstance(v, list) else v for k, v in cfg["experiment"].items()})
    assert min(es.lambdas) <= 1e-4 and s.lam in es.lambdas
