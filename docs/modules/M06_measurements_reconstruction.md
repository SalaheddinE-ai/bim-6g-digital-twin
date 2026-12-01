# M06 - Measurement management & radio-map reconstruction

## Contracts
| Function | Input | Output |
|---|---|---|
| `measurements.store.import_csv` | CSV + building, tx, kind, source, frequency | `storage/measurements/<building>/<set_id>/{measurement_set.json, measurements.csv}` |
| `measurements.synthetic.sample_from_simulation` | simulation id, ratio/count, seed, noise | SIMULATED set (stored or in memory) |
| `reconstruction.engine.ReconstructionEngine.run` | set id (+ reference simulation) | `storage/reconstructions/<building>/<rec_id>/{reconstruction.json, estimate.npz, report.md, reconstruction.png}` |
| `ReconstructionEngine.experiment` | reference simulation id + ExperimentSettings | `.../experiments/<exp_id>/{experiment.json, summary.csv, report.md, rmse_vs_density.png}` |

## Files
`modules/measurements/{schemas,store,synthetic}.py`, `modules/reconstruction/{graph,solver,engine}.py`,
`modules/radio/testing.py` (TEST-ONLY stand-in solvers), `modules/radio/storage.py::latest_reference`,
`configs/reconstruction.yaml`, `scripts/{import_measurements,generate_measurements,reconstruct,reconstruction_experiment}.py`.
Method: `docs/reconstruction_methodology.md`. Decisions: `docs/decisions/ADR-M06-reconstruction.md`.

## Real-building graph (scene scn_d719cadfe810, z = 1.2 m)
6480 nodes, 24828 edges (8-neighbour), 9205 obstacle footprint segments, 1982 edges crossing obstacles;
`cut` -> 44 components (largest 3192 cells: lobby + corridors). Graph build 0.05 s; one solve ~0.02 s.

## Tests
- `tests/unit/test_measurements.py` (12): CSV aliases, row rejection reasons, file errors, import/store/load,
  tamper detection, mostly-invalid refusal, synthetic values = reference cells, determinism, noise statistics, errors.
- `tests/unit/test_reconstruction.py` (20): slicing, segment intersection cases, wall modes (counts, weights,
  components), node selection, Laplacian symmetric/zero row sum/PSD, harmonic interpolation, lambda limits,
  duplicate aggregation, unobservable = NaN, solver errors, baselines and metrics, cell mapping near edges, engine
  labels/files/metrics, rejection and off-plane flags, no-reference mode, frequency check, experiment outputs.
- `tests/integration/test_reconstruction_real.py` (4, real Sionna reference from storage, NOT RUN without it):
  error falls with density, graph beats global mean (ratio >= 5 %), plain/weak estimate every node, every RMSE
  above the reference's own noise.
- Mutation check: 14/14 (one missed at first - floor vs round cell mapping - caught after a cell-edge test).

## Acceptance (to fill from the user's machine)
| Criterion | Status |
|---|---|
| CSV loading, coordinate/value validation, provenance | PASS (unit, sandbox) |
| Graph construction, connectivity, boundary-aware behaviour | PASS (unit + real geometry plumbing) |
| Reconstruction with synthetic data, missing measurements | PASS (unit) |
| RMSE/MAE, error vs density on the real reference | pending (`reconstruction_experiment.py`) |

## Revision r2 (2026-12-01) - first experiment on the user's machine, two design fixes
Run `exp_20261201T173923` (reference `sim_20261201T171333550686_eab987a3`, 3 seeds, 20 s): 445 tests passed incl. the
4 real-reference tests. Graph RMSE (held-out, best mode/lambda) falls from 8.00 dB (0.5 % measured) to 3.73 dB (20 %);
nearest-measurement 12.07 -> 5.06 dB, global mean ~14 dB; 4 dB noise adds 0.3-0.8 dB. Reference noise RMS 0.55 dB.
Two problems in the experiment design, fixed in r2 before any conclusion:
1. Best lambda = 0.01 for every row = the smallest value tested -> optimum not bracketed. Grid widened to
   1e-5 ... 1 (numerically checked on the real graph: finite, within the data range, fit -> data as lambda -> 0);
   the report now warns when the best lambda is at an edge of the grid.
2. `cut` errors were computed on fewer nodes (coverage 0.78 at 0.5 %) than `plain`/`weak` (1.0), excluding exactly
   the unmeasured rooms -> unfair comparison. Every (mode, lambda) and both baselines are now also scored on the
   COMMON held-out nodes of each draw (estimated by every mode); the report shows that table first.
