# Checkpoint - M06 Measurement management & radio-map reconstruction (2026-12-01)

## 1. Objective
Import and validate sparse radio measurements (real or simulated, always labelled), build a wall-aware radio
measurement graph, reconstruct full radio maps with a documented graph baseline, and quantify the error versus
measurement density against the M05 simulated reference.

## 2. Architecture
`modules/measurements/` (schemas, CSV import/storage with hashes, synthetic sampling) - `modules/reconstruction/`
(graph: receiver-grid nodes, 8-neighbour edges, obstacle footprints at the plane height, plain/weak/cut; solver:
Laplacian regularisation, nearest and mean baselines, metrics; engine: mapping, labels, storage, experiments).
Grid, masks and footprints come from the M04 scene / M05 simulation; nothing is shared with the M03 BIM graph.

## 3. Files
docs/modules/M06_measurements_reconstruction.md (files and contracts).

## 4. Dependencies
scipy 1.18.1 (sparse solver, kd-tree; already in the lock via sionna-rt), declared in the `recon` extra.

## 5. Key decisions
docs/decisions/ADR-M06-reconstruction.md: immutable labelled sets; separate radio graph on the M05 grid; geometric
obstacle edges compared experimentally; unobservable = NaN; fair comparison on common nodes; defaults from data.

## 6. Tests executed
`python -m pytest`: 446 passed, 1 skipped (BLOCKED: CUDA/OptiX). Experiments exp_20261201T173923 (r1) and
exp_20261201T174704 (r2). Mutation check: 14/14.

## 7. Actual results
See the results table in docs/modules/M06_measurements_reconstruction.md: graph RMSE 8.31 dB (0.5 %) -> 3.68 dB
(20 %) with `weak`; nearest 10.06 -> 5.02 dB; global mean ~14 dB. All errors are against a SIMULATED reference.

## 8. Acceptance criteria
All PASS (table in the module doc).

## 9. Known limitations
docs/limitations.md #46-49: no real measurements yet; smoothing flattens the AP peak and cannot model wall loss;
2-D plane, one storey, one transmitter per set; i.i.d. synthetic noise.

## 10. Next module
M07 - Scenario management (door open/closed, partition add/remove), building on M04 scene versions and M05
simulations; M06 provides map comparison and reconstruction for before/after analysis.
