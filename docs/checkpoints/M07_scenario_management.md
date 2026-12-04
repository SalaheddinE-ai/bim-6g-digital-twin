# Checkpoint - M07 Scenario management (2026-12-04)

## 1. Objective
Controlled, versioned building modifications (door open/closed, add partition, remove partition) with traceable
lineage, never touching the original building data, producing modified scene inputs for M04/M05 and a gated
before/after radio comparison.

## 2. Architecture
`modules/scenarios/`: schemas (operations, ScenarioRecord), geometry_ops (pure operations + validation on the M02
GeometryModel), guid (deterministic IFC GlobalIds), manager (baseline snapshot, atomic immutable scenarios, integrity,
lineage, diff, reproduce, select, M04 scene build with grid pinning), compare (compatibility gate, difference
metrics, Student-t significance, per-space results, report). A scenario = modified copy of the M02 layout; M04 reads
it through an optional `geometry_dir`. Baseline = byte copy of M02, so its scene id equals the M04 reference scene.

## 3. Files
`docs/modules/M07_scenario_management.md` (files and contracts); ADR: `docs/decisions/ADR-M07-scenarios.md`.

## 4. Dependencies
None new (numpy, pydantic, PyYAML; scipy - already in the lock via sionna-rt - for the Student t quantile).

## 5. Key decisions
Records never deleted (flag + reason); door closed restores the original record (exact rollback); door open removes
the IfcDoor element (leaf + frame = one IFC mesh; host walls are voided, 83/83 checked); BIM facts drive validation
(Pset_WallCommon, hosted_in, storeys, material mapping); ERROR = nothing stored; per-file SHA-256; comparisons only
when geometry is the sole difference; significance factor Student t (r2, was a fixed 2.0).

## 6. Tests executed
`python -m pytest` (user's machine): r1 511 passed, r2 513 passed, 0 skipped (incl. 3 real Sionna RT M07 tests).
`scripts/scenario.py` baseline / create (2 example scenarios) / list / verify; `scripts/compare_scenarios.py` door and
partition (5 repeats, seeds 42-46), partition repeated with identical seeds and with independent seeds 1000-1009
(10 repeats). Mutation checks: 27/27 caught.

## 7. Actual results (SIMULATED, CUDA/OptiX, depth 16, 1e8 rays per repeat, assumed materials)
- `verify` of the door scenario: integrity PASS, reproduced (same geometry hash).
- Door 2UMN_OQKrAshZl3dHPulEv open (cmp_20261204T211310847933_d1bda00f): rooms 118/119 behind the door median
  +1.23/+1.24 dB (92-97 % significant); ITU-R P.2040 loss of the 4 cm wood leaf = 1.32 dB. Elsewhere median 0.00 dB,
  0 cells degraded, coverage change <= 0.01 point.
- Partition across Lobby 102 at y = 21 m (plasterboard): every room south of it median -4.41 to -4.48 dB (90-100 %
  significant); ITU-R P.2040 plasterboard 0.10 m = 4.57 dB. Coverage >= -67 / -75 / -82 dBm: -3.6 / -2.4 / -2.2 points
  (independent seeds: -3.77 / -2.44 / -2.21). 17 cells inside the new wall excluded (6480 -> 6463).
- Same seeds re-run: identical statistics (min -11.97, max +16.60, mean -1.27) -> deterministic on the GPU.
- Gains on the AP side (305/326 improved cells north of the partition; Conference 123 median +2.1 dB, Administration 2
  p90 +4.6 dB), consistent with reflection from the new wall. Independent-seed check of the six largest gains:
  three north-edge cells reproduced (+11.15 -> +11.40, +10.88 -> +9.46, +9.88 -> +10.23 dB), one partly
  (+16.60 -> +6.76 dB), the two south-east corner cells did not (+8.51 -> -1.74, +7.77 -> +0.70 dB; before about
  -94 dBm, SE 2-4 dB). Isolated large changes in weak cells are Monte-Carlo noise unless confirmed (limitation #56).

## 8. Acceptance criteria
| Criterion | Status |
|---|---|
| Create scenario / child scenario | PASS |
| Change door state (open, close, rollback to baseline hash) | PASS |
| Add partition / remove partition (BIM rules) | PASS |
| Reject invalid modifications and unknown element ids (nothing stored) | PASS |
| Preserve original scenario (M02 and parents byte-identical, tamper detection) | PASS |
| Scenario reproducibility (re-apply = same geometry hash; deterministic ids) | PASS |
| Compare scenario metadata (diff, lineage) | PASS |
| Independent original and modified scenarios with traceable changes | PASS |
| No silent corruption of the original building | PASS |
| Before/after radio comparison on the real engine (same backend, gated) | PASS |

## 9. Known limitations
docs/limitations.md #50-57: whole door element removed, baseline doors assumed closed, straight box partitions with
mapping thickness for the radio loss, overlap checks exact only for watertight meshes, M01/M03 not regenerated per
scenario, full geometry copy per scenario, few-repeat SE unreliable in weak cells, scenario trees bound to their M02
snapshot.

## 10. Next module
M08 - AI assistant (LLM + hybrid RAG + tool calling). Depends on M01 (BIM entities), M03 (spatial queries), M07
(scenario tools: create/validate/compare), M05 (simulation tools) and the stored reports as evidence. Scenario state
must be read from M07 records (M01/M03 are not regenerated per scenario).
