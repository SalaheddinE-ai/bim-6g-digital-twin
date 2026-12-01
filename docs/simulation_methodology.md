# Simulation methodology (M05)

All values produced by M05 are **SIMULATED**: NVIDIA Sionna RT ray tracing on a BIM-derived scene whose
radio materials are **assumptions** (docs/limitations.md #29). They are not measurements and are not
calibrated against measurements.

## Engine and inputs
- Engine: Sionna RT `RadioMapSolver` (shoot-and-bounce, Monte-Carlo ray sampling), Sionna RT 2.x on Mitsuba 3 /
  Dr.Jit. Backend (Mitsuba variant) chosen per process by `modules.radio.probe` (ADR-002): `llvm_ad_mono_polarized`
  (CPU) or `cuda_ad_mono_polarized` (GPU/OptiX). The variant is recorded with every simulation.
- Scene: an M04 package (one object per BIM element, ITU-R P.2040 materials via `itu-radio-material`).
- Frequency, transmitters (position, power, orientation), antenna arrays and receiver grid are SCENE properties
  (`configs/scene.yaml`); a change requires a new scene (new `scene_id`). Ray-tracing parameters default to the
  scene's `ray_tracing` block and can be overridden per simulation (`configs/simulation.yaml`).

## Metric definitions and units
| Metric | Definition | Unit |
|---|---|---|
| `path_gain` | Sionna `RadioMap.path_gain`: cell-averaged sum of squared path amplitudes for unit transmit power, including TX/RX antenna patterns | linear, dimensionless |
| `path_gain_db` | 10 log10(path_gain); -inf where no ray reached the cell | dB |
| `path_loss_db` | -path_gain_db; a propagation loss only because antennas are isotropic (0 dBi) | dB |
| `received_power_dbm` | P_tx[dBm] + path_gain_db | dBm |
| `best_tx` | argmax over TX of received power; -1 if none | index |
| `coverage_fraction(T)` | share of indoor, non-obstacle cells with best received power >= T; cells without signal are NOT covered | ratio |
| channel gain | not computed: radio maps give power gains, not per-path complex coefficients (PathSolver, future) | - |

Cross-check: `received_power_dbm` is compared with Sionna's own `RadioMap.rss` (W -> dBm); differences > 0.1 dB
raise `RSS_CROSSCHECK`.

## Cells and masks
- Grid = M04 `receiver_grid` (horizontal plane, `height_m` above the storey of the first TX). Solver cell centres
  must match the M04 grid within 1 mm (checked every run) so that before/after maps (M07) are comparable cell by cell.
- `indoor`: cell centre inside an M02 IfcSpace volume crossing the plane. `obstacle`: inside a closed radio solid.
  All statistics are over indoor, non-obstacle cells.
- A cell without any ray (`-inf`) is "not reached with these settings", not a measured zero. If fewer than
  `min_indoor_signal_fraction` of indoor cells are reached, `LOW_INDOOR_SIGNAL_FRACTION` is raised.

## Validation against known answers (`scripts/validate_radio_model.py`)
1. **Free space vs Friis**: path gain on a plane 8 m from an isotropic TX vs (lambda / 4 pi d)^2.
   Validates the path-gain definition, units and grid geometry.
2. **Single wall, normal incidence**: loss of one wall modelled as (a) a single surface, (b) a closed solid with
   full material thickness (what M02/M04 produce), (c) a closed solid with half thickness, compared with the analytic
   ITU-R P.2040 single-layer slab loss (eqs. 37-38; eta = a f^b - j 17.98 c f^d / f). Quantifies limitation #30.

## Reproducibility
Every run stores the complete configuration (scene id and hashes, materials, TX, arrays, grid, effective ray-tracing
parameters, seed, settings hash, backend variant, software versions, timings) in `simulation.json`.
`reproduce(sim_id)` re-runs from that record and compares maps cell by cell (signal-mask agreement, |dB| differences).
Bit-identical results are expected only for the same backend and seed; LLVM and CUDA differ statistically
(`scripts/compare_backends.py`). Timings measured under WSL2 (especially CUDA/OptiX) are not representative of native
performance and must not be reported as benchmarks.

## Wall model (M04 r4)
BIM elements are closed solids; Sionna RT applies the ITU-R P.2040 slab model (material thickness) at every surface a
ray crosses, so a wall is crossed as two slabs. Measured: `full` thickness = 2.0x the single-slab loss in dB.
Default `calibrated`: per-face thickness d_eff with 2 L(d_eff) = L(d) at normal incidence and the scene frequency.
Exact at normal incidence; residual (TE, 5 GHz) at 45 deg: concrete +1.0, plasterboard -0.4, wood -0.2, glass -1.8 dB;
at 60 deg up to -3.4 dB (glass). Reflections from the front face use the per-face thickness and are not yet
validated against P.2040 reflection coefficients.

## Monte-Carlo uncertainty and repeats (M05 r4)
`RadioMapSolver` estimates each cell by shooting `samples_per_tx` random rays; results converge slowly at weak,
deep cells (user's machine, calibrated walls, Lobby AP: coverage >= -82 dBm still +1.8 points from 3e7 to 1e8 rays,
and +4.7 points from depth 8 to 12). Rays are traced in one batch, so memory grows with `samples_per_tx`.

`repeats: k` runs the same simulation with seeds s, s+1, ..., s+k-1 and averages the linear path gain: the mean of k
independent unbiased estimates = one estimate with k x samples_per_tx rays, at the memory cost of one run.
Per cell, the standard error of that mean is converted to dB with the delta method (4.343 SE / mean) and stored as
`path_gain_sem_db`. Coverage is reported with an interval: *surely covered* (P - 2 SE >= T) to *possibly covered*
(P + 2 SE >= T), ~95% under a normal approximation; cells without any ray are never covered. With `repeats: 1` the
Monte-Carlo error is UNKNOWN (not zero) and no interval is given. `coverage_by_repeats` is the coverage of the running
mean after 1..k repeats (a convergence curve inside one simulation). Cells reached in some repeats but not all are
counted (`indoor_cells_partial_signal`): a non-zero value means the result is still sampling-limited.

Note: the interval covers Monte-Carlo noise only - not material, geometry, depth-truncation or model errors.
