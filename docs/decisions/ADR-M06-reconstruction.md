# ADR (M06) - Measurements and graph-based reconstruction

- Status: Accepted (M06). Date: 2026-12-01.

1. **Measurement sets are immutable files with provenance and a kind label** (`real` / `simulated`) plus SHA-256;
   simulated sets record simulation id, seed, ratio, noise and the sampled cells.
2. **A separate radio measurement graph on the receiver grid** (not the M03 BIM graph): nodes = indoor non-obstacle
   cells, so reconstruction and evaluation share the M05 grid cell by cell.
3. **Obstacle-aware edges from geometry**, not from room labels: footprints of every scene solid at the plane height;
   three modes (plain / weak / cut) compared experimentally rather than chosen a priori. Default `weak` (alpha 0.1).
4. **Laplacian regularisation as reference baseline** with counts as data weights; unobservable components return NaN.
   Nearest-measurement and global-mean baselines are always reported beside it.
5. **Experiments do not store per-draw sets** (in-memory sampling); one table, report and plot per experiment.
6. **Evaluation against a SIMULATED reference with its measured noise level** (M05 repeats); labels everywhere.
