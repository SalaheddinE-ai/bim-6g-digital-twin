# Radio-map reconstruction methodology (M06)

## Data labels (always shown)
| Item | Label |
|---|---|
| Measurements | **REAL** (device) or **SIMULATED** (sampled from an M05 simulation), per measurement set |
| Reference | **SIMULATED ground truth within the experiment** (M05 Sionna RT run) - not real-world truth |
| Output | **RECONSTRUCTED ESTIMATE** |

## Measurements
CSV `x_m, y_m, z_m, rss_dbm [, uncertainty_db, timestamp, device]` in the M02 mesh frame. Rows with
non-numeric, non-finite or implausible values (outside [-150, 30] dBm) are rejected with a reason; the file is refused
when more than 50 % of rows are invalid. Each set stores kind, source, transmitter, frequency, provenance and the
SHA-256 of the stored file (later modification is detected). Synthetic sets sample eligible cells (indoor,
non-obstacle, with signal) of a simulation uniformly without replacement (seeded) and may add Gaussian noise.

## Radio measurement graph (separate from the M03 BIM spatial graph)
Nodes = indoor, non-obstacle receiver-grid cells (M05 masks). Edges = 8-neighbour grid adjacency, weight 1/distance.
The scene solids are sliced by the receiver plane; an edge whose segment intersects a footprint crosses an obstacle
(wall, door, window, column) and is kept (`plain`), damped (`weak`, weight x alpha) or removed (`cut`).

## Baseline estimator: graph Laplacian regularisation
    minimise_x ||M (x - y)||^2 + lambda x^T L x,   M_ii = sqrt(c_i)
c_i = number of measurements in node i, y_i their mean (dBm), L = D - W. Normal equations (C + lambda L) x = C y,
C = diag(c), solved with a sparse direct solver. For lambda > 0 the system is symmetric positive definite on every
graph component that contains a measurement; components without one are not determined (L has constant null space)
and are returned as NaN (*unobservable*), never filled with an invented value. Limits: lambda -> 0 interpolates the
data (harmonic interpolation between measurements), lambda -> infinity gives the mean of the measurements.
Smoothing is done in dB. This is a documented reference baseline, not the only or best reconstruction method.

Mapping: a measurement belongs to the grid cell that contains its (x, y); measurements outside the grid or in a
non-node cell are rejected and counted; |z - plane| > 0.5 m is flagged.

## Evaluation
Errors (estimate - reference, dB) on **held-out** nodes (not measured) and on all nodes: RMSE, MAE, bias, |error|
p50/p90/p95/max, coverage (share of requested nodes with an estimate). Two baselines on the same draw: nearest
measurement (Euclidean, ignores walls) and global mean. Experiments sweep measurement ratio x lambda x wall mode x
noise, averaged over seeds; the best (mode, lambda) per ratio is reported next to the baselines, together with the
RMS Monte-Carlo standard error of the reference on the held-out nodes: errors below that level are not resolvable.

## Fair comparison (r2)
Methods that leave nodes unestimated (`cut`) cannot be ranked against full-coverage methods on their own covered
nodes. Each experiment draw therefore also scores every (mode, lambda) and both baselines on the common held-out
nodes estimated by all of them; coverage is always reported next to the error. A best hyper-parameter at the edge
of the tested grid is flagged as not bracketed.
