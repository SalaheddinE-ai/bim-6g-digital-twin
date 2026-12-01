# M05 - Radio Simulation Engine

## Responsibility
Run real Sionna RT radio-map simulations on M04 scenes, compute explicitly defined metrics, store results with full
metadata, detect and record failures, reproduce a stored run. Validate the radio model against analytic references.
Make the GPU (CUDA/OptiX) backend usable on WSL2.

## Contract
`SimulationEngine(storage_root).run(building_id, scene_id=None, settings=SimulationSettings()) -> SimulationResult`
`SimulationEngine(storage_root).reproduce(simulation_id) -> (SimulationResult, comparison dict)`

| Input | Notes |
|---|---|
| `storage/scenes/<building_id>/<scene_id>/` (M04) | must be VALID with all meshes present |
| `configs/simulation.yaml` | backend, ray-tracing overrides, coverage thresholds |
| M02 space volumes (via the scene manifest) | indoor mask |

| Output `storage/simulations/<building_id>/<simulation_id>/` | Content |
|---|---|
| `simulation.json` | `SimulationRecord`: ids, hashes, materials, TX, arrays, grid, effective ray tracing, backend variant, software, timings, summary, issues, error |
| `radiomap.npz` | `path_gain` [n_tx,ny,nx] linear, `received_power_dbm`, `best_tx`, `cell_centers`, `indoor`, `obstacle`, `tx_ids`, `rss_w` |
| `report.md`, `radiomap.png` | human-readable; PNG shows indoor cells only, labelled SIMULATED |
| `reproduction.json` | only for reproduction runs |

## Files
| File | Role |
|---|---|
| `modules/radio/schemas.py` | settings, record, summary, metric definitions |
| `modules/radio/metrics.py` | pure numpy: dB, validation of solver output, Prx, best TX, stats, coverage, map comparison, Friis |
| `modules/radio/masks.py` | indoor / obstacle cell masks |
| `modules/radio/solver.py` | the only Sionna call (RadioMapSolver) |
| `modules/radio/engine.py` | orchestration, FAILED records, reproduction, report |
| `modules/radio/storage.py` | file layout, save/load |
| `modules/radio/validation.py` | Friis + single-wall experiments, ITU-R P.2040 reference |
| `scripts/run_simulation.py`, `validate_radio_model.py`, `compare_backends.py` | CLIs |
| `scripts/setup_optix_wsl.sh`, `scripts/check_gpu.py` | GPU enablement and diagnostics (ADR-002 addendum) |

## Failure handling
Input problems (unknown/INVALID scene, missing meshes, too many cells, invalid settings) raise `SimulationError`
before anything runs. Solver and result problems (Sionna error, wrong shape, NaN, path gain > 1, grid mismatch) produce
a `FAILED` record with the error, saved like a successful one.

## Tests
- `tests/unit/test_radio_simulation.py` (19): metrics, settings, masks on the synthetic building, persistence and
  reload, reproduction logic, FAILED records, bad solver output, input validation, P.2040 physics (thin slab,
  monotonicity, lossless half-wave resonance, permittivity from first principles), unusable Sionna = BLOCKED (no record). Orchestration tests replace the
  solver with a TEST-ONLY analytic stand-in (labelled in the record); they never count as radio-engine evidence.
- `tests/integration/test_radio_simulation.py` (8, real Sionna): completes with a recorded variant, dimensions and
  value range, partition attenuates, P_tx+PG = Sionna rss, reproduction, real engine failure recorded, Friis and
  single-wall validation, real building (NOT RUN without a scene).
- Mutation check: 17 deliberate breaks, 17 caught.

## Acceptance (to be filled from the user's machine)
| Criterion | Evidence | Status |
|---|---|---|
| Small real Sionna RT simulation produces a valid radio map | integration tests + `run_simulation.py` | pending |
| Metrics defined, units explicit, cross-checked | Friis test, rss cross-check | pending |
| Metadata complete, save/reload, reproduction | unit + integration | unit PASS (sandbox) |
| Failures detected and recorded | unit + integration | unit PASS (sandbox) |
| Wall model quantified | `validate_radio_model.py` | pending |
| GPU backend | `setup_optix_wsl.sh`, `check_gpu.py`, `compare_backends.py`, `test_sionna_probe.py::cuda` | pending |
