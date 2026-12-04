# M07 - Scenario Management Engine

## Responsibility
Controlled, versioned building modifications with traceable lineage: door open/closed, add partition, remove
partition. Each scenario is an immutable geometry version of the building; the original M02 export and every
existing scenario are never modified. Scenarios feed M04 (scene build), M05 (simulation) and a before/after
radio comparison.

## Contract
| Call | Result |
|---|---|
| `ScenarioManager(storage, project_root, radio_materials_file).ensure_baseline(building_id)` | `ScenarioRecord` `baseline` (byte copy of M02) |
| `.create(building_id, parent_id, modifications, name, description)` | new child `ScenarioRecord`, or `ScenarioValidationError(issues)` and nothing stored |
| `.validate(building_id, parent_id, modifications)` | issues of a dry run (nothing stored) |
| `.load(id)` (integrity-checked), `.list`, `.lineage`, `.children`, `.diff(a, b)`, `.reproduce(id)` | records / `ScenarioDiff` / reproduction report |
| `.select(id)`, `.active()` | rollback by selecting another version (`active.json`, with history) |
| `.simulations(id)` | associated M05 simulations (records whose `scenario_id` is the scenario) |
| `.build_scene(id, scene_config, reference_grid=None)` | M04 scene of the scenario; grid pinned to the reference when it differs |
| `compare_simulations(storage, before_sim, after_sim)` | `ComparisonRecord` + arrays; refuses incompatible runs |

Modifications (`modules/scenarios/schemas.py`, coordinates in the M02 mesh frame like `configs/scene.yaml`):

| op | fields | effect |
|---|---|---|
| `set_door_state` | `door_id`, `state: open/closed` | open: the IfcDoor element leaves the radio scene (record kept, flagged); closed: its original M02 record is restored |
| `add_partition` | `start_xy`, `end_xy`, `thickness_m`, `material_class`, `storey` or `base_z_m`, `height_m`, `name` | closed box mesh, new deterministic IFC GlobalId, `IfcWall` record |
| `remove_partition` | `element_id`, `allow_load_bearing`, `remove_hosted` | wall leaves the radio scene (record kept, flagged) |

## Storage
```
storage/scenarios/<building_id>/
    baseline/                 scenario.json + geometry/{geometry.json, meshes/*.ply}   (snapshot of M02)
    scen_<UTC>_<ops8>/        scenario.json + geometry/ (modified copy of the parent)
    active.json               selected scenario + selection history (the only mutable file)
storage/comparisons/<building_id>/cmp_<UTC>_<h8>/{comparison.json, delta.npz, report.md, delta.png}
```
`ScenarioRecord` (schema `m07.v1`): scenario id, building id, parent id, version (baseline 0, child = parent + 1),
name/description, creation time, applied modifications with resolved details, modified / added / removed /
restored element ids, cumulative state (open doors, elements added/removed along the lineage), geometry version
(`g` + 12 hex of the geometry hash), geometry hash, parent geometry hash, M02 source hash, operations hash,
per-file SHA-256 (tamper check), radio-material mapping used, issues, software. Associated simulations are read
from M05 records (`scenario_id`), never written into the immutable scenario record.

## Validation (codes)
ERROR = scenario rejected, nothing stored. WARNING/INFO = stored in `issues`.

| Code | Severity | When |
|---|---|---|
| UNKNOWN_ELEMENT / AMBIGUOUS_ELEMENT | ERROR | GlobalId absent / duplicated in the scenario geometry |
| NOT_A_DOOR / NOT_A_WALL | ERROR | wrong IFC class for the operation |
| DOOR_ALREADY_OPEN / DOOR_ALREADY_CLOSED | ERROR | no-op state change (relative to the parent) |
| DOOR_NOT_IN_RADIO_SCENE / ELEMENT_NOT_IN_RADIO_SCENE | ERROR | M02 has no radio geometry for it / already removed |
| WALL_IS_EXTERNAL | ERROR | `Pset_WallCommon.IsExternal = True` (M01) |
| WALL_LOAD_BEARING | ERROR (WARNING with `allow_load_bearing`) | `Pset_WallCommon.LoadBearing = True` |
| WALL_HOSTS_ELEMENTS | ERROR (removed too with `remove_hosted`) | doors/windows hosted in the wall (M01 `hosted_in`) still in the scene |
| PARTITION_STATUS_UNKNOWN | WARNING | wall not in M01 or Pset_WallCommon values missing |
| UNKNOWN_MATERIAL_CLASS | ERROR | material not in `radio_materials.yaml` `by_material_class` |
| UNKNOWN_STOREY / PARTITION_Z_UNDEFINED / PARTITION_HEIGHT_UNDEFINED / PARTITION_TOO_LOW | ERROR | vertical extent cannot be resolved |
| PARTITION_OUTSIDE_BUILDING | ERROR | end point or z range outside the radio-scene bounding box |
| PARTITION_BLOCKS_DOOR | WARNING | the partition crosses a door in the scene |
| PARTITION_OVERLAPS_ELEMENT | WARNING | centre line inside a closed solid (exact test) |
| PARTITION_MAY_OVERLAP_ELEMENT | WARNING | centre line inside the bounding box of an open (non-watertight) solid |
| PARTITION_RADIO_THICKNESS | INFO | geometric thickness differs from the material slab thickness used for the radio loss |
| NO_BIM_MODEL | WARNING | M01 building.json missing (wall rules cannot be checked) |
| SAME_GEOMETRY_AS_PARENT | INFO | modifications cancel out |
| NO_MODIFICATION | ERROR | child scenario without operation |

Partition height: base = `base_z_m` or the storey elevation; top = `base_z_m + height_m`, else the underside of the
lowest slab above the footprint below the next storey, else the next storey elevation.

## Comparison (before/after)
Refused unless both simulations share: building, COMPLETED status, backend variant, frequency, transmitters, antenna
arrays, effective ray tracing, seeds, receiver grid, radio-material parameters and coverage thresholds.
Region = indoor and non-obstacle in BOTH scenes. Delta = after - before best received power (dB). Uncertainty =
`sqrt(SE_before^2 + SE_after^2)` from the M05 repeats; significance factor k = Student t (95 %, two-sided,
df = n_before + n_after - 2), e.g. 2.31 for 5 + 5 repeats (r2: was a fixed 2.0).
Reported: delta statistics, cells lost/gained, cells improved/degraded beyond `max(min_change_db, k SE)`, improved
cells still below every coverage threshold, cells with |delta| > k SE, coverage before/after per threshold,
per-space median change and improved/degraded counts (M02 space volumes, M01 name + long name), bounding box of
the changed region, the scenario changes. `compare_scenarios.py --seed` repeats a comparison with independent seeds. Label: SIMULATED difference (TEST-ONLY when a stand-in
solver was used).

## M04 change
`load_geometry(..., gdir=None)` and `SceneBuilder.build(..., geometry_dir=None)` accept a scenario geometry directory
(same M02 layout). Default behaviour unchanged. Because the baseline snapshot is byte-identical to M02, the baseline
scene id equals the scene built directly from M02 (the M05 reference simulations stay attached to `baseline`).

## CLI
```bash
python scripts/scenario.py baseline
python scripts/scenario.py find --class IfcDoor --near 11.68,25.85,2.5 --storey "01 - Entry Level"
python scripts/scenario.py create --ops-file configs/scenarios/lobby_door_open.yaml
python scripts/scenario.py create --name "..." --add-partition 7.8,21,16.2,21 --storey "01 - Entry Level" --dry-run
python scripts/scenario.py list | show <id> | diff <a> <b> | verify <id> | select <id>
python scripts/compare_scenarios.py --after <scenario_id> [--before-sim <reference sim>] [--repeats 5]
```

## Files
| File | Role |
|---|---|
| `modules/scenarios/schemas.py` | modifications, `ScenarioRecord`, `ScenarioDiff`, issues |
| `modules/scenarios/geometry_ops.py` | pure operations on an M02 `GeometryModel` + validation |
| `modules/scenarios/guid.py` | deterministic IFC GlobalIds for new elements |
| `modules/scenarios/manager.py` | storage, baseline, create, integrity, lineage, diff, reproduce, select, scenes |
| `modules/scenarios/compare.py` | compatibility gate, difference metrics, report |
| `modules/scenarios/testing.py` | TEST-ONLY wall-counting solver, Room B fixture space |
| `modules/scene/geometry_loader.py`, `modules/scene/builder.py` | optional geometry directory (M04) |
| `scripts/scenario.py`, `scripts/compare_scenarios.py` | CLI |
| `configs/scenarios/lobby_door_open.yaml`, `configs/scenarios/lobby_partition.yaml` | example scenarios (real building) |
| `tests/unit/test_scenarios.py`, `tests/unit/test_scenario_compare.py` | unit tests |
| `tests/integration/test_scenarios_real_building.py` | real building M01/M02 (no Sionna) |
| `tests/integration/test_scenarios_sionna.py` | real Sionna RT before/after (BLOCKED without Sionna) |

## Acceptance (master prompt M07)
All PASS on the user's machine (513 passed, 0 skipped). Results: `docs/checkpoints/M07_scenario_management.md`.

### Results on the real building (SIMULATED, CUDA, depth 16, 1e8 rays x repeats)
| Scenario | Effect | Reference |
|---|---|---|
| Lobby west double door open | rooms 118/119: median +1.23 dB; elsewhere 0.00 dB; coverage unchanged | P.2040 wood 4 cm: 1.32 dB |
| Plasterboard partition across Lobby 102 (y = 21 m) | rooms south: median -4.41..-4.48 dB; coverage -3.6/-2.4/-2.2 pt | P.2040 plasterboard 0.10 m: 4.57 dB |
| Same partition, independent seeds (10 repeats) | south -4.41..-4.48 dB; coverage -3.8/-2.4/-2.2 pt | reproduced |

| Required test | Test |
|---|---|
| Create scenario | `test_baseline_is_byte_identical_snapshot_and_idempotent`, `test_create_child_open_door` |
| Create child scenario | `test_child_of_child_close_door_restores_baseline_geometry` |
| Change door state | `test_create_child_open_door`, `test_child_of_child_...`, `test_real_door_open_scenario` |
| Add partition | `test_add_partition_geometry_material_and_height`, `test_real_partition_in_the_lobby` |
| Remove partition | `test_remove_partition_*`, `test_real_wall_rules_use_ifc_properties` |
| Reject invalid modifications | `test_invalid_door_operations_...`, `test_invalid_partitions_rejected`, `test_rejects_empty_...` |
| Reject unknown element IDs | `UNKNOWN_ELEMENT` cases (door and wall) |
| Preserve original scenario | M02 and parent trees byte-compared; `test_tampering_is_detected`, immutability |
| Verify scenario reproducibility | `test_reproduce_scenario`, `test_add_partition_is_deterministic` |
| Compare scenario metadata | `test_compare_scenario_metadata` |
| Radio effect (beyond the required list) | `test_scenarios_sionna.py` (real Sionna RT), `compare_scenarios.py` on the real building |
