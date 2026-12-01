# Checkpoint - M05 Radio Simulation Engine (2026-12-01)

## 1. Objective
Real Sionna RT radio-map simulations on M04 scenes, with defined metrics, full metadata, failure records,
reproduction, validation against analytic references, and a measured Monte-Carlo uncertainty.

## 2. Architecture
`modules/radio/`: schemas (settings, record, metric definitions) - metrics (pure numpy) - masks (indoor/obstacle cells
from M02 spaces and closed solids) - solver (the only Sionna call, RadioMapSolver) - engine (orchestration, repeats,
FAILED records, reproduce, report) - storage (simulation.json + radiomap.npz) - validation (Friis, single wall).
Backend per process via `modules.radio.probe` (ADR-002). Wall physics in `modules/scene/p2040.py` (M04).

## 3. Files
See docs/modules/M05_radio_simulation.md (files table) and revisions r2-r4; M04 r4 for the wall model.

## 4. Dependencies
No new dependency. sionna-rt 2.2.0 (lock), mitsuba 3.9.1, drjit 1.5.0; matplotlib optional (PNG).

## 5. Key decisions
Radio maps via RadioMapSolver; metrics computed from path_gain with written definitions; statistics over indoor
non-obstacle cells only; failed runs are records, unusable environment = BLOCKED; wall model `calibrated`
(two faces = one ITU-R P.2040 slab); repeats with consecutive seeds for convergence and uncertainty.

## 6. Tests executed
`python -m pytest` (user's machine): 409 passed, 1 skipped (BLOCKED: CUDA/OptiX).
`validate_radio_model.py`, `sweep_simulation.py` (r2-r4), `run_simulation.py --max-depth 16 --repeats 5`.
Mutation checks: M05 17 + wall model 8 + repeats 6 = 31/31 caught.

## 7. Actual results
Friis deviation median -0.004 dB (max 0.008). Wall: full = 2.0x; calibrated within 0.02 dB of P.2040 (concrete
24.689/24.683, plasterboard 4.560/4.573, wood 1.324/1.320, glass 2.869/2.887). Depth 12/16/20 at 3x1e8:
89.8/90.8/90.9 %. Reference `sim_20261201T171333550686_eab987a3`: coverage >= -82 dBm 91.0 % [88.2..93.2],
>= -75 dBm 76.7 % [74.9..79.3], >= -67 dBm 59.4 % [58.9..60.2]; median best Prx -61.7 dBm; SE median 0.092 dB.

## 8. Acceptance criteria
All PASS except GPU backend: BLOCKED (OptiX absent in WSL2; optional - CPU reference run = 101 s).

## 9. Known limitations
docs/limitations.md #36-45: materials are assumptions; calibrated wall model exact only at normal incidence
(up to 3.4 dB at 60 deg for glass), reflections not validated; single receiver plane; diffraction off;
interval = Monte-Carlo noise only; one building and AP validated.

## 10. Next module
M06 - Measurement management & graph-based reconstruction. Inputs: reference simulation above (simulated ground
truth, per-cell SE), M04 grid and masks, M02/M03 geometry for wall-aware graph edges.
