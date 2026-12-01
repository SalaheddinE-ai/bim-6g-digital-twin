# ADR (M05) - Radio simulation engine

- Status: Accepted (M05). Date: 2026-12-01.

1. **Radio maps via `RadioMapSolver`** on the M04 receiver plane (not per-receiver `PathSolver`): one call gives
   path gain for every cell; grid identical across scenarios for M07 comparisons. Channel impulse responses are out
   of scope.
2. **Metrics computed by us from `path_gain`** with written definitions; Sionna `rss` is used only as a cross-check.
3. **Statistics only over indoor, non-obstacle cells** (M02 space volumes, closed solids). Cells without rays are
   reported as such, never as zeros.
4. **A failed run is a record** (`status: FAILED`, error), stored like a successful one. Input errors raise before;
   an unusable environment (no Sionna / backend) raises `SionnaUnavailable` = BLOCKED and writes no record.
5. **Simulation id = UTC timestamp + settings hash**: every run is a new immutable record; the settings hash
   identifies runs that should be equivalent; `reproduce()` re-executes and compares.
6. **One Mitsuba variant per process**: backend comparison runs each backend in its own subprocess.
7. **Physics validated against analytic answers before results are interpreted** (Friis; ITU-R P.2040 slab).
8. **Solver injectable** only to test orchestration/failure paths; a stand-in result is labelled TEST-ONLY.

## Addendum r4 (2026-12-01) - repeats instead of ever larger single runs
9. Convergence needs >1e8 rays per TX on the real building, but Sionna traces all rays of a call at once (memory).
   Decision: average k runs with consecutive seeds; store every repeat (float32) + the mean + per-cell standard error.
   Gains: k x rays at constant memory, a measured per-cell uncertainty, and a convergence curve in one simulation.
   Needed by M06: a reconstruction cannot be scored more precisely than the noise of its simulated reference.
10. The coverage interval is Monte-Carlo-only and is labelled as such; Sionna `rss` cross-check applies to single runs.
11. Defaults from the sweep: depth 12, 1e8 samples (scene), repeats 1 (simulation.yaml); reference maps use >= 3.
