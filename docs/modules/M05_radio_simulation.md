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
- `tests/unit/test_radio_simulation.py` (20): metrics, settings, masks on the synthetic building, persistence and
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

## Revision r2 (2026-12-01) - first run on the user's machine
- 379 passed, 1 failed: `test_physics_validation_free_space_and_single_wall` - Sionna `ValueError: Name 'wall' is
  already used by another item of the scene`. Sionna keeps objects, radio materials and radio devices in ONE name
  space (shape `mesh-wall` and material `mat-wall` both become `wall`). Fixed in the validation scenes; a generic guard
  `check_sionna_names()` now runs on every scene XML M04 writes, and M04 rejects a transmitter id equal to an object
  or material name (`TX_NAME_COLLISION`). Regression tests in both modules.
- First real-building simulation (AP_001 in Electrical 125, 5.7 m2; 1e6 samples, depth 5, LLVM, solver 0.22 s):
  COMPLETED, 6480 indoor cells, **692 reached (10.7%)**, median best Prx -71.6 dBm. Too few cells reached to interpret
  coverage (`LOW_INDOOR_SIGNAL_FRACTION`). `scripts/sweep_simulation.py` separates sampling/depth limits;
  `configs/scene_ap_lobby.yaml` places the AP in Lobby 102 (checked VALID by M04, located by M03).

## Revision r3 (2026-12-01) - results from the user's machine and wall-model fix
- 383 passed, 1 BLOCKED (CUDA/OptiX).
- Validation (LLVM, 4e6 samples, 2.96 s): Friis median deviation -0.004 dB (max 0.008 dB); single-surface wall vs
  ITU-R P.2040: concrete 24.699/24.683, plasterboard 4.581/4.573, wood 1.327/1.320, glass 2.896/2.887 dB;
  solid_full / plane = 2.0 for all four. -> M04 r4 `wall_model: calibrated`; validation gains `solid_calibrated`
  (integration test: within 0.3 dB of plane).
- Sweep (wall_model full, i.e. pre-r4): AP in Electrical 125: indoor cells reached 10.7% (1e6, depth 5) to 70.9%
  (1e7, depth 12); AP in Lobby 102: 60.2% to 94.3%. Coverage >= -82 dBm changes < 1 point from depth 8 to 12 but
  +10 points from 1e6 to 1e7 samples -> defaults depth 8, 1e7 samples; sweep now 1e7/3e7/1e8 with a convergence column.

